"""Zeitleiste: eine Zeile je Kamera, darunter der Master-Ton und die Marker.

Alles in Master-Frames. Es gibt keine frei verschiebbaren Clips:

* Doppelklick auf eine Kamerazeile → diese Kamera liegt in diesem Abschnitt oben
* Schnittlinie ziehen → linker Clip länger, rechter kürzer (bleibt synchron)
* Klick/Ziehen ins Lineal oder leere Fläche → Abspielkopf
* Umschalt+Ziehen → Bereich markieren (für „Auslassen“)
* Mausrad → scrollen, Strg+Mausrad → zoomen
* Auge/Lautsprecher im Spurkopf → Spur unsichtbar/stumm
"""

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

KOPF = 150
LINEAL = 26
SPUR = 36
MASTER = 56
MARKER = 22
FANG = 5             # Pixel, in denen eine Schnittlinie greifbar ist

FARBEN = ["#e0604f", "#4fb06a", "#4f7fe0", "#d9a531", "#a35fd0", "#3fb7c2", "#d0609a", "#8a9a3a", "#c07040"]


def farbe(i):
    return QColor(FARBEN[i % len(FARBEN)])


def zeitcode(frame, fps):
    fps_i = max(1, round(fps))
    s, f = divmod(int(frame), fps_i)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}:{f:02d}"


