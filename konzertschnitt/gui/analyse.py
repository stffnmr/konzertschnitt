"""Material analysieren: Bericht mit Vorschlägen zum Ankreuzen und eine
Clip-Ansicht, in der sich die vorgeschlagenen Schnitte einer Datei prüfen,
verschieben, löschen und ergänzen lassen – mit denselben Griffen wie in der
Hauptzeitleiste (Anfasser ziehen, C setzt, Entf löscht, ←/→ bildweise).
"""

import threading

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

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
                   "„Anwenden“ klickst. Schnitte einer Datei lassen sich vorher in der Clip-Ansicht prüfen.")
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
        # je Bericht: Liste [frame, grund, angekreuzt]
        self.schnitte = {id(b): [[f.frame, f.grund, f.sicher] for f in b.funde] for b in berichte}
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
                frame, grund, an = eintrag
                it = QTreeWidgetItem([f"✂ bei {zeitcode(frame, fps)} – {grund}"])
                it.setCheckState(0, Qt.Checked if an else Qt.Unchecked)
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
        schnitte = [f for f, _, an in self.schnitte[id(b)] if an]
        d = ClipAnsicht(self.p, b.teil, schnitte, self)
        if d.exec() == QDialog.Accepted:
            alt = {f: g for f, g, _ in self.schnitte[id(b)]}
            self.schnitte[id(b)] = [[f, alt.get(f, "von Hand gesetzt bzw. verschoben"), True] for f in d.schnitte] + \
                [[f, g, False] for f, g, an in self.schnitte[id(b)] if not an and f not in d.schnitte]
            self.schnitte[id(b)].sort()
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
            frames = [f for f, _, an in self.schnitte[id(b)] if an]
            if frames:
                teilen[id(b.teil)] = (b.kamera, b.teil, frames)
        return zusammen, teilen


