"""Zeitleiste: eine Zeile je Kamera, darunter der Master-Ton und die Marker.

Gespeichert und übergeben wird immer in Master-Frames. Gezeichnet wird auf
einer **Achse**: im Normalfall ist das die Master-Zeit, in der
Schnittvorschau die Zeit des fertigen Videos (Auslassungen zusammengeschoben).

Es gibt keine frei verschiebbaren Clips:

* Doppelklick auf eine Kamerazeile → diese Kamera liegt in diesem Abschnitt oben
* Schnittlinie ziehen → linker Clip länger, rechter kürzer (bleibt synchron)
* Klick/Ziehen ins Lineal oder leere Fläche → Abspielkopf
* Umschalt+Ziehen → Bereich markieren (für „Auslassen“)
* Mausrad → verschieben, Strg+Mausrad → zoomen, mittlere Maustaste ziehen → verschieben
* Auge/Lautsprecher im Spurkopf → Spur unsichtbar/stumm
"""

import bisect

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QMenu, QWidget

KOPF = 150
LINEAL = 26
SPUR = 36
MASTER = 56
MARKER = 22
FANG = 5             # Pixel, in denen eine Schnittlinie greifbar ist
PPF_MAX = 8.0        # stärkster Zoom: Pixel pro Bild

FARBEN = ["#e0604f", "#4fb06a", "#4f7fe0", "#d9a531", "#a35fd0", "#3fb7c2", "#d0609a", "#8a9a3a", "#c07040"]


def farbe(i):
    return QColor(FARBEN[i % len(FARBEN)])


def zeitcode(frame, fps):
    fps_i = max(1, round(fps))
    s, f = divmod(int(frame), fps_i)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}:{f:02d}"


class Achse:
    """Abbildung Master-Frame ↔ Achsen-Frame. Ohne Vorschau die Identität,
    in der Schnittvorschau die Zeit des fertigen Videos."""

    def __init__(self, projekt=None, vorschau=False):
        self.vorschau = bool(projekt and vorschau)
        if not projekt:
            self.bereiche, self.starts, self.laenge = [(0, 1)], [0], 1
            return
        self.bereiche = projekt.behaltene_bereiche() if self.vorschau else [(0, projekt.master_frames)]
        if not self.bereiche:
            self.bereiche = [(projekt.anfang, projekt.anfang + 1)]
        self.starts = []
        pos = 0
        for a, b in self.bereiche:
            self.starts.append(pos)
            pos += b - a
        self.laenge = pos
        self._von = [a for a, _ in self.bereiche]

    def zu_achse(self, m):
        """Master → Achse; Ausgelassenes fällt auf die nächste Fuge."""
        if not self.vorschau:
            return m
        i = bisect.bisect_right(self._von, m) - 1
        if i < 0:
            return 0
        a, b = self.bereiche[i]
        return self.starts[i] + min(m, b) - a

    def zu_master(self, x):
        if not self.vorschau:
            return x
        i = max(0, bisect.bisect_right(self.starts, x) - 1)
        a, b = self.bereiche[i]
        return min(b - 1, a + max(0, x - self.starts[i])) if x < self.laenge else self.bereiche[-1][1] - 1

    def zu_master_feld(self, xs):
        """Vektorisiert für die Wellenform (float-Frames)."""
        if not self.vorschau:
            return xs
        starts = np.array(self.starts, dtype=float)
        von = np.array(self._von, dtype=float)
        i = np.clip(np.searchsorted(starts, xs, side="right") - 1, 0, len(starts) - 1)
        return von[i] + (xs - starts[i])

    def stuecke(self, von, bis):
        """Master-Intervall → Liste von Achsen-Intervallen (ohne Ausgelassenes)."""
        if not self.vorschau:
            return [(von, bis)]
        aus = []
        for (a, b), s in zip(self.bereiche, self.starts):
            x0, x1 = max(a, von), min(b, bis)
            if x1 > x0:
                aus.append((s + x0 - a, s + x1 - a))
        return aus

    def fugen(self):
        """Achsen-Frames, an denen in der Vorschau etwas ausgelassen wurde,
        mit dem Master-Frame dahinter."""
        if not self.vorschau:
            return []
        return [(s, a) for (a, _), s in zip(self.bereiche[1:], self.starts[1:])]


