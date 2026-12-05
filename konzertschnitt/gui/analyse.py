"""Material analysieren: Bericht mit Vorschlägen zum Ankreuzen und eine
Clip-Ansicht, in der sich die vorgeschlagenen Schnitte einer Datei prüfen,
verschieben, löschen und ergänzen lassen – mit denselben Griffen wie in der
Hauptzeitleiste (Anfasser ziehen, C setzt, Entf löscht, ←/→ bildweise).
"""

import threading

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollBar,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import sync
from .player import Player
from .zeitleiste import zeitcode


class AnalyseDialog(QDialog):
    """Berichte zeigen; ``ergebnis()`` liefert die angekreuzten Vorschläge:
    (zusammenfügen [(kamera, [teile])], teilen {id(teil): (kamera, teil, [frames])})."""

    def __init__(self, projekt, berichte, parent=None):
        super().__init__(parent)
        self.p = projekt
        self.berichte = berichte
        self.setWindowTitle("Material analysieren")
        self.resize(900, 620)
        v = QVBoxLayout(self)
        l = QLabel("Angekreuzte Vorschläge werden angewendet. Nichts passiert, bevor du auf "
                   "„Anwenden“ klickst. Auch unsichere Stellen (orange) sind angekreuzt: Ein Schnitt zu viel "
                   "schadet nicht, die Teil-Clips werden danach einzeln eingefügt. Schnitte einer Datei lassen "
                   "sich vorher in der Clip-Ansicht prüfen.")
        l.setWordWrap(True)
        v.addWidget(l)
        self.baum = QTreeWidget()
        self.baum.setHeaderHidden(True)
        v.addWidget(self.baum, 1)
        h = QHBoxLayout()
        self.ansehen = QPushButton("Im Clip ansehen und anpassen …")
        self.ansehen.clicked.connect(self._clip)
        h.addWidget(self.ansehen)
        h.addStretch()
        v.addLayout(h)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Anwenden")
        bb.button(QDialogButtonBox.Cancel).setText("Schließen")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        # je Bericht: Liste [frame, grund, angekreuzt, sicher] – auch Unsicheres ist angekreuzt
        self.schnitte = {id(b): [[f.frame, f.grund, True, f.sicher] for f in b.funde] for b in berichte}
        self.zusammen = {id(b): b.zusammen for b in berichte}
        self._zeigen()

    def _zeigen(self):
        self.baum.clear()
        fps = float(self.p.fps)
        for b in self.berichte:
            oben = QTreeWidgetItem([f"{b.kamera.name} · {b.teil.name} – {b.zusammenfassung}"])
            f = oben.font(0)
            f.setBold(True)
            oben.setFont(0, f)
            oben.setData(0, Qt.UserRole, b)
            self.baum.addTopLevelItem(oben)
            if b.anschluss:
                it = QTreeWidgetItem([f"↪ {b.anschluss} – mit der vorigen Datei zusammenfügen"])
                it.setCheckState(0, Qt.Checked if self.zusammen[id(b)] else Qt.Unchecked)
                it.setData(0, Qt.UserRole, ("zusammen", b))
                oben.addChild(it)
            for eintrag in self.schnitte[id(b)]:
                frame, grund, an, sicher = eintrag
                it = QTreeWidgetItem([f"✂ bei {zeitcode(frame, fps)} – {grund}" + ("" if sicher else "  (unsicher)")])
                it.setCheckState(0, Qt.Checked if an else Qt.Unchecked)
                if not sicher:
                    it.setForeground(0, QColor("#e08020"))
                it.setData(0, Qt.UserRole, ("schnitt", b, eintrag))
                oben.addChild(it)
            for hinweis in b.hinweise:
                it = QTreeWidgetItem([f"ℹ {hinweis}"])
                it.setForeground(0, QColor("#888"))
                oben.addChild(it)
            oben.setExpanded(True)
        self.baum.itemChanged.connect(self._haken)

    def _haken(self, item, _):
        daten = item.data(0, Qt.UserRole)
        if isinstance(daten, tuple):
            an = item.checkState(0) == Qt.Checked
            if daten[0] == "zusammen":
                self.zusammen[id(daten[1])] = an
            else:
                daten[2][2] = an

    def _bericht(self):
        item = self.baum.currentItem()
        while item is not None and item.parent():
            item = item.parent()
        return item.data(0, Qt.UserRole) if item else (self.berichte[0] if len(self.berichte) == 1 else None)

    def _clip(self):
        b = self._bericht()
        if b is None:
            return
        d = ClipAnsicht(self.p, b.teil, self.schnitte[id(b)], self)
        if d.exec() == QDialog.Accepted:
            self.schnitte[id(b)] = sorted(list(e) for e in d.eintraege)
            self.baum.itemChanged.disconnect(self._haken)
            self._zeigen()

    def ergebnis(self):
        zusammen, kette = [], []
        for vor, b in zip([None] + self.berichte[:-1], self.berichte):
            if vor is not None and self.zusammen[id(b)] and vor.kamera is b.kamera:
                if not kette:
                    kette = [vor.teil]
                kette.append(b.teil)
            else:
                if len(kette) > 1:
                    zusammen.append((vor_kamera, kette))
                kette = []
            vor_kamera = b.kamera
        if len(kette) > 1:
            zusammen.append((vor_kamera, kette))
        teilen = {}
        for b in self.berichte:
            frames = [f for f, _, an, _s in self.schnitte[id(b)] if an]
            if frames:
                teilen[id(b.teil)] = (b.kamera, b.teil, frames)
        return zusammen, teilen