class Zeitleiste(QWidget):
    positionGewaehlt = Signal(int)
    vorAenderung = Signal()
    geaendert = Signal()
    spurUmschalten = Signal(str, str)        # (Kamera oder "Master", "sichtbar"/"ton")
    kameraGewaehlt = Signal(int, str)        # (Frame, Kamera) – Doppelklick

    def __init__(self, parent=None):
        super().__init__(parent)
        self.p = None
        self.env = None
        self.position = 0
        self.links = 0.0          # Frame am linken Rand
        self.ppf = 0.05           # Pixel pro Frame
        self.auswahl = None       # (von, bis)
        self._ziehen = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setMinimumHeight(LINEAL + SPUR * 2 + MASTER + MARKER + 4)

    # ---------- Daten ----------

    def projekt_setzen(self, projekt, huellkurve=None):
        self.p = projekt
        self.env = huellkurve
        self.setMinimumHeight(self._hoehe())
        self.alles_zeigen()

    def _hoehe(self):
        n = len(self.p.kameras) if self.p else 2
        return LINEAL + n * SPUR + MASTER + MARKER + 4

    def position_setzen(self, frame, folgen=True):
        self.position = frame
        if folgen and self.p:
            x = self._x(frame)
            breite = self.width() - KOPF
            if x < KOPF or x > self.width() - 20:
                self.links = max(0.0, frame - 0.1 * breite / self.ppf)
        self.update()

    # ---------- Koordinaten ----------

    def _x(self, frame):
        return KOPF + (frame - self.links) * self.ppf

    def _frame(self, x):
        return int(round(self.links + (x - KOPF) / self.ppf))

    def _zeile(self, y):
        """('lineal'|'kamera'|'master'|'marker', index)"""
        if y < LINEAL:
            return "lineal", None
        y -= LINEAL
        n = len(self.p.kameras)
        if y < n * SPUR:
            return "kamera", int(y // SPUR)
        y -= n * SPUR
        if y < MASTER:
            return "master", None
        return "marker", None

    def alles_zeigen(self):
        if not self.p:
            return
        self.ppf = max(1e-4, (self.width() - KOPF - 10) / max(1, self.p.master_frames))
        self.links = 0
        self.update()

    def zoomen(self, faktor, um_frame=None):
        if um_frame is None:
            um_frame = self.position
        x = self._x(um_frame)
        self.ppf = min(20.0, max(1e-4, self.ppf * faktor))
        self.links = max(0.0, um_frame - (x - KOPF) / self.ppf)
        self.update()

    def resizeEvent(self, e):
        if self.p and self.ppf * self.p.master_frames < 50:
            self.alles_zeigen()
        super().resizeEvent(e)

    # ---------- Zeichnen ----------

    def paintEvent(self, e):
        g = QPainter(self)
        g.fillRect(self.rect(), QColor("#1e1e1e"))
        if not self.p:
            g.setPen(QColor("#888"))
            g.drawText(self.rect(), Qt.AlignCenter, "Kein Projekt geladen – Datei › Öffnen oder Neu")
            return
        p = self.p
        b = self.width()
        f0, f1 = self._frame(KOPF), self._frame(b)
        n = len(p.kameras)
        g.setFont(QFont("DejaVu Sans", 9))

        # Lineal
        g.fillRect(0, 0, b, LINEAL, QColor("#2a2a2a"))
        fps = float(p.fps)
        schritt_s = next(s for s in (1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600)
                         if s * fps * self.ppf > 80)
        t = (max(0, f0) // int(schritt_s * fps)) * int(schritt_s * fps)
        g.setPen(QColor("#999"))
        while t <= f1:
            x = self._x(t)
            if x >= KOPF:
                g.drawLine(QPointF(x, LINEAL - 8), QPointF(x, LINEAL))
                g.drawText(QPointF(x + 3, LINEAL - 10), zeitcode(t, fps)[:-3])
            t += int(schritt_s * fps)

        # Kamerazeilen
        for i, k in enumerate(p.kameras):
            y = LINEAL + i * SPUR
            g.fillRect(KOPF, y, b - KOPF, SPUR - 1, QColor("#262626"))
            hell = QColor(farbe(i))
            hell.setAlpha(55)
            for tl in k.teile:
                mb = tl.master_bereich(p.fps)
                if mb:
                    self._balken(g, mb[0], mb[1], y + 4, SPUR - 9, hell)
        # aktive Abschnitte
        namen = [k.name for k in p.kameras]
        for idx, a in enumerate(p.schnitt):
            ende = p.abschnitt_ende(idx)
            if ende < f0 or a.ab > f1 or a.kamera not in namen:
                continue
            i = namen.index(a.kamera)
            y = LINEAL + i * SPUR
            c = farbe(i)
            if not p.kameras[i].sichtbar:
                c = c.darker(250)
            self._balken(g, a.ab, ende, y + 4, SPUR - 9, c)
        for von, bis, kam in p.luecken():
            i = namen.index(kam)
            self._balken(g, von, bis, LINEAL + i * SPUR + 4, SPUR - 9,
                         QBrush(QColor("#ff3030"), Qt.DiagCrossPattern))

        # Master-Wellenform
        ym = LINEAL + n * SPUR
        g.fillRect(KOPF, ym, b - KOPF, MASTER - 1, QColor("#222a2a"))
        if self.env is not None and len(self.env):
            self._welle(g, ym, MASTER - 2)

        # Marker
        yk = ym + MASTER
        g.fillRect(KOPF, yk, b - KOPF, MARKER, QColor("#242424"))
        for m in p.marker:
            x = self._x(m.bei)
            if KOPF <= x <= b:
                g.setPen(QColor("#f0d060"))
                g.drawLine(QPointF(x, yk), QPointF(x, yk + MARKER))
                g.drawText(QPointF(x + 3, yk + 15), m.titel)

        unten = yk + MARKER
        # Auslassungen
        for a in p.auslassungen:
            g.fillRect(QRectF(self._x(a.von), LINEAL, (a.bis - a.von) * self.ppf, unten - LINEAL),
                       QColor(0, 0, 0, 170 if a.schwarz else 130))
            g.fillRect(QRectF(self._x(a.von), LINEAL, (a.bis - a.von) * self.ppf, unten - LINEAL),
                       QBrush(QColor("#777"), Qt.BDiagPattern))
        if p.anfang > 0:
            g.fillRect(QRectF(self._x(0), LINEAL, p.anfang * self.ppf, unten - LINEAL), QColor(0, 0, 0, 150))
        if p.ende is not None:
            g.fillRect(QRectF(self._x(p.ende), LINEAL, (p.master_frames - p.ende) * self.ppf, unten - LINEAL),
                       QColor(0, 0, 0, 150))

        # Schnittlinien
        for idx, a in enumerate(p.schnitt[1:], 1):
            x = self._x(a.ab)
            if KOPF <= x <= b:
                aktiv = self._ziehen and self._ziehen[0] == "schnitt" and self._ziehen[1] == idx
                g.setPen(QPen(QColor("#ffffff" if aktiv else "#dddddd"), 2 if aktiv else 1))
                g.drawLine(QPointF(x, LINEAL), QPointF(x, LINEAL + n * SPUR))

        # Auswahl
        if self.auswahl:
            von, bis = sorted(self.auswahl)
            g.fillRect(QRectF(self._x(von), 0, (bis - von) * self.ppf, unten), QColor(80, 140, 255, 60))

        # Spurköpfe
        g.fillRect(0, 0, KOPF, unten, QColor("#303030"))
        g.setPen(QColor("#ccc"))
        g.drawText(QRectF(6, 0, KOPF - 8, LINEAL), Qt.AlignVCenter, zeitcode(self.position, fps))
        for i, k in enumerate(p.kameras):
            y = LINEAL + i * SPUR
            g.fillRect(0, y + 4, 6, SPUR - 9, farbe(i))
            g.setPen(QColor("#eee"))
            g.drawText(QRectF(12, y, KOPF - 60, SPUR), Qt.AlignVCenter, f"{i + 1}  {k.name}")
            self._knopf(g, KOPF - 46, y + 8, "👁" if k.sichtbar else "–", k.sichtbar)
            self._knopf(g, KOPF - 24, y + 8, "🔊" if k.ton else "🔇", k.ton)
        g.setPen(QColor("#eee"))
        g.drawText(QRectF(12, ym, KOPF - 40, MASTER), Qt.AlignVCenter, "Master")
        self._knopf(g, KOPF - 24, ym + MASTER / 2 - 10, "🔇" if p.master.stumm else "🔊", not p.master.stumm)
        g.drawText(QRectF(12, yk, KOPF - 20, MARKER), Qt.AlignVCenter, "Lieder")

        # Abspielkopf
        x = self._x(self.position)
        if x >= KOPF:
            g.setPen(QPen(QColor("#ff4040"), 2))
            g.drawLine(QPointF(x, 0), QPointF(x, unten))

    def _balken(self, g, von, bis, y, h, pinsel):
        x0 = max(KOPF, self._x(von))
        x1 = min(self.width(), self._x(bis))
        if x1 > x0:
            g.fillRect(QRectF(x0, y, max(1.0, x1 - x0), h), pinsel)

    def _knopf(self, g, x, y, text, an):
        g.fillRect(QRectF(x, y, 20, 20), QColor("#4a4a4a" if an else "#2a2a2a"))
        g.setPen(QColor("#fff" if an else "#777"))
        g.drawText(QRectF(x, y, 20, 20), Qt.AlignCenter, text)

    def _welle(self, g, y, h):
        """Hüllkurve (100 Hz) pro Pixelspalte als Maximum."""
        fps = float(self.p.fps)
        b = self.width()
        spalten = np.arange(KOPF, b)
        frames = self.links + (spalten - KOPF) / self.ppf
        idx = (frames / fps * 100).astype(np.int64)
        idx2 = ((frames + 1 / self.ppf) / fps * 100).astype(np.int64)
        gueltig = (idx >= 0) & (idx < len(self.env))
        if not gueltig.any():
            return
        env = self.env
        maxima = np.zeros(len(spalten))
        for j in np.nonzero(gueltig)[0]:
            a, z = idx[j], max(idx[j] + 1, min(len(env), idx2[j]))
            maxima[j] = env[a:z].max()
        maxima = np.sqrt(maxima / (env.max() + 1e-9))
        g.setPen(QColor("#5fb0b0"))
        mitte = y + h / 2
        for j in np.nonzero(gueltig)[0]:
            a = maxima[j] * h / 2
            g.drawLine(QPointF(spalten[j], mitte - a), QPointF(spalten[j], mitte + a))

    # ---------- Maus ----------

    def _schnitt_bei(self, x):
        for idx, a in enumerate(self.p.schnitt[1:], 1):
            if abs(self._x(a.ab) - x) <= FANG:
                return idx
        return None

    def mousePressEvent(self, e):
        if not self.p:
            return
        x, y = e.position().x(), e.position().y()
        art, i = self._zeile(y)
        if x < KOPF:
            self._kopf_klick(art, i, x, y)
            return
        frame = self._frame(x)
        if e.button() == Qt.RightButton:
            self._kontextmenue(e, art, i, frame)
            return
        if e.modifiers() & Qt.ShiftModifier:
            self._ziehen = ("auswahl", frame)
            self.auswahl = (frame, frame)
        elif art == "kamera" and (s := self._schnitt_bei(x)) is not None:
            self.vorAenderung.emit()
            self._ziehen = ("schnitt", s)
        else:
            self._ziehen = ("kopf",)
            self.positionGewaehlt.emit(max(0, frame))
        self.update()

    def mouseMoveEvent(self, e):
        if not self.p:
            return
        x = e.position().x()
        frame = max(0, self._frame(x))
        if self._ziehen is None:
            art, _ = self._zeile(e.position().y())
            ueber = art == "kamera" and x >= KOPF and self._schnitt_bei(x) is not None
            self.setCursor(Qt.SizeHorCursor if ueber else Qt.ArrowCursor)
            return
        if self._ziehen[0] == "schnitt":
            self.p.schnitt_verschieben(self._ziehen[1], frame)
            self.positionGewaehlt.emit(self.p.schnitt[self._ziehen[1]].ab)
            self.geaendert.emit()
        elif self._ziehen[0] == "auswahl":
            self.auswahl = (self._ziehen[1], frame)
        else:
            self.positionGewaehlt.emit(frame)
        self.update()

    def mouseReleaseEvent(self, e):
        if self._ziehen and self._ziehen[0] == "auswahl" and self.auswahl[0] == self.auswahl[1]:
            self.auswahl = None
        self._ziehen = None
        self.update()

    def mouseDoubleClickEvent(self, e):
        if not self.p:
            return
        art, i = self._zeile(e.position().y())
        if art == "kamera" and e.position().x() >= KOPF:
            self.kameraGewaehlt.emit(self._frame(e.position().x()), self.p.kameras[i].name)

    def _kopf_klick(self, art, i, x, y):
        if art == "kamera":
            k = self.p.kameras[i]
            if KOPF - 46 <= x < KOPF - 26:
                self.spurUmschalten.emit(k.name, "sichtbar")
            elif x >= KOPF - 24:
                self.spurUmschalten.emit(k.name, "ton")
        elif art == "master" and x >= KOPF - 24:
            self.spurUmschalten.emit("Master", "ton")

    def _kontextmenue(self, e, art, i, frame):
        menue = QMenu(self)
        if art == "kamera":
            name = self.p.kameras[i].name
            menue.addAction(f"„{name}“ in diesem Abschnitt nach oben",
                            lambda: self.kameraGewaehlt.emit(frame, name))
        a = self.p.auslassung_bei(frame)
        if a:
            menue.addAction("Auslassung wiederherstellen", lambda: self._wiederherstellen(frame))
            menue.addAction("Schwarzblende an/aus", lambda: self._schwarz_umschalten(a))
        menue.exec(e.globalPosition().toPoint())

    def _wiederherstellen(self, frame):
        self.vorAenderung.emit()
        self.p.wiederherstellen(frame)
        self.geaendert.emit()

    def _schwarz_umschalten(self, a):
        self.vorAenderung.emit()
        a.schwarz = not a.schwarz
        self.geaendert.emit()

    def wheelEvent(self, e):
        if not self.p:
            return
        d = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            self.zoomen(1.25 if d > 0 else 0.8, self._frame(e.position().x()))
        else:
            self.links = max(0.0, self.links - d / 120 * 80 / self.ppf)
            self.update()