class Zeitleiste(QWidget):
    positionGewaehlt = Signal(int)
    vorAenderung = Signal()
    geaendert = Signal()
    spurUmschalten = Signal(str, str)        # (Kamera oder "Master", "sichtbar"/"ton")
    kameraGewaehlt = Signal(int, str)        # (Frame, Kamera) – Doppelklick
    ansichtGeaendert = Signal()              # Zoom oder Verschiebung (für Regler/Bildlaufleiste)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.p = None
        self.env = None
        self.achse = Achse()
        self.position = 0         # Master-Frame
        self.links = 0.0          # Achsen-Frame am linken Rand
        self.ppf = 0.05           # Pixel pro Frame
        self.auswahl = None       # (von, bis) in Master-Frames
        self._ziehen = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setMinimumHeight(LINEAL + SPUR * 2 + MASTER + MARKER + 4)

    # ---------- Daten ----------

    def projekt_setzen(self, projekt, huellkurve=None):
        self.p = projekt
        self.env = huellkurve
        self.achse = Achse(projekt, self.achse.vorschau)
        self.setMinimumHeight(self._hoehe())
        self.alles_zeigen()

    def vorschau_setzen(self, an):
        """Achse umschalten; der Abspielkopf bleibt an derselben Bildschirmstelle."""
        x = self._x(self.position)
        self.achse = Achse(self.p, an)
        self.ppf = max(self.ppf_min, self.ppf)
        self._links_setzen(self.achse.zu_achse(self.position) - (x - KOPF) / self.ppf)
        self.update()

    def neu_berechnen(self):
        """Nach Änderungen an Auslassungen/Anfang/Ende."""
        self.achse = Achse(self.p, self.achse.vorschau)
        self._links_setzen(self.links)
        self.update()

    def _hoehe(self):
        n = len(self.p.kameras) if self.p else 2
        return LINEAL + n * SPUR + MASTER + MARKER + 4

    def position_setzen(self, frame, folgen=True):
        self.position = frame
        if folgen and self.p:
            x = self._x(frame)
            if x < KOPF or x > self.width() - 20:
                self._links_setzen(self.achse.zu_achse(frame) - 0.1 * self.sichtbar)
        self.update()

    # ---------- Koordinaten ----------

    @property
    def sichtbar(self):
        """Wie viele Achsen-Frames in die Breite passen."""
        return max(1.0, (self.width() - KOPF) / self.ppf)

    @property
    def ppf_min(self):
        return max(1e-5, (self.width() - KOPF - 10) / max(1, self.achse.laenge))

    def _x(self, master):
        return KOPF + (self.achse.zu_achse(master) - self.links) * self.ppf

    def _xa(self, achse):
        return KOPF + (achse - self.links) * self.ppf

    def _frame(self, x):
        """Pixel → Master-Frame."""
        return int(self.achse.zu_master(int(round(self.links + (x - KOPF) / self.ppf))))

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

    def _links_setzen(self, links):
        maximal = max(0.0, self.achse.laenge - self.sichtbar * 0.9)
        self.links = min(max(0.0, links), maximal)
        self.update()
        self.ansichtGeaendert.emit()

    def verschieben_auf(self, links):
        self._links_setzen(links)

    def alles_zeigen(self):
        if not self.p:
            return
        self.ppf = self.ppf_min
        self._links_setzen(0)

    def zoom_setzen(self, ppf, um_master=None):
        """Zoom ändern; die Stelle um_master (Standard: Abspielkopf, sonst
        Bildmitte) bleibt an ihrem Platz."""
        if um_master is None:
            x = self._x(self.position)
            um_master = self.position if KOPF <= x <= self.width() else self._frame((KOPF + self.width()) / 2)
        x = self._x(um_master)
        self.ppf = min(PPF_MAX, max(self.ppf_min, ppf))
        self._links_setzen(self.achse.zu_achse(um_master) - (x - KOPF) / self.ppf)

    def zoomen(self, faktor, um_master=None):
        self.zoom_setzen(self.ppf * faktor, um_master)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.p and self.ppf < self.ppf_min * 1.05:
            self.alles_zeigen()
        else:
            self.ansichtGeaendert.emit()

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
        n = len(p.kameras)
        fps = float(p.fps)
        vorschau = self.achse.vorschau
        g.setFont(QFont("DejaVu Sans", 9))

        # Lineal (in Achsen-Zeit: Master-Zeit bzw. Zeit im fertigen Video)
        g.fillRect(0, 0, b, LINEAL, QColor("#2a3a2a" if vorschau else "#2a2a2a"))
        schritt = next((s for s in (1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600)
                        if s * fps * self.ppf > 80), 3600)
        schritt_f = int(schritt * fps)
        t = (int(max(0, self.links)) // schritt_f) * schritt_f
        g.setPen(QColor("#999"))
        while t <= self.links + self.sichtbar:
            x = self._xa(t)
            if x >= KOPF:
                g.drawLine(QPointF(x, LINEAL - 8), QPointF(x, LINEAL))
                g.drawText(QPointF(x + 3, LINEAL - 10), zeitcode(t, fps)[:-3])
            t += schritt_f
        if self.ppf >= 3:                       # Einzelbilder sichtbar → feine Striche
            t = int(self.links)
            while t <= self.links + self.sichtbar:
                x = self._xa(t)
                if x >= KOPF:
                    g.drawLine(QPointF(x, LINEAL - 3), QPointF(x, LINEAL))
                t += 1

        # Kamerazeilen: vorhandenes Material hell, oben liegende Abschnitte kräftig
        for i, k in enumerate(p.kameras):
            y = LINEAL + i * SPUR
            g.fillRect(KOPF, y, b - KOPF, SPUR - 1, QColor("#262626"))
            hell = QColor(farbe(i))
            hell.setAlpha(55)
            for tl in k.teile:
                mb = tl.master_bereich(p.fps)
                if mb:
                    self._balken(g, mb[0], mb[1], y + 4, SPUR - 9, hell)
        namen = [k.name for k in p.kameras]
        for idx, a in enumerate(p.schnitt):
            if a.kamera not in namen:
                continue
            i = namen.index(a.kamera)
            c = farbe(i)
            if not p.kameras[i].sichtbar:
                c = c.darker(250)
            self._balken(g, a.ab, p.abschnitt_ende(idx), LINEAL + i * SPUR + 4, SPUR - 9, c)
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
            if vorschau and p.ausgelassen(m.bei):
                continue
            x = self._x(m.bei)
            if KOPF <= x <= b:
                g.setPen(QColor("#f0d060"))
                g.drawLine(QPointF(x, yk), QPointF(x, yk + MARKER))
                g.drawText(QPointF(x + 3, yk + 15), m.titel)

        unten = yk + MARKER
        if vorschau:
            # Fugen: hier wurde etwas ausgelassen (Ton wird übergeblendet)
            for xa, m in self.achse.fugen():
                x = self._xa(xa)
                if KOPF <= x <= b:
                    a = next((a for a in p.auslassungen if a.bis == m), None)
                    g.setPen(QPen(QColor("#ffb000"), 2, Qt.DashLine))
                    g.drawLine(QPointF(x, LINEAL), QPointF(x, unten))
                    g.setBrush(QColor("#000" if a and a.schwarz else "#ffb000"))
                    g.setPen(QPen(QColor("#ffb000"), 1))
                    g.drawPolygon(QPolygonF([QPointF(x - 6, LINEAL), QPointF(x + 6, LINEAL),
                                             QPointF(x, LINEAL + 9)]))
                    g.setBrush(Qt.NoBrush)
        else:
            for a in p.auslassungen:
                r = QRectF(self._x(a.von), LINEAL, (a.bis - a.von) * self.ppf, unten - LINEAL)
                g.fillRect(r, QColor(0, 0, 0, 170 if a.schwarz else 130))
                g.fillRect(r, QBrush(QColor("#777"), Qt.BDiagPattern))
            if p.anfang > 0:
                g.fillRect(QRectF(self._x(0), LINEAL, p.anfang * self.ppf, unten - LINEAL), QColor(0, 0, 0, 150))
            if p.ende is not None:
                g.fillRect(QRectF(self._x(p.ende), LINEAL, (p.master_frames - p.ende) * self.ppf, unten - LINEAL),
                           QColor(0, 0, 0, 150))

        # Schnittlinien
        for idx, a in enumerate(p.schnitt[1:], 1):
            if vorschau and p.ausgelassen(a.ab):
                continue
            x = self._x(a.ab)
            if KOPF <= x <= b:
                aktiv = self._ziehen and self._ziehen[0] == "schnitt" and self._ziehen[1] == idx
                g.setPen(QPen(QColor("#ffffff" if aktiv else "#dddddd"), 2 if aktiv else 1))
                g.drawLine(QPointF(x, LINEAL), QPointF(x, LINEAL + n * SPUR))

        # Auswahl
        if self.auswahl:
            von, bis = sorted(self.auswahl)
            for a0, a1 in self.achse.stuecke(von, bis):
                g.fillRect(QRectF(self._xa(a0), 0, (a1 - a0) * self.ppf, unten), QColor(80, 140, 255, 60))

        # Spurköpfe
        g.fillRect(0, 0, KOPF, unten, QColor("#303030"))
        g.setPen(QColor("#9fd09f" if vorschau else "#ccc"))
        g.drawText(QRectF(6, 0, KOPF - 8, LINEAL), Qt.AlignVCenter,
                   "Schnittvorschau" if vorschau else "Master-Zeit")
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
        """Master-Intervall als Balken (in der Vorschau ggf. mehrere Stücke)."""
        for a0, a1 in self.achse.stuecke(von, bis):
            x0 = max(KOPF, self._xa(a0))
            x1 = min(self.width(), self._xa(a1))
            if x1 > x0:
                g.fillRect(QRectF(x0, y, max(1.0, x1 - x0), h), pinsel)

    def _knopf(self, g, x, y, text, an):
        g.fillRect(QRectF(x, y, 20, 20), QColor("#4a4a4a" if an else "#2a2a2a"))
        g.setPen(QColor("#fff" if an else "#777"))
        g.drawText(QRectF(x, y, 20, 20), Qt.AlignCenter, text)

    def _welle(self, g, y, h):
        """Hüllkurve (100 Hz) pro Pixelspalte als Maximum."""
        fps = float(self.p.fps)
        env = self.env
        spalten = np.arange(KOPF, self.width())
        achse = self.links + (spalten - KOPF) / self.ppf
        frames = self.achse.zu_master_feld(achse)
        idx = (frames / fps * 100).astype(np.int64)
        breite = max(1, int(np.ceil(100 / fps / self.ppf)))
        gueltig = (idx >= 0) & (idx < len(env)) & (achse < self.achse.laenge)
        if not gueltig.any():
            return
        norm = env.max() + 1e-9
        g.setPen(QColor("#5fb0b0"))
        mitte = y + h / 2
        for j in np.nonzero(gueltig)[0]:
            wert = env[idx[j]: idx[j] + breite].max()
            a = np.sqrt(wert / norm) * h / 2
            g.drawLine(QPointF(spalten[j], mitte - a), QPointF(spalten[j], mitte + a))

    # ---------- Maus ----------

    def _schnitt_bei(self, x):
        for idx, a in enumerate(self.p.schnitt[1:], 1):
            if self.achse.vorschau and self.p.ausgelassen(a.ab):
                continue
            if abs(self._x(a.ab) - x) <= FANG:
                return idx
        return None

    def mousePressEvent(self, e):
        if not self.p:
            return
        x, y = e.position().x(), e.position().y()
        if e.button() == Qt.MiddleButton:
            self._ziehen = ("schieben", x, self.links)
            self.setCursor(Qt.ClosedHandCursor)
            return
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
        if self._ziehen is None:
            art, _ = self._zeile(e.position().y())
            ueber = art == "kamera" and x >= KOPF and self._schnitt_bei(x) is not None
            self.setCursor(Qt.SizeHorCursor if ueber else Qt.ArrowCursor)
            return
        if self._ziehen[0] == "schieben":
            _, x0, links0 = self._ziehen
            self._links_setzen(links0 - (x - x0) / self.ppf)
            return
        frame = max(0, self._frame(x))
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
        if self._ziehen and self._ziehen[0] == "schieben":
            self.setCursor(Qt.ArrowCursor)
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
        if self.achse.vorschau:
            # In der Vorschau: Auslassung an der nächsten Fuge
            fuge = min(self.achse.fugen(), key=lambda f: abs(self._xa(f[0]) - e.position().x()), default=None)
            if fuge and abs(self._xa(fuge[0]) - e.position().x()) < 12:
                a = next((x for x in self.p.auslassungen if x.bis == fuge[1]), None)
        if a:
            menue.addAction("Auslassung wiederherstellen", lambda: self._wiederherstellen(a.von))
            menue.addAction("Schwarzblende an/aus", lambda: self._schwarz_umschalten(a))
        if not menue.isEmpty():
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
            self._links_setzen(self.links - d / 120 * 0.1 * self.sichtbar)