class ClipAnsicht(QDialog):
    """Eine Datei für sich: Video oben, darunter die Clip-Leiste mit den Schnitten."""

    def __init__(self, projekt, teil, schnitte, parent=None):
        super().__init__(parent)
        self.p = projekt
        self.teil = teil
        self.schnitte = sorted(schnitte)
        self.setWindowTitle(f"Clip ansehen – {teil.name}")
        self.resize(1200, 760)
        v = QVBoxLayout(self)
        self.player = Player()
        self.player.setFocusPolicy(Qt.NoFocus)
        v.addWidget(self.player, 1)
        # Abspielleiste – die Knöpfe nehmen nie den Fokus, damit Leertaste/Pfeile beim Dialog ankommen
        h = QHBoxLayout()
        self.knoepfe = {}
        for name, text, tipp, slot in (
                ("anfang", "⏮", "Zum Clipanfang (Pos1)", lambda: self.springen(0)),
                ("zurueck", "◀◀", "1 s zurück (Alt+←)", lambda: self._schritt(-round(self.fps))),
                ("bild_zurueck", "◀|", "Ein Bild zurück (←)", lambda: self._schritt(-1)),
                ("play", "▶", "Abspielen/Pause (Leertaste)", self.abspielen_umschalten),
                ("bild_vor", "|▶", "Ein Bild vor (→)", lambda: self._schritt(1)),
                ("vor", "▶▶", "1 s vor (Alt+→)", lambda: self._schritt(round(self.fps))),
                ("ende", "⏭", "Zum Clipende (Ende)", lambda: self.springen(self.teil.frames - 1))):
            k = QToolButton()
            k.setText(text)
            k.setToolTip(tipp)
            k.setFocusPolicy(Qt.NoFocus)
            k.setMinimumWidth(44 if name == "play" else 34)
            k.clicked.connect(slot)
            h.addWidget(k)
            self.knoepfe[name] = k
        self.zeit = QLabel()
        self.zeit.setFont(QFont("DejaVu Sans Mono", 12, QFont.Bold))
        h.addSpacing(8)
        h.addWidget(self.zeit)
        h.addStretch()
        v.addLayout(h)
        self.leiste = ClipLeiste(self)
        v.addWidget(self.leiste)
        hilfe = QLabel("Leertaste: Abspielen/Pause · ←/→: 1 Bild (Umschalt 5, Alt 1 s) · Pos1/Ende · Klick: Stelle · "
                       "Anfasser ziehen oder anklicken, dann ←/→ · C: Schnitt hier · Entf: Schnitt weg · "
                       "Strg+Mausrad: Zoom")
        hilfe.setWordWrap(True)
        hilfe.setStyleSheet("color: #999;")
        v.addWidget(hilfe)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Schnitte übernehmen")
        bb.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        for knopf in bb.buttons():
            knopf.setFocusPolicy(Qt.NoFocus)          # Leertaste spielt, statt einen Knopf zu drücken
            knopf.setAutoDefault(False)               # sonst holt sich Qt den Fokus doch für den Standardknopf
            knopf.setDefault(False)
        self.setFocusPolicy(Qt.StrongFocus)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self._anfang = sorted(schnitte)
        self.leiste.positionGewaehlt.connect(self.springen)
        self.fps = float(projekt.fps)
        self.player.laden(projekt.datei(teil.datei), self.fps, [teil.name], start=teil.beginn)
        self.player.ansicht(0, True, titel=teil.name)
        self._anzeigen()
        self.startTimer(40)
        threading.Thread(target=self._welle, daemon=True).start()

    def _welle(self):
        env = sync.teil_huellkurve(self.p, self.teil)
        self.leiste.env = env
        self.leiste.update()

    def springen(self, frame):
        frame = max(0, min(self.teil.frames - 1, int(frame)))
        self.player.springen(self.teil.beginn + frame)
        self.leiste.position = frame
        self.leiste.update()

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.setFocus)           # Tasten gehören dem Dialog, nicht einem Knopf

    def abspielen_umschalten(self):
        if not self.player.spielt and self.leiste.position >= self.teil.frames - 1:
            self.springen(0)                          # am Ende: von vorn
        self.player.abspielen_umschalten()
        self._anzeigen()

    def _schritt(self, n):
        self.player.pause()
        self.springen(self.leiste.position + n)
        self._anzeigen()

    def _anzeigen(self):
        self.knoepfe["play"].setText("⏸" if self.player.spielt else "▶")
        self.zeit.setText(f"{zeitcode(self.leiste.position, self.fps)} / {zeitcode(self.teil.frames, self.fps)}")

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
        if k == Qt.Key_Space:
            self.abspielen_umschalten()
        elif k == Qt.Key_Home:
            self._schritt(-l.position)
        elif k == Qt.Key_End:
            self._schritt(self.teil.frames - 1 - l.position)
        elif k in (Qt.Key_Left, Qt.Key_Right):
            n = (1 if k == Qt.Key_Right else -1) * (5 if e.modifiers() & Qt.ShiftModifier else
                                                    round(self.fps) if e.modifiers() & Qt.AltModifier else 1)
            if l.aktiv is not None:
                l.schnitt_ruecken(n)
            else:
                self._schritt(n)
        elif k == Qt.Key_C:
            if 0 < l.position < self.teil.frames and l.position not in self.schnitte:
                self.schnitte.append(l.position)
                self.schnitte.sort()
                l.aktiv = self.schnitte.index(l.position)
                l.update()
        elif k in (Qt.Key_Delete, Qt.Key_Backspace):
            if l.aktiv is not None:
                del self.schnitte[l.aktiv]
                l.aktiv = None
                l.update()
        elif k in (Qt.Key_Return, Qt.Key_Enter):
            self.accept()
        elif k == Qt.Key_Escape and sorted(self.schnitte) != self._anfang:
            if QMessageBox.question(self, "Clip ansehen", "Geänderte Schnitte verwerfen?",
                                    QMessageBox.Discard | QMessageBox.Cancel) == QMessageBox.Discard:
                self.reject()
        else:
            super().keyPressEvent(e)

    def done(self, r):
        self.player.schliessen()
        super().done(r)


