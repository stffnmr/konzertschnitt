"""Materialkorb: alles Material des Projekts, geordnet nach Pultton und
Kameras, mit Zustand je Clip (im Korb, Vorschlag, platziert) – und das
Protokoll, in dem jede Aktion eine Zeile bekommt.

Der Korb entscheidet nichts selbst. Er zeigt an und ruft die Aktionen des
Hauptfensters auf (Passend einfügen, Takes suchen …). Über Vorschläge wird
am Clip in der Zeitleiste entschieden (✓ → ✗), nicht hier. Unter dem Baum
stehen nur die Knöpfe, die im aktuellen Zustand und für die aktuelle Auswahl
etwas tun, dazu ein Hinweis zum nächsten Schritt; Rechtsklick auf einen Clip
zeigt, was mit genau diesem Clip geht. Clips lassen sich im Modus „Material
ausrichten“ von hier in ihre Spur ziehen. F2 bzw. Rechtsklick benennt einen
Clip um (leer = wieder der Dateiname).
"""

import time
from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QMenu, QPlainTextEdit, QProgressBar, QSizePolicy, QTabWidget,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .zeitleiste import MIME, farbe, zeitcode


class _Baum(QTreeWidget):
    """Baum, aus dem sich ein Clip in die Zeitleiste ziehen lässt."""

    def __init__(self, korb):
        super().__init__()
        self.korb = korb
        self.setDragEnabled(True)
        self.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditKeyPressed)   # F2 = umbenennen; Doppelklick springt

    def edit(self, index, trigger=None, event=None):
        """Umbenennen geht nur in der Spalte Material."""
        if trigger is None:
            return super().edit(index)
        return super().edit(index.siblingAtColumn(0), trigger, event)

    def keyPressEvent(self, e):
        """Im Korb: Umschalt+Entf entfernt aus dem Projekt, Enter springt zum Clip."""
        f = self.korb.f
        if e.key() == Qt.Key_Delete and e.modifiers() & Qt.ShiftModifier:
            f.clip_entfernen()
            return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            f.statusBar().showMessage("Umschalt+Entf entfernt gewählte Clips aus dem Projekt – über Vorschläge "
                                      "entscheidest du am Clip in der Zeitleiste (✓ → ✗)", 4000)
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            item = self.currentItem()
            if item and item.data(0, Qt.UserRole) is not None:
                self.korb.teilGewaehlt.emit(item.data(0, Qt.UserRole))
            return
        super().keyPressEvent(e)

    def startDrag(self, aktionen):
        item = self.currentItem()
        teil = item and item.data(0, Qt.UserRole)
        if teil is None:
            return
        daten = QMimeData()
        daten.setData(MIME, str(id(teil)).encode())
        drag = QDrag(self)
        drag.setMimeData(daten)
        drag.exec(Qt.MoveAction)


SORT = Qt.UserRole + 1          # Sortierschlüssel je Spalte (Zahl statt Text)


class _Eintrag(QTreeWidgetItem):
    """Baumzeile, die nach Zahlen sortiert (Länge, Lage). Die Spur-Zeilen
    (Pultton, Kameras) behalten immer ihre Reihenfolge."""

    def __lt__(self, other):
        spalte = self.treeWidget().sortColumn() if self.treeWidget() else 0
        a, b = self.data(spalte, SORT), other.data(spalte, SORT)
        if self.parent() is None and other.parent() is None:
            a, b = self.data(0, SORT), other.data(0, SORT)
            absteigend = self.treeWidget().header().sortIndicatorOrder() == Qt.DescendingOrder
            return (a > b) if absteigend else (a < b)   # Spuren bleiben in fester Reihenfolge
        if a is None or b is None:
            return self.text(spalte) < other.text(spalte)
        return a < b


def _dauer(sek):
    sek = int(round(sek))
    h, rest = divmod(sek, 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60}:{rest % 60:02d}"