class ClipAnsicht(QDialog):
    """Eine Datei für sich: Video oben, Abspiel- und Zoomleiste, darunter die
    Clip-Leiste mit den Schnitten.

    ``eintraege``: [[frame, grund, an, sicher]] – an = wird geschnitten,
    sicher = von der Analyse bestätigt. Abgewählte Vorschläge bleiben
    gestrichelt sichtbar und lassen sich wieder einschalten.

    Bearbeitet wird immer nur der **gewählte** Schnitt: Anfasser anklicken
    (oder ↑/↓) wählt ihn. Erst ein gewählter Anfasser lässt sich ziehen;
    „Nicht schneiden“/Entf wirkt nur auf ihn und ist sonst grau. Ein Klick ins
    Lineal oder in die Wellenform setzt nur den Abspielkopf.

    ``nur_ansehen``: Vorschau ohne Schnittwerkzeuge (z. B. für Clips im
    Korb), nicht modal; ``blaettern(richtung)`` wechselt mit ↑/↓ zum
    vorigen/nächsten Clip, ``knopf()`` fügt Aktionsknöpfe hinzu.
    """

    def __init__(self, projekt, teil, eintraege, parent=None, nur_ansehen=False, blaettern=None):
        super().__init__(parent)
        self.p = projekt
        self.teil = teil
        self.nur_ansehen = nur_ansehen
        self.blaettern = blaettern
        self.eintraege = sorted(([e, "", True, True] if isinstance(e, int) else list(e)) for e in eintraege)
        self._anfang = [list(e) for e in self.eintraege]
        self.setWindowTitle(f"Clip ansehen – {teil.name}")
        self.resize(1200, 800)
        self.fps = float(projekt.fps)
        v = QVBoxLayout(self)
        self.player = Player()
        self.player.setFocusPolicy(Qt.NoFocus)
        v.addWidget(self.player, 1)
        # Abspiel- und Zoomleiste – die Knöpfe nehmen nie den Fokus, damit die Tasten beim Dialog ankommen
        h = QHBoxLayout()
        self.knoepfe = {}

        def knopf(name, text, tipp, slot, breite=34):
            k = QToolButton()
            k.setText(text)
            k.setToolTip(tipp)
            k.setFocusPolicy(Qt.NoFocus)
            k.setMinimumWidth(breite)
            k.clicked.connect(slot)
            h.addWidget(k)
            self.knoepfe[name] = k
        knopf("anfang", "⏮", "Zum Clipanfang (Pos1)", lambda: self.springen(0))
        knopf("vorher", "⤒", "Voriger Clip im Korb (↑)" if nur_ansehen else "Voriger Schnitt/Vorschlag (↑)",
              lambda: self.blaettern(-1) if self.nur_ansehen and self.blaettern else self.nachbar(-1))
        knopf("zurueck", "◀◀", "1 s zurück (Alt+←)", lambda: self._schritt(-round(self.fps)))
        knopf("bild_zurueck", "◀|", "Ein Bild zurück (←)", lambda: self._schritt(-1))
        knopf("play", "▶", "Abspielen/Pause (Leertaste)", self.abspielen_umschalten, 44)
        knopf("bild_vor", "|▶", "Ein Bild vor (→)", lambda: self._schritt(1))
        knopf("vor", "▶▶", "1 s vor (Alt+→)", lambda: self._schritt(round(self.fps)))
        knopf("nachher", "⤓", "Nächster Clip im Korb (↓)" if nur_ansehen else "Nächster Schnitt/Vorschlag (↓)",
              lambda: self.blaettern(1) if self.nur_ansehen and self.blaettern else self.nachbar(1))
        knopf("ende", "⏭", "Zum Clipende (Ende)", lambda: self.springen(self.teil.frames - 1))
        self.zeit = QLabel()
        self.zeit.setFont(QFont("DejaVu Sans Mono", 12, QFont.Bold))
        h.addSpacing(8)
        h.addWidget(self.zeit)
        h.addSpacing(12)
        knopf("schnitt", "✂ Neuer Schnitt hier", "C: ohne Auswahl einen neuen Schnitt am Abspielkopf setzen, "
              "mit Auswahl den gewählten Schnitt an den Abspielkopf holen", self.schnitt_hier, 150)
        knopf("weg", "✗ Nicht schneiden", "Entf: gewählten Schnitt abwählen bzw. wieder einschalten – "
              "nur mit Auswahl (Anfasser anklicken)", self.schnitt_weg, 150)
        h.addStretch()
        h.addWidget(QLabel("Zoom"))
        knopf("zoom_raus", "−", "Herauszoomen (−)", lambda: self.leiste.zoomen(1 / 2))
        knopf("zoom_rein", "+", "Hineinzoomen (+)", lambda: self.leiste.zoomen(2))
        knopf("zoom_bild", "Bildgenau", "Einzelne Bilder um den Abspielkopf zeigen (Z)",
              lambda: self.leiste.zoom_setzen(ClipLeiste.PPF_BILD), 70)
        knopf("zoom_alles", "Ganzer Clip", "Ganzen Clip zeigen (Strg+0)", lambda: self.leiste.zoom_setzen(None), 80)
        v.addLayout(h)
        self.leiste = ClipLeiste(self)
        v.addWidget(self.leiste)
        self.bildlauf = QScrollBar(Qt.Horizontal)
        self.bildlauf.setFocusPolicy(Qt.NoFocus)
        self.bildlauf.valueChanged.connect(self.leiste.links_setzen)
        v.addWidget(self.bildlauf)
        self.info = QLabel()                          # Farbe aus der Palette (hell und dunkel lesbar)
        v.addWidget(self.info)
        hilfe = QLabel("Leertaste: Abspielen · ←/→: 1 Bild (Umschalt 5, Alt 1 s) · ↑/↓: voriger/nächster Schnitt · "
                       "Anfasser anklicken: Schnitt wählen (gelb), gewählten ziehen: verschieben · C: neuer bzw. "
                       "gewählter Schnitt hierher · Entf: gewählten nicht schneiden · Esc: Auswahl aufheben · "
                       "Klick ins Lineal/in die Welle: nur Abspielkopf · +/−/Z/Strg+0 oder Strg+Mausrad: Zoom · "
                       "Mausrad: verschieben")
        hilfe.setWordWrap(True)
        hilfe.setStyleSheet("color: #999;")
        v.addWidget(hilfe)
        self._aktionsleiste = QHBoxLayout()
        v.addLayout(self._aktionsleiste)
        if nur_ansehen:
            bb = QDialogButtonBox(QDialogButtonBox.Close)
            bb.button(QDialogButtonBox.Close).setText("Schließen")
            for name in ("schnitt", "weg"):
                self.knoepfe[name].hide()
            hilfe.setText("Leertaste: Abspielen · ←/→: 1 Bild (Umschalt 5, Alt 1 s) · ↑/↓: voriger/nächster Clip · "
                          "Klick ins Lineal/in die Welle: Stelle · +/−/Z/Strg+0 oder Strg+Mausrad: Zoom · Esc: schließen")
        else:
            bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            bb.button(QDialogButtonBox.Ok).setText("Schnitte übernehmen")
            bb.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        for k in bb.buttons():
            k.setFocusPolicy(Qt.NoFocus)          # Leertaste spielt, statt einen Knopf zu drücken
            k.setAutoDefault(False)               # sonst holt sich Qt den Fokus doch für den Standardknopf
            k.setDefault(False)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.setFocusPolicy(Qt.StrongFocus)
        self.leiste.positionGewaehlt.connect(self.springen)
        self.leiste.ansichtGeaendert.connect(self._bildlauf_anzeigen)
        self.player.laden(projekt.datei(teil.datei), self.fps, [teil.name], start=teil.beginn)
        self.player.ansicht(0, True, titel=teil.name)
        self._anzeigen()
        self.startTimer(40)
        threading.Thread(target=self._welle, args=(teil,), daemon=True).start()

    def knopf(self, text, slot, tipp=""):
        """Aktionsknopf unten (z. B. Passend einfügen) – nimmt nie den Fokus."""
        b = QPushButton(text)
        b.setToolTip(tipp)
        b.setFocusPolicy(Qt.NoFocus)
        b.setAutoDefault(False)
        b.clicked.connect(slot)
        self._aktionsleiste.addWidget(b)
        return b

    def clip_setzen(self, teil):
        """Anderen Clip zeigen (Vorschau beim Blättern)."""
        self.player.pause()
        self.teil = teil
        self.eintraege, self._anfang = [], []
        l = self.leiste
        l.position, l.links, l.ppf, l.aktiv, l.env = 0, 0.0, None, None, None
        self.setWindowTitle(f"Clip ansehen – {teil.name}")
        self.player.laden(self.p.datei(teil.datei), self.fps, [teil.name], start=teil.beginn)
        self.player.ansicht(0, True, titel=teil.name)
        threading.Thread(target=self._welle, args=(teil,), daemon=True).start()
        l.update()
        self._bildlauf_anzeigen()
        self._anzeigen()

    # ---------- Daten ----------

    @property
    def schnitte(self):
        """Frames, an denen geschnitten wird."""
        return [e[0] for e in self.eintraege if e[2]]

    def _welle(self, teil):
        env = sync.teil_huellkurve(self.p, teil)
        if teil is self.teil:                         # inzwischen weitergeblättert?
            self.leiste.env = env
            self.leiste.update()

    # ---------- Wiedergabe ----------

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.setFocus)           # Tasten gehören dem Dialog, nicht einem Knopf

    def springen(self, frame):
        frame = max(0, min(self.teil.frames - 1, int(frame)))
        self.player.springen(self.teil.beginn + frame)
        self.leiste.position = frame
        self.leiste.zeigen(frame)
        self.leiste.update()
        self._anzeigen()

    def abspielen_umschalten(self):
        if not self.player.spielt and self.leiste.position >= self.teil.frames - 1:
            self.springen(0)                          # am Ende: von vorn
        self.player.abspielen_umschalten()
        self._anzeigen()

    def _schritt(self, n):
        self.player.pause()
        self.springen(self.leiste.position + n)

    def nachbar(self, richtung):
        """Zum nächsten/vorigen Schnitt oder Vorschlag springen und ihn wählen."""
        pos = self.leiste.position
        ziele = [i for i, e in enumerate(self.eintraege) if (e[0] > pos if richtung > 0 else e[0] < pos)]
        if not ziele:
            return
        i = ziele[0] if richtung > 0 else ziele[-1]
        self.player.pause()
        self.leiste.aktiv = i
        self.springen(self.eintraege[i][0])

    # ---------- Schnitte ----------

    def schnitt_hier(self):
        """C: gewählten Eintrag an den Abspielkopf holen und einschalten; ohne
        Auswahl (oder steht dort schon einer) einen neuen setzen bzw. den dortigen einschalten."""
        pos = self.leiste.position
        if not 0 < pos < self.teil.frames:
            return
        hier = next((i for i, e in enumerate(self.eintraege) if e[0] == pos), None)
        i = hier if hier is not None else self.leiste.aktiv
        if i is None:
            self.eintraege.append([pos, "von Hand gesetzt", True, True])
        else:
            self.eintraege[i][0], self.eintraege[i][2] = pos, True
        self._ordnen(pos)

    def schnitt_weg(self):
        """Nur der gewählte Schnitt: eigener → löschen; Vorschlag → abwählen bzw.
        (schon abgewählt) wieder einschalten."""
        i = self.leiste.aktiv
        if i is None or i >= len(self.eintraege):
            self.info.setText("Erst einen Schnitt wählen: Anfasser anklicken oder ↑/↓")
            return
        if self.eintraege[i][1] == "von Hand gesetzt":
            del self.eintraege[i]
            self.leiste.aktiv = None
        else:
            self.eintraege[i][2] = not self.eintraege[i][2]   # Vorschlag bleibt gestrichelt sichtbar
        self.leiste.update()
        self._anzeigen()

    def schnitt_setzen(self, i, frame):
        """Anfasser gezogen: Eintrag i nach ``frame`` (zwischen die Nachbarn)."""
        links = self.eintraege[i - 1][0] + 1 if i > 0 else 1
        rechts = self.eintraege[i + 1][0] - 1 if i + 1 < len(self.eintraege) else self.teil.frames - 1
        self.eintraege[i][0] = max(links, min(rechts, int(frame)))
        self.eintraege[i][2] = True

    def _ordnen(self, frame=None):
        """Sortieren, doppelte Stellen zusammenfassen; Auswahl bleibt beim Eintrag an ``frame``."""
        eindeutig = {}
        for e in sorted(self.eintraege, key=lambda e: (e[0], not e[2])):
            eindeutig.setdefault(e[0], e)
        self.eintraege = list(eindeutig.values())
        if frame is not None:
            self.leiste.aktiv = next((i for i, e in enumerate(self.eintraege) if e[0] == frame), None)
        self.leiste.update()
        self._anzeigen()

    # ---------- Anzeige ----------

    def _anzeigen(self):
        self.knoepfe["play"].setText("⏸" if self.player.spielt else "▶")
        i = self.leiste.aktiv
        gewaehlt = self.eintraege[i] if i is not None and i < len(self.eintraege) else None
        self.knoepfe["schnitt"].setText("✂ Gewählten hierher" if gewaehlt else "✂ Neuer Schnitt hier")
        weg = self.knoepfe["weg"]
        weg.setEnabled(gewaehlt is not None)
        weg.setText("✗ Nicht schneiden" if not gewaehlt else "✗ Schnitt löschen" if gewaehlt[1] == "von Hand gesetzt"
                    else "✗ Nicht schneiden" if gewaehlt[2] else "✓ Doch schneiden")
        self.zeit.setText(f"{zeitcode(self.leiste.position, self.fps)} / {zeitcode(self.teil.frames, self.fps)}")
        if self.nur_ansehen:
            t = self.teil
            lage = "im Korb" if t.versatz is None else f"liegt bei {zeitcode(round(t.versatz * self.fps), self.fps)}"
            self.info.setText(f"{t.name} · {zeitcode(t.frames, self.fps)} lang · Datei ab "
                              f"{zeitcode(t.beginn, self.fps)} · {lage}")
            return
        an = len(self.schnitte)
        text = f"{an} Schnitt(e) → {an + 1} Teil-Clips"
        aus = sum(1 for e in self.eintraege if not e[2])
        if aus:
            text += f" · {aus} Vorschlag/Vorschläge abgewählt (gestrichelt)"
        i = self.leiste.aktiv
        if i is not None and i < len(self.eintraege):
            f, grund, an_, sicher = self.eintraege[i]
            text += (f"   ▸ gewählt: {zeitcode(f, self.fps)} – {grund or 'Schnitt'}"
                     + ("" if sicher else " (unsicher)") + ("" if an_ else " – wird NICHT geschnitten"))
        self.info.setText(text)

    def _bildlauf_anzeigen(self):
        l = self.leiste
        sichtbar = int(l.sichtbar)
        self.bildlauf.blockSignals(True)
        self.bildlauf.setRange(0, max(0, self.teil.frames - sichtbar))
        self.bildlauf.setPageStep(max(1, sichtbar))
        self.bildlauf.setSingleStep(max(1, sichtbar // 20))
        self.bildlauf.setValue(int(l.links))
        self.bildlauf.blockSignals(False)

    def timerEvent(self, e):
        if self.player.spielt:
            self.leiste.position = self.player.frame() - self.teil.beginn
            if self.leiste.position >= self.teil.frames - 1:   # Teil-Clip: am Clipende anhalten
                self.player.pause()
                self.leiste.position = self.teil.frames - 1
            self.leiste.zeigen(self.leiste.position)
            self.leiste.update()
        self._anzeigen()

    def keyPressEvent(self, e):
        l = self.leiste
        k = e.key()
        mods = e.modifiers()
        if k == Qt.Key_Space:
            self.abspielen_umschalten()
        elif k == Qt.Key_Home:
            self._schritt(-l.position)
        elif k == Qt.Key_End:
            self._schritt(self.teil.frames - 1 - l.position)
        elif k in (Qt.Key_Left, Qt.Key_Right):
            n = (1 if k == Qt.Key_Right else -1) * (5 if mods & Qt.ShiftModifier else
                                                    round(self.fps) if mods & Qt.AltModifier else 1)
            self._schritt(n)                          # Pfeile bewegen immer nur den Abspielkopf
        elif k in (Qt.Key_Up, Qt.Key_Down):
            if self.nur_ansehen:
                if self.blaettern:
                    self.blaettern(1 if k == Qt.Key_Down else -1)
            else:
                self.nachbar(1 if k == Qt.Key_Down else -1)
        elif self.nur_ansehen and k in (Qt.Key_C, Qt.Key_Delete, Qt.Key_Backspace, Qt.Key_Return, Qt.Key_Enter):
            pass                                      # Vorschau: keine Schnittwerkzeuge
        elif k == Qt.Key_C:
            self.schnitt_hier()
        elif k in (Qt.Key_Delete, Qt.Key_Backspace):
            self.schnitt_weg()
        elif k in (Qt.Key_Plus, Qt.Key_Equal):
            l.zoomen(2)
        elif k == Qt.Key_Minus:
            l.zoomen(1 / 2)
        elif k == Qt.Key_Z:
            l.zoom_setzen(ClipLeiste.PPF_BILD)
        elif k == Qt.Key_0 and mods & Qt.ControlModifier:
            l.zoom_setzen(None)
        elif k in (Qt.Key_Return, Qt.Key_Enter):
            self.accept()
        elif k == Qt.Key_Escape:
            if l.aktiv is not None:
                l.aktiv = None                        # erst die Auswahl aufheben
                l.update()
                self._anzeigen()
            elif self.eintraege == self._anfang or QMessageBox.question(
                    self, "Clip ansehen", "Geänderte Schnitte verwerfen?",
                    QMessageBox.Discard | QMessageBox.Cancel) == QMessageBox.Discard:
                self.reject()
        else:
            super().keyPressEvent(e)

    def done(self, r):
        self.player.schliessen()
        super().done(r)


class ClipLeiste(QWidget):
    """Lineal (Klick = Abspielkopf), Griffleiste mit den Anfassern (nur hier
    lassen sich Schnitte ziehen), Wellenform (Klick = Abspielkopf)."""
    positionGewaehlt = Signal(int)
    ansichtGeaendert = Signal()
    LINEAL = 22
    GRIFF = 18
    HOEHE = 130
    RAND = 10
    PPF_BILD = 14.0          # „Bildgenau“: so viele Pixel je Bild
    PPF_MAX = 40.0
    TOTZONE = 5              # Pixel – erst ab hier bewegt sich ein Anfasser

    def __init__(self, ansicht):
        super().__init__(ansicht)
        self.a = ansicht
        self.position = 0
        self.env = None
        self.aktiv = None
        self.links = 0.0
        self.ppf = None
        self._ziehen = None
        self.setFixedHeight(self.HOEHE)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)

    @property
    def n(self):
        return self.a.teil.frames

    @property
    def breite(self):
        return max(1, self.width() - 2 * self.RAND)

    def _ppf_min(self):
        return max(1e-5, self.breite / self.n)

    def _ppf(self):
        if self.ppf is None:
            self.ppf = self._ppf_min()
        return self.ppf

    @property
    def sichtbar(self):
        return self.breite / self._ppf()

    def _x(self, f):
        return self.RAND + (f - self.links) * self._ppf()

    def _f(self, x):
        return int(round(self.links + (x - self.RAND) / self._ppf()))

    def links_setzen(self, links):
        self.links = max(0.0, min(float(links), max(0.0, self.n - self.sichtbar)))
        self.update()
        self.ansichtGeaendert.emit()

    def zeigen(self, f):
        x = self._x(f)
        if x < self.RAND or x > self.width() - self.RAND:
            self.links_setzen(f - 0.5 * self.sichtbar)

    def zoom_setzen(self, ppf, um=None):
        """Zoom ändern; ``um`` (Standard: Abspielkopf) bleibt an seiner Stelle bzw. kommt in die Mitte."""
        um = self.position if um is None else um
        x = self._x(um)
        if not self.RAND <= x <= self.width() - self.RAND:
            x = self.RAND + self.breite / 2
        self.ppf = self._ppf_min() if ppf is None else min(self.PPF_MAX, max(self._ppf_min(), ppf))
        self.links_setzen(um - (x - self.RAND) / self.ppf)

    def zoomen(self, faktor, um=None):
        self.zoom_setzen(self._ppf() * faktor, um)

    def paintEvent(self, e):
        g = QPainter(self)
        g.fillRect(self.rect(), QColor("#1e1e1e"))
        b, h = self.width(), self.height()
        fps = self.a.fps
        ppf = self._ppf()
        g.setFont(QFont("DejaVu Sans", 8))
        L, G = self.LINEAL, self.GRIFF
        # Lineal
        g.fillRect(0, 0, b, L, QColor("#2a2a2a"))
        bilder_schritt = next((s for s in (1, 2, 5, 10, 25, 50) if s * ppf > 40), None)
        if bilder_schritt and ppf >= 4:
            t = int(self.links // bilder_schritt) * bilder_schritt
            g.setPen(QColor("#999"))
            while self._x(t) < b:
                x = self._x(t)
                if x >= self.RAND:
                    g.drawLine(QPointF(x, L - 7), QPointF(x, L))
                    g.drawText(QPointF(x + 2, 11), zeitcode(t, fps))
                t += bilder_schritt
            # jedes Bild ein Strich
            g.setPen(QColor("#666"))
            t = int(self.links)
            while self._x(t) < b:
                g.drawLine(QPointF(self._x(t), L - 3), QPointF(self._x(t), L))
                t += 1
        else:
            schritt = next((s for s in (1, 2, 5, 10, 30, 60, 300, 600) if s * fps * ppf > 70), 600)
            t = int(self.links // (schritt * fps)) * int(schritt * fps)
            g.setPen(QColor("#999"))
            while self._x(t) < b:
                x = self._x(t)
                if x >= self.RAND:
                    g.drawLine(QPointF(x, L - 7), QPointF(x, L))
                    g.drawText(QPointF(x + 2, 11), zeitcode(t, fps)[:-3])
                t += int(schritt * fps)
        # Griffleiste
        g.fillRect(0, L, b, G, QColor("#262626"))
        # Clip und Wellenform
        y0, hh = L + G, h - L - G - 14
        g.fillRect(QRectF(self._x(0), y0, self.n * ppf, hh), QColor("#34404a"))
        if self.env is not None and len(self.env):
            spalten = np.arange(self.RAND, b - self.RAND)
            frames = self.links + (spalten - self.RAND) / ppf
            idx = (frames / fps * 100).astype(np.int64)
            gueltig = (idx >= 0) & (idx < len(self.env)) & (frames < self.n)
            norm = self.env.max() + 1e-9
            breite = max(1, int(np.ceil(100 / fps / ppf)))
            g.setPen(QColor("#5fb0b0"))
            mitte = y0 + hh / 2
            for j in np.nonzero(gueltig)[0]:
                a = np.sqrt(self.env[idx[j]: idx[j] + breite].max() / norm) * hh / 2
                g.drawLine(QPointF(spalten[j], mitte - a), QPointF(spalten[j], mitte + a))
        # Schnitte (durchgezogen) und abgewählte Vorschläge (gestrichelt); unsichere orange
        for i, (f, _, an, sicher) in enumerate(self.a.eintraege):
            x = self._x(f)
            if x < -10 or x > b + 10:
                continue
            aktiv = i == self.aktiv
            farbe = QColor("#ffd200" if aktiv else "#e8e8e8" if sicher else "#ff9a30")
            if aktiv:                                   # gewählter Schnitt: Rahmen um den Anfasser
                g.fillRect(QRectF(x - 11, L, 22, G), QColor("#5a4a00"))
            g.setPen(QPen(farbe, 3 if aktiv else 1, Qt.SolidLine if an else Qt.DashLine))
            g.drawLine(QPointF(x, y0), QPointF(x, y0 + hh))
            g.setPen(QPen(QColor("#000") if an else farbe, 1))
            g.setBrush(farbe if an else Qt.NoBrush)
            g.drawPolygon(QPolygonF([QPointF(x - 8, L + 1), QPointF(x + 8, L + 1), QPointF(x, L + G - 1)]))
            g.setBrush(Qt.NoBrush)
        # Abspielkopf
        x = self._x(self.position)
        g.setPen(QPen(QColor("#ff4040"), 2))
        g.drawLine(QPointF(x, 0), QPointF(x, y0 + hh))
        g.setPen(QColor("#aaa"))
        if not self.a.nur_ansehen:
            g.drawText(QRectF(self.RAND, h - 13, b, 12), Qt.AlignLeft,
                   "durchgezogen = wird geschnitten · gestrichelt = abgewählt · orange = unsicher · gelb = gewählt · "
                   "Anfasser anklicken = wählen, gewählten ziehen = verschieben")

    def _anfasser(self, x):
        nah = [(abs(self._x(f) - x), i) for i, (f, *_r) in enumerate(self.a.eintraege)]
        nah = [x for x in nah if x[0] <= 9]
        return min(nah)[1] if nah else None

    def mousePressEvent(self, e):
        x, y = e.position().x(), e.position().y()
        if e.button() == Qt.MiddleButton:
            self._ziehen = ("schieben", x, self.links)
            return
        if self.LINEAL <= y < self.LINEAL + self.GRIFF and (i := self._anfasser(x)) is not None:
            if i == self.aktiv:
                # schon gewählt: ziehen (erst nach der Totzone)
                self._ziehen = ("anfasser", i, x, False)
            else:
                # erster Klick wählt nur und springt hin – verschoben wird nichts
                self.aktiv = i
                self._ziehen = ("gewaehlt",)
            self.positionGewaehlt.emit(self.a.eintraege[i][0])
        else:
            # Lineal oder Welle: nur der Abspielkopf
            self.aktiv = None
            self._ziehen = ("kopf",)
            self.positionGewaehlt.emit(self._f(x))
        self.update()
        self.a._anzeigen()

    def mouseMoveEvent(self, e):
        x, y = e.position().x(), e.position().y()
        if self._ziehen is None:
            i = self._anfasser(x) if self.LINEAL <= y < self.LINEAL + self.GRIFF else None
            self.setCursor(Qt.SizeHorCursor if i is not None and i == self.aktiv
                           else Qt.PointingHandCursor if i is not None else Qt.ArrowCursor)
            return
        if self._ziehen[0] == "gewaehlt":
            return
        art = self._ziehen[0]
        if art == "schieben":
            _, x0, links0 = self._ziehen
            self.links_setzen(links0 - (x - x0) / self._ppf())
        elif art == "kopf":
            self.positionGewaehlt.emit(self._f(x))
        elif art == "anfasser":
            _, i, x0, los = self._ziehen
            if not los and abs(x - x0) < self.TOTZONE:
                return                                # Zittern beim Anklicken verschiebt nichts
            self._ziehen = ("anfasser", i, x0, True)
            self.a.schnitt_setzen(i, self._f(x))
            self.positionGewaehlt.emit(self.a.eintraege[i][0])
        self.update()

    def mouseReleaseEvent(self, e):
        z = self._ziehen
        self._ziehen = None
        if z and z[0] == "anfasser" and z[3]:
            self.a._ordnen(self.a.eintraege[z[1]][0])

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            self.zoomen(1.25 if d > 0 else 0.8, self._f(e.position().x()))
        else:
            self.links_setzen(self.links - d / 120 * 0.1 * self.sichtbar)

    def resizeEvent(self, e):
        if self.ppf is not None and self.ppf < self._ppf_min():
            self.ppf = None
        self.ansichtGeaendert.emit()