class ClipLeiste(QWidget):
    positionGewaehlt = Signal(int)
    HOEHE = 110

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

    @property
    def n(self):
        return self.a.teil.frames

    def _ppf(self):
        if self.ppf is None:
            self.ppf = max(1e-4, (self.width() - 20) / self.n)
        return self.ppf

    def _x(self, f):
        return 10 + (f - self.links) * self._ppf()

    def _f(self, x):
        return int(round(self.links + (x - 10) / self._ppf()))

    def zeigen(self, f):
        x = self._x(f)
        if x < 10 or x > self.width() - 10:
            self.links = max(0.0, f - 0.5 * (self.width() - 20) / self._ppf())

    def schnitt_ruecken(self, n):
        s = self.a.schnitte
        i = self.aktiv
        links = s[i - 1] + 1 if i > 0 else 1
        rechts = s[i + 1] - 1 if i + 1 < len(s) else self.n - 1
        s[i] = max(links, min(rechts, s[i] + n))
        self.positionGewaehlt.emit(s[i])

    def paintEvent(self, e):
        g = QPainter(self)
        g.fillRect(self.rect(), QColor("#1e1e1e"))
        b, h = self.width(), self.height()
        fps = self.a.fps
        g.setFont(QFont("DejaVu Sans", 8))
        # Lineal
        schritt = next((s for s in (1, 2, 5, 10, 30, 60, 300, 600) if s * fps * self._ppf() > 70), 600)
        t = int(self.links // (schritt * fps)) * int(schritt * fps)
        g.setPen(QColor("#999"))
        while self._x(t) < b:
            x = self._x(t)
            if x >= 10:
                g.drawLine(QPointF(x, 14), QPointF(x, 20))
                g.drawText(QPointF(x + 2, 12), zeitcode(t, fps)[:-3])
            t += int(schritt * fps)
        # Clip und Wellenform
        y0, hh = 24, h - 34
        g.fillRect(QRectF(self._x(0), y0, self.n * self._ppf(), hh), QColor("#34404a"))
        if self.env is not None and len(self.env):
            spalten = np.arange(10, b - 10)
            frames = self.links + (spalten - 10) / self._ppf()
            idx = (frames / fps * 100).astype(np.int64)
            gueltig = (idx >= 0) & (idx < len(self.env))
            norm = self.env.max() + 1e-9
            breite = max(1, int(np.ceil(100 / fps / self._ppf())))
            g.setPen(QColor("#5fb0b0"))
            mitte = y0 + hh / 2
            for j in np.nonzero(gueltig)[0]:
                a = np.sqrt(self.env[idx[j]: idx[j] + breite].max() / norm) * hh / 2
                g.drawLine(QPointF(spalten[j], mitte - a), QPointF(spalten[j], mitte + a))
        # Schnitte mit Anfassern
        for i, f in enumerate(self.a.schnitte):
            x = self._x(f)
            aktiv = i == self.aktiv
            farbe = QColor("#ffd200" if aktiv else "#e8e8e8")
            g.setPen(QPen(farbe, 2 if aktiv else 1))
            g.drawLine(QPointF(x, y0), QPointF(x, y0 + hh))
            g.setPen(QPen(QColor("#000"), 1))
            g.setBrush(farbe)
            g.drawPolygon(QPolygonF([QPointF(x - 8, y0 - 2), QPointF(x + 8, y0 - 2), QPointF(x, y0 + 12)]))
            g.setBrush(Qt.NoBrush)
        # Abspielkopf
        x = self._x(self.position)
        g.setPen(QPen(QColor("#ff4040"), 2))
        g.drawLine(QPointF(x, 0), QPointF(x, h))
        g.setPen(QColor("#ccc"))
        g.drawText(QRectF(10, h - 12, 400, 12), Qt.AlignLeft,
                   f"{zeitcode(self.position, fps)}  ·  {len(self.a.schnitte)} Schnitt(e) → "
                   f"{len(self.a.schnitte) + 1} Teile")

    def _anfasser(self, x):
        nah = [(abs(self._x(f) - x), i) for i, f in enumerate(self.a.schnitte)]
        nah = [x for x in nah if x[0] <= 9]
        return min(nah)[1] if nah else None

    def mousePressEvent(self, e):
        x = e.position().x()
        i = self._anfasser(x)
        if i is not None:
            self.aktiv = i
            self._ziehen = i
            self.positionGewaehlt.emit(self.a.schnitte[i])
        else:
            self.aktiv = None
            self._ziehen = "kopf"
            self.positionGewaehlt.emit(self._f(x))
        self.update()

    def mouseMoveEvent(self, e):
        if self._ziehen is None:
            return
        f = self._f(e.position().x())
        if self._ziehen == "kopf":
            self.positionGewaehlt.emit(f)
        else:
            i = self._ziehen
            s = self.a.schnitte
            links = s[i - 1] + 1 if i > 0 else 1
            rechts = s[i + 1] - 1 if i + 1 < len(s) else self.n - 1
            s[i] = max(links, min(rechts, f))
            self.positionGewaehlt.emit(s[i])
        self.update()

    def mouseReleaseEvent(self, e):
        self._ziehen = None

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            f = self._f(e.position().x())
            self.ppf = min(16.0, max((self.width() - 20) / self.n, self._ppf() * (1.25 if d > 0 else 0.8)))
            self.links = max(0.0, f - (e.position().x() - 10) / self.ppf)
        else:
            self.links = max(0.0, self.links - d / 120 * 0.1 * (self.width() - 20) / self._ppf())
        self.update()

    def resizeEvent(self, e):
        if self.ppf is not None and self.ppf < (self.width() - 20) / self.n:
            self.ppf = None