class Korb(QWidget):
    teilGewaehlt = Signal(object)            # Doppelklick: zum Clip springen bzw. Vorschlag zeigen

    def __init__(self, fenster, parent=None):
        super().__init__(parent)
        self.f = fenster
        v = QVBoxLayout(self)
        v.setContentsMargins(2, 2, 2, 2)
        self.reiter = QTabWidget()
        v.addWidget(self.reiter)

        seite = QWidget()
        sv = QVBoxLayout(seite)
        sv.setContentsMargins(0, 0, 0, 0)
        self.baum = _Baum(self)
        self.baum.setColumnCount(4)
        self.baum.setHeaderLabels(["Material", "Länge", "Lage", "Zustand"])
        self.baum.headerItem().setToolTip(1, "Länge des Clips – Klick auf eine Spaltenüberschrift sortiert, "
                                             "z. B. lange Stücke zuerst")
        self.baum.setColumnWidth(0, 190)
        self.baum.setColumnWidth(1, 56)
        self.baum.setColumnWidth(2, 78)
        self.baum.setSortingEnabled(True)
        self.baum.sortByColumn(2, Qt.AscendingOrder)   # wie bisher: Korb zuerst, dann nach Lage
        self.baum.itemDoubleClicked.connect(self._doppelklick)
        self.baum.setContextMenuPolicy(Qt.CustomContextMenu)
        self.baum.customContextMenuRequested.connect(self._kontextmenue)
        self.baum.itemSelectionChanged.connect(lambda: self.f._aktionen_zustand())
        self.baum.itemChanged.connect(self._umbenannt)
        self._bauen = False
        sv.addWidget(self.baum, 1)
        self.hinweis = QLabel()
        self.hinweis.setWordWrap(True)
        self.hinweis.setStyleSheet("color: #9a9a9a; padding: 2px;")
        sv.addWidget(self.hinweis)
        self.knopfbereich = QVBoxLayout()           # wird je nach Zustand neu gefüllt
        self.knopfbereich.setSpacing(2)
        sv.addLayout(self.knopfbereich)
        self._knopf_zeilen = None
        self.reiter.addTab(seite, "Korb")

        self.protokoll = QPlainTextEdit()
        self.protokoll.setReadOnly(True)
        self.protokoll.setMaximumBlockCount(5000)
        self.reiter.addTab(self.protokoll, "Protokoll")

        self.aufgaben = QTreeWidget()
        self.aufgaben.setColumnCount(3)
        self.aufgaben.setHeaderLabels(["Aufgabe", "Fortschritt", "Stand"])
        self.aufgaben.setColumnWidth(0, 150)
        self.aufgaben.setColumnWidth(1, 90)
        self.aufgaben.setRootIsDecorated(False)
        self.reiter.addTab(self.aufgaben, "Aufgaben")

    # ---------- Anzeige ----------

    def auswaehlen(self, teile):
        """Genau diese Clips im Baum wählen."""
        ids = {id(t) for t in teile}
        self.baum.clearSelection()
        for i in range(self.baum.topLevelItemCount()):
            oben = self.baum.topLevelItem(i)
            for j in range(oben.childCount()):
                it = oben.child(j)
                if id(it.data(0, Qt.UserRole)) in ids:
                    it.setSelected(True)
                    self.baum.scrollToItem(it)

    def umbenennen(self, teil):
        """Namen dieses Clips direkt im Baum bearbeiten (wie F2)."""
        for i in range(self.baum.topLevelItemCount()):
            oben = self.baum.topLevelItem(i)
            for j in range(oben.childCount()):
                it = oben.child(j)
                if it.data(0, Qt.UserRole) is teil:
                    self.baum.setCurrentItem(it, 0)
                    self.baum.editItem(it, 0)
                    return

    def _umbenannt(self, item, spalte):
        t = item.data(0, Qt.UserRole)
        if self._bauen or spalte != 0 or t is None:
            return
        # erst nach dem Signal: das Umbenennen baut den Baum neu auf
        QTimer.singleShot(0, lambda t=t, text=item.text(0): self.f.clip_umbenennen(t, text))

    def hat_fokus(self):
        return self.baum.hasFocus()

    def gewaehlte_teile(self, gruppen=False):
        """Gewählte Clips; mit ``gruppen`` zählt eine gewählte Kamera als alle ihre Clips."""
        aus = []
        for it in self.baum.selectedItems():
            t = it.data(0, Qt.UserRole)
            if t is not None:
                aus.append(t)
            elif gruppen:
                aus += [it.child(i).data(0, Qt.UserRole) for i in range(it.childCount())]
        return list({id(t): t for t in aus}.values())

    def aktualisieren(self):
        offen = {id(t) for t in self.gewaehlte_teile()}
        self._bauen = True
        try:
            self._aufbauen(offen)
        finally:
            self._bauen = False
        self.f._aktionen_zustand()

    def _aufbauen(self, offen):
        p = self.f.p
        self.baum.clear()
        if not p:
            return
        fps = float(p.fps)
        gruppen = [("Pultton", None, p.master.teile)] + [(k.name, k, k.teile) for k in p.kameras]
        for gi, (name, kam, teile) in enumerate(gruppen):
            im_korb = sum(t.versatz is None for t in teile)
            oben = _Eintrag([name, "", "", f"{im_korb} im Korb" if im_korb else ""])
            oben.setData(0, SORT, gi)
            if kam is not None:
                oben.setForeground(0, farbe(gi - 1))
            self.baum.addTopLevelItem(oben)
            for t in sorted(teile, key=lambda t: (t.versatz is not None, t.versatz or 0, getattr(t, "beginn", 0))):
                lage, zustand, rot = self._zustand(p, t, fps)
                name_t = t.name if hasattr(t, "name") else (t.titel or Path(t.datei).name)
                sek = t.frames / fps if hasattr(t, "frames") else t.dauer / p.master.tempo
                it = _Eintrag([name_t, _dauer(sek), lage, zustand])
                it.setData(0, Qt.UserRole, t)
                it.setData(0, SORT, (name_t, getattr(t, "beginn", 0)))
                it.setData(1, SORT, sek)
                it.setData(2, SORT, (t.versatz is not None, t.versatz or 0.0, getattr(t, "beginn", 0)))
                it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
                it.setFlags(it.flags() | Qt.ItemIsEditable)
                it.setToolTip(0, t.datei + ("" if not t.titel else f"\nName: {t.titel}") + "\nF2: umbenennen")
                if rot:
                    it.setForeground(3, QColor("#e05050"))
                elif t.versatz is None and id(t) not in self.f.vorschlaege:
                    it.setForeground(3, QColor("#d0a030"))
                oben.addChild(it)
                if id(t) in offen:
                    it.setSelected(True)
            oben.setExpanded(True)

    def _zustand(self, p, t, fps):
        """(Lage, Zustand, Warnung?) für die Anzeige."""
        v = self.f.vorschlaege.get(id(t))
        if v:
            _, liste, i = v
            if not liste:
                return "", "kein Treffer gefunden", True
            e = liste[i]
            lage = e.lage(p)
            frei = p.platz_frei(t, round(lage * fps))
            text = f"Vorschlag {i + 1}/{len(liste)}, " + ("Anschluss" if getattr(e, "anschluss", False)
                                                           else "bisherige Lage" if getattr(e, "bisher", False)
                                                           else f"Güte {e.guete:.1f}") + (
                " – liegt vorläufig, ✓ bestätigen" if t.versatz is not None else "" if frei else " – überlappt!")
            return zeitcode(round(lage * fps), fps), text, not frei
        if t.versatz is None:
            return "", "im Korb", False
        info = getattr(t, "sync", None) or getattr(t, "messung", None) or {}
        methode = info.get("methode", "")
        text = {"auto": "platziert (Ton)", "manuell": "von Hand ausgerichtet", "bezug": "Bezug der Zeitachse",
                "einzig": "Bezug der Zeitachse", "kamera": "über Kameras platziert",
                "zeitstempel": "per Zeitstempel"}.get(methode, "platziert")
        if info.get("guete") is not None and methode == "auto":
            text += f", Güte {info['guete']:.1f}"
        return zeitcode(round(t.versatz * fps), fps), text, False

    def knoepfe_zeigen(self, zeilen, hinweis):
        """Nur die gerade sinnvollen Aktionen als Knöpfe (Zeilen von QActions)."""
        self.hinweis.setText(hinweis)
        if zeilen == self._knopf_zeilen:
            return                                   # Knöpfe folgen ihren Aktionen (Text) ohnehin
        self._knopf_zeilen = zeilen
        while self.knopfbereich.count():
            zeile = self.knopfbereich.takeAt(0).layout()
            while zeile and zeile.count():
                w = zeile.takeAt(0).widget()
                if w:
                    w.deleteLater()
        for akte in zeilen:
            h = QHBoxLayout()
            for akt in akte:
                b = QToolButton()                     # folgt der Aktion: Text, ausgegraut, gedrückt
                b.setDefaultAction(akt)
                b.setToolButtonStyle(Qt.ToolButtonTextOnly)
                b.setFocusPolicy(Qt.NoFocus)
                b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                h.addWidget(b)
            self.knopfbereich.addLayout(h)

    def _kontextmenue(self, pos):
        """Rechtsklick: nur, was mit genau diesem Clip (bzw. dieser Spur) geht."""
        item = self.baum.itemAt(pos)
        if item is None:
            return
        if not item.isSelected():
            self.baum.clearSelection()
            item.setSelected(True)
        menue = QMenu(self)
        for eintrag in self.f.korb_menue(item.data(0, Qt.UserRole), [item.child(i).data(0, Qt.UserRole)
                                                                       for i in range(item.childCount())]):
            if eintrag is None:
                menue.addSeparator()
            elif isinstance(eintrag, str):
                a = menue.addAction(eintrag)          # Hinweis, was sonst noch ginge
                a.setEnabled(False)
            else:
                text, slot = eintrag
                menue.addAction(text, slot)
        if not menue.isEmpty():
            menue.exec(self.baum.viewport().mapToGlobal(pos))

    def _doppelklick(self, item, _spalte):
        t = item.data(0, Qt.UserRole)
        if t is not None:
            self.teilGewaehlt.emit(t)

    def aufgaben_zeigen(self, laufend, wartend):
        """Laufende und wartende Hintergrundaufgaben mit Fortschritt."""
        self.aufgaben.clear()
        for a in laufend + wartend:
            it = QTreeWidgetItem([a.titel, "", a.text])
            it.setToolTip(2, a.text)
            self.aufgaben.addTopLevelItem(it)
            if a in laufend:
                balken = QProgressBar()
                balken.setRange(0, 1000)
                balken.setValue(int(a.anteil * 1000))
                balken.setMaximumHeight(16)
                self.aufgaben.setItemWidget(it, 1, balken)
            else:
                it.setText(1, "wartet")
                it.setForeground(1, QColor("#d0a030"))
        n = len(laufend) + len(wartend)
        self.reiter.setTabText(2, f"Aufgaben ({n})" if n else "Aufgaben")

    def melden(self, text):
        self.protokoll.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")
