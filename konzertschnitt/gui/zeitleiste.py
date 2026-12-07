"""Zeitleiste: oben die Wiedergabespur, darunter eine Spur je Kamera, der
Master-Ton und die Lied-Marker.

Gespeichert und übergeben wird immer in Master-Frames. Gezeichnet wird auf
einer **Achse**: im Normalfall ist das die Master-Zeit, in der
Schnittvorschau die Zeit des fertigen Videos (Auslassungen zusammengeschoben).

Es gibt keine frei verschiebbaren Clips. Ein Clip ist der Abschnitt einer
Spur zwischen zwei Schnitten; Schnitte gehen immer durch alle Spuren.

* Clip in die Wiedergabespur ziehen oder doppelklicken → er kommt hoch, der
  bisherige Clip dort geht in seine eigene Spur zurück („nach Hause“)
* Clip aus der Wiedergabespur herausziehen oder doppelklicken → nach Hause
* Klick auf einen Spurkopf (auch Wiedergabe) → der Monitor zeigt diese Spur
* Werkzeuge (Knöpfe über der Zeitleiste): Auswahl, Lasso (Rechteck markiert
  Clips), Schieben (= Material ausrichten), Schnitt (Klick schneidet an der
  Mauslinie, Mausrad = 1 Bild), Schnitte bearbeiten, Lupe (Klick näher,
  Rechts-/Umschalt-/Alt-Klick weiter weg, Ziehen = genau diesen Bereich)
* Strg gehalten: Hand – Ziehen verschiebt die Zeitleiste (in jedem Werkzeug)
* Schnitte bearbeiten: Anfasser über der Wiedergabespur ziehen
* Material ausrichten (eigener Modus): nur in diesem Modus lassen sich Clips
  verschieben – dann in allen Spuren, nie über einen Nachbarn,
  vor den Anfang nur durch Verschieben des ganzen Projekts. Am Clip-Rand
  (Doppelpfeil) kürzen/verlängern, das Bild bleibt dabei synchron. Clips
  rasten an 0, am Abspielkopf und an Nachbarn ein. Umschalt+Ziehen in den
  Spuren zieht ein Auswahlrechteck, Umschalt+Klick nimmt einen Clip dazu
  oder heraus; markierte Clips bewegen sich gemeinsam. Rechtsklick: teilen,
  in den Korb, entfernen, ersetzen. Clips aus dem Korb werden in ihre Spur
  gezogen. Vorschläge erscheinen gestrichelt.
* Abspielkopf: nur Klick/Ziehen im Zeitlineal. Ein Klick in eine Spur ändert weder
  Abspielkopf noch gezeigte Spur.
* Mauslinie: eine feine Linie folgt der Maus bildgenau, Zeit oben im Lineal.
* Umschalt+Ziehen (außer in den Spuren beim Ausrichten) → Zeitbereich markieren
  (für Auslassen: X bzw. Umschalt+X)
* Mausrad → verschieben, Strg+Mausrad → zoomen, Strg+Ziehen oder mittlere Maustaste → verschieben
* Auge/Lautsprecher im Spurkopf → Spur unsichtbar/stumm
"""

import bisect
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QFont, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication, QInputDialog, QMenu, QToolTip, QWidget

MIME = "application/x-konzertschnitt-teil"     # Ziehen aus dem Korb

KOPF = 150
LINEAL = 26
GRIFF = 18           # Leiste für die Schnitt-Anfasser
WIEDER = 40          # Wiedergabespur
LUFT = 6
SPUR = 36
KNOPF_B = 22         # Knöpfe ✓ → ✗ an Vorschlägen
MASTER = 56
MARKER = 22
WIEDER_Y = LINEAL + GRIFF
SPUREN_Y = WIEDER_Y + WIEDER + LUFT
RAND = 7             # Pixel, in denen ein Clip-Rand (Kürzen/Verlängern) greifbar ist
RAST = 8             # Pixel, in denen ein Clip an 0, Abspielkopf oder Nachbarn einrastet
GRIFF_B = 18         # Breite eines Anfassers
PPF_MAX = 40.0       # stärkster Zoom: Pixel pro Bild
LUFT_PX = 80         # so viel Platz (≈ 2 cm) bleibt hinter dem letzten Clip frei

FARBEN = ["#e0604f", "#4fb06a", "#4f7fe0", "#d9a531", "#a35fd0", "#3fb7c2", "#d0609a", "#8a9a3a", "#c07040"]


def farbe(i):
    return QColor(FARBEN[i % len(FARBEN)])


def zeitcode(frame, fps):
    if frame < 0:
        return "-" + zeitcode(-frame, fps)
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
    kameraGewaehlt = Signal(int, str)        # (Frame, Kamera) → Abschnitt in die Wiedergabespur
    nachHause = Signal(int)                  # Frame → Abschnitt der Wiedergabespur leeren
    spurGewaehlt = Signal(int, bool)         # (Kamera-Index, −1 = Wiedergabespur; Klick auf den Spurkopf)
    schnittKlick = Signal()                  # Klick im Schnittmodus
    schnittmarkeBewegt = Signal(int)         # Master-Frame der Schnittmarke
    schnittGewaehlt = Signal(int)            # Index in projekt.schnitt (Anfasser angeklickt); −1 = keiner
    schnittBewegt = Signal(int)              # Schnitt wurde per Maus verschoben
    clipGewaehlt = Signal(object)            # Material ausrichten: Clip angeklickt
    clipVerschoben = Signal(object, int)     # (Teil, neuer Start in Frames)
    clipAbgelegt = Signal(object, int)       # aus dem Korb abgelegt (Teil, Start)
    clipGetrimmt = Signal(object, str, int)  # (Teil, "anfang"/"ende", neuer Rand in Frames)
    clipAktion = Signal(object, str)         # Kontextmenü: (Teil oder None = alle markierten, Aktion)
    gruppeVerschoben = Signal(object, int)   # (markierte Teile, Verschiebung in Frames)
    clipsMarkiert = Signal(int)              # Zahl der markierten Clips (Rechteck/Umschalt+Klick)
    vorschlagAktion = Signal(object, str)    # Vorschlag (Teil): "waehlen"/"zeigen"/"ok"/"weiter"/"weg"
    ansichtGeaendert = Signal()              # Zoom oder Verschiebung (für Regler/Bildlaufleiste)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.p = None
        self.env = None
        self.teil_envs = {}       # Pultton-Datei → Hüllkurve der ganzen Datei (Wellenform je Clip)
        self.env_anfordern = lambda teil: None   # vom Hauptfenster: Hüllkurve im Hintergrund berechnen
        self.achse = Achse()
        self.position = 0         # Master-Frame
        self.links = 0.0          # Achsen-Frame am linken Rand
        self.ppf = 0.05           # Pixel pro Frame
        self.auswahl = None       # (von, bis) in Master-Frames
        self.gewaehlt = 0         # gewählte Kameraspur (Monitor zeigt sie)
        self.wiedergabe_gewaehlt = True   # statt einer Kamera ist die Wiedergabespur gewählt
        self.werkzeug = "auswahl"  # auswahl | lasso | schieben | schnitt | trimmen | lupe
        self.strg = False         # Strg gehalten: Hand – Zeitleiste ziehen
        self.schnittmarke = None  # Werkzeug Schnitt: Master-Frame unter der Maus
        self.trimmen = False      # Schnitte bearbeiten: Anfasser zeigen
        self.aktiver_schnitt = None
        self.ausrichten = False   # Material ausrichten
        self.gewaehlter_clip = None
        self.auswahl_clips = []   # mehrere markierte Clips (Rechteck, Umschalt+Klick)
        self.clip_env = None      # (Teil, Hüllkurve 100 Hz) – Kameraton über dem Pultton
        self.geister = []         # Vorschläge: (spur_index oder None, von, bis, frei, text, Teil)
        self.vorschlag_lage = {}  # id(Teil) → vorgeschlagener Start (Frames) – für die orange Ton-Welle
        self.vorlaeufig = set()   # id(Teil) vorläufig abgelegter Vorschläge (liegen, noch nicht bestätigt)
        self.vorschlag_mehr = set()   # id(Teil) der Vorschläge mit weiteren Treffern (→ möglich)
        self.teil_finden = lambda _id: (None, None)   # vom Hauptfenster: id → (Teil, Spurindex/None)
        self._ablage = None       # (Teil, Spur, Start) während Ziehen aus dem Korb
        self.setAcceptDrops(True)
        self._ziehen = None
        self._maus = None         # letzte Mausposition (für den Zieh-Geist)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setFixedHeight(self._hoehe())

    # ---------- Daten ----------

    def projekt_setzen(self, projekt, huellkurve=None):
        if projekt is not self.p and (self.p is None or projekt.pfad != self.p.pfad):
            self.teil_envs = {}
        self.p = projekt
        self.env = huellkurve
        self.achse = Achse(projekt, self.achse.vorschau)
        self.gewaehlt = min(self.gewaehlt, max(0, len(projekt.kameras) - 1))
        self.aktiver_schnitt = None
        self.setFixedHeight(self._hoehe())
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
        if self.p and self.aktiver_schnitt is not None and self.aktiver_schnitt >= len(self.p.schnitt):
            self.aktiver_schnitt = None
        self._links_setzen(self.links)
        self.update()

    def _hoehe(self):
        n = len(self.p.kameras) if self.p else 2
        return SPUREN_Y + n * SPUR + MASTER + MARKER + 4

    def position_setzen(self, frame, folgen=True):
        self.position = frame
        if folgen and self.p:
            x = self._x(frame)
            if x < KOPF or x > self.width() - 20:
                self._links_setzen(self.achse.zu_achse(frame) - 0.1 * self.sichtbar)
        self.update()

    def zentrieren(self, frame, ppf=None):
        if ppf:
            self.ppf = min(PPF_MAX, max(self.ppf_min, ppf))
        self._links_setzen(self.achse.zu_achse(frame) - 0.5 * self.sichtbar)

    def zeigen(self, frame):
        """Frame in die Mitte holen, falls er nicht sichtbar ist."""
        x = self._x(frame)
        if x < KOPF + 20 or x > self.width() - 20:
            self._links_setzen(self.achse.zu_achse(frame) - 0.5 * self.sichtbar)

    def werkzeug_setzen(self, werkzeug, marke=None):
        self.werkzeug = werkzeug
        self.schnittmarke = marke if werkzeug == "schnitt" else None
        if self._ziehen and self._ziehen[0] in ("lupe", "rahmen"):
            self._ziehen = None
        self.maus_aktualisieren()
        self.update()

    def strg_setzen(self, an):
        """Strg gehalten: Hand – Ziehen verschiebt die Zeitleiste (in jedem Werkzeug)."""
        if an != self.strg:
            self.strg = an
            self.maus_aktualisieren()

    def maus_aktualisieren(self):
        """Mauszeiger neu bestimmen (z. B. nach Strg/Umschalt/Alt ohne Mausbewegung)."""
        pos = self.mapFromGlobal(QCursor.pos())
        self._cursor(QPointF(pos) if self.rect().contains(pos) else None)

    # ---------- Koordinaten ----------

    @property
    def sichtbar(self):
        """Wie viele Achsen-Frames in die Breite passen."""
        return max(1.0, (self.width() - KOPF) / self.ppf)

    @property
    def ppf_min(self):
        return max(1e-5, (self.width() - KOPF - LUFT_PX) / max(1, self.achse.laenge))

    def _x(self, master):
        return KOPF + (self.achse.zu_achse(master) - self.links) * self.ppf

    def _xa(self, achse):
        return KOPF + (achse - self.links) * self.ppf

    def _frame(self, x):
        """Pixel → Master-Frame (auf ganze Bilder gerastet)."""
        return int(self.achse.zu_master(int(round(self.links + (x - KOPF) / self.ppf))))

    def _spur_gewaehlt(self, i):
        return not self.wiedergabe_gewaehlt and i == self.gewaehlt

    def _zeile(self, y):
        """('lineal'|'griff'|'wiedergabe'|'luft'|'kamera'|'master'|'marker', index)"""
        if y < LINEAL:
            return "lineal", None
        if y < WIEDER_Y:
            return "griff", None
        if y < WIEDER_Y + WIEDER:
            return "wiedergabe", None
        if y < SPUREN_Y:
            return "luft", None
        y -= SPUREN_Y
        n = len(self.p.kameras)
        if y < n * SPUR:
            return "kamera", int(y // SPUR)
        y -= n * SPUR
        if y < MASTER:
            return "master", None
        return "marker", None

    def _unten(self):
        return SPUREN_Y + len(self.p.kameras) * SPUR + MASTER + MARKER

    @property
    def links_max(self):
        """Weiter nach rechts geht es nicht: das Ende plus LUFT_PX ist am rechten Rand."""
        return max(0.0, self.achse.laenge + LUFT_PX / self.ppf - self.sichtbar)

    def _links_setzen(self, links):
        maximal = self.links_max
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
        if not KOPF <= x <= self.width():
            x = (KOPF + self.width()) / 2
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

    def _sichtbare_abschnitte(self):
        """(index, von, bis, kamera) aller Abschnitte im sichtbaren Bereich."""
        p = self.p
        m0 = self.achse.zu_master(int(self.links))
        m1 = self.achse.zu_master(int(self.links + self.sichtbar) + 1) + 1
        i = p.abschnitt_index(m0)
        while i < len(p.schnitt) and p.schnitt[i].ab < m1:
            yield i, p.schnitt[i].ab, p.abschnitt_ende(i), p.schnitt[i].kamera
            i += 1

    def _schnitt_sichtbar(self, i):
        return not (self.achse.vorschau and self.p.ausgelassen(self.p.schnitt[i].ab))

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
        namen = [k.name for k in p.kameras]
        unten = self._unten()
        kam_unten = SPUREN_Y + n * SPUR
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
                    g.drawLine(QPointF(x, LINEAL - (6 if t % round(fps) == 0 else 3)), QPointF(x, LINEAL))
                t += 1
        g.fillRect(KOPF, LINEAL, b - KOPF, GRIFF, QColor("#232323"))

        # Kamerazeilen: vorhandenes Material als Clip; liegt der Abschnitt
        # gerade in der Wiedergabespur, bleibt zu Hause nur ein Umriss.
        abschnitte = list(self._sichtbare_abschnitte())
        for i, k in enumerate(p.kameras):
            y = SPUREN_Y + i * SPUR
            g.fillRect(KOPF, y, b - KOPF, SPUR - 1, QColor("#2c2f36" if self._spur_gewaehlt(i) else "#262626"))
            c = farbe(i)
            if not k.sichtbar:
                c = c.darker(250)
            c.setAlpha(150)
            for tl in k.teile:
                mb = self._clip_bereich(tl)
                if mb:
                    self._balken(g, mb[0], mb[1], y + 4, SPUR - 9, c)
                    if id(tl) in self.vorlaeufig:
                        self._vorschlag_rahmen(g, mb, y + 4, SPUR - 9)
            if not self.ausrichten:
                for _, von, bis, kam in abschnitte:
                    if kam == k.name:
                        for a0, a1 in self._belegt(k, von, bis):
                            self._balken(g, a0, a1, y + 4, SPUR - 9, QColor("#262626"))
                            self._umriss(g, a0, a1, y + 4, SPUR - 9, farbe(i))
            else:
                self._clips_zeichnen(g, k.teile, y + 4, SPUR - 9, k.name in self.entsperrt)

        # Wiedergabespur: nur dieses Material kommt ins Video. Wo die gewählte
        # Kamera (nicht mehr) Material hat – z. B. Clip entfernt –, ist einfach
        # eine Lücke: schwarz, wie eine leere Wiedergabespur.
        g.fillRect(KOPF, WIEDER_Y, b - KOPF, WIEDER - 1, QColor("#10141c" if self.wiedergabe_gewaehlt else "#050505"))
        for _, von, bis, kam in abschnitte:
            if kam not in namen:
                continue
            i = namen.index(kam)
            c = farbe(i)
            if not p.kameras[i].sichtbar:
                c = c.darker(250)
            for s0, s1 in self._belegt(p.kameras[i], von, bis):
                self._balken(g, s0, s1, WIEDER_Y + 3, WIEDER - 7, c)
                for a0, a1 in self.achse.stuecke(s0, s1):
                    x0, x1 = max(KOPF, self._xa(a0)), min(b, self._xa(a1))
                    if x1 - x0 > 30:
                        g.setPen(QColor("#111"))
                        g.drawText(QRectF(x0 + 5, WIEDER_Y + 3, x1 - x0 - 8, WIEDER - 7), Qt.AlignVCenter, kam)

        # Master-Wellenform
        ym = kam_unten
        g.fillRect(KOPF, ym, b - KOPF, MASTER - 1, QColor("#222a2a"))
        if self.ausrichten or p.master_veraltet:
            # Clips werden gerade bewegt/gekürzt bzw. die verschmolzene Datei ist
            # noch alt → Wellenform je Clip an seiner (Zieh-)Lage
            self._welle_teile(g, ym, MASTER - 2)
        elif self.env is not None and len(self.env):
            self._welle(g, ym, MASTER - 2)
        # Pultton-Übergänge: Lücken (still) schraffiert, lückenlose Stellen gepunktet
        for von, bis, methode, luecke in self._pultton_uebergaenge():
            if luecke:
                self._balken(g, von, bis, ym, MASTER - 1, QBrush(QColor("#d08a20"), Qt.BDiagPattern))
                x0, x1 = max(KOPF, self._x(von)), min(b, self._x(bis))
                if x1 - x0 > 50:
                    g.setPen(QColor("#f0b050"))
                    g.drawText(QRectF(x0 + 3, ym, x1 - x0 - 4, 14), Qt.AlignLeft,
                               f"Lücke {(bis - von) / fps:.1f} s" + (" (geschätzt)" if methode == "geschätzt" else ""))
            else:
                x = self._x(von)
                if KOPF <= x <= b:
                    g.setPen(QPen(QColor("#f0b050"), 1, Qt.DotLine))
                    g.drawLine(QPointF(x, ym), QPointF(x, ym + MASTER - 2))
        if self.ausrichten:
            self._clips_zeichnen(g, p.master.teile, ym + 1, MASTER - 3, "Master" in self.entsperrt, fuellen=False)
        for tl in p.master.teile:
            mb = self._clip_bereich(tl)
            if mb and id(tl) in self.vorlaeufig:
                self._vorschlag_rahmen(g, mb, ym + 1, MASTER - 3)
        if self.clip_env and hasattr(self.clip_env[0], "frames") and \
                (self.ausrichten or id(self.clip_env[0]) in self.vorschlag_lage):
            # Kameraton (orange) über dem Pultton: beim Ausrichten bzw. für einen gewählten Vorschlag
            # – ein Pultton-Clip zeigt seine Welle ja schon selbst
            self._clip_welle(g, ym, MASTER - 2)
        for spur, von, bis, frei, text, _ in self.geister + ([self._ablage_geist()] if self._ablage else []):
            y0, h0 = (ym + 1, MASTER - 3) if spur is None else (SPUREN_Y + spur * SPUR + 2, SPUR - 5)
            farbe_g = QColor("#40d080" if frei else "#ff4040")
            fuellung = QColor(farbe_g)
            fuellung.setAlpha(60)
            self._balken(g, von, bis, y0, h0, QBrush(fuellung))
            g.setPen(QPen(farbe_g, 2, Qt.DashLine))
            for a0, a1 in self.achse.stuecke(von, bis):
                x0, x1 = self._xa(a0), self._xa(a1)
                if x1 >= KOPF and x0 <= b:
                    g.drawRect(QRectF(max(KOPF, x0), y0, min(b, x1) - max(KOPF, x0), h0))
                    g.drawText(QRectF(max(KOPF, x0) + 4, y0, 400, h0), Qt.AlignVCenter, text)
        self._knoepfe_zeichnen(g)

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

        # Schnitte: Linie durch alle Spuren; beim Bearbeiten mit Dreiecks-Anfasser,
        # der unter der Maus hell, der gewählte gelb und kräftig
        ueber = self._schnitt_bei(self._maus.x()) if self.trimmen and self._maus is not None \
            and self._maus.x() >= KOPF and not self._ziehen else None
        for idx, von, _, _ in abschnitte:
            if idx == 0 or not self._schnitt_sichtbar(idx):
                continue
            x = self._x(von)
            if not KOPF <= x <= b:
                continue
            aktiv = self.trimmen and idx == self.aktiver_schnitt
            hell = idx == ueber and not aktiv
            g.setPen(QPen(QColor("#ffd200" if aktiv else "#ffffff" if hell else "#e8e8e8"), 3 if aktiv else 2 if hell else 1))
            g.drawLine(QPointF(x, WIEDER_Y), QPointF(x, unten - MARKER if aktiv else kam_unten))
            if self.trimmen:
                breit = GRIFF_B * (1.3 if aktiv or hell else 1.0) / 2
                g.setPen(QPen(QColor("#000"), 1))
                g.setBrush(QColor("#ffd200" if aktiv else "#ffffff" if hell else "#9a9a9a"))
                g.drawPolygon(QPolygonF([QPointF(x - breit, LINEAL + 1), QPointF(x + breit, LINEAL + 1),
                                         QPointF(x, WIEDER_Y - 1)]))
                g.setBrush(Qt.NoBrush)

        # Auswahl
        if self.auswahl:
            von, bis = sorted(self.auswahl)
            for a0, a1 in self.achse.stuecke(von, bis):
                g.fillRect(QRectF(self._xa(a0), 0, (a1 - a0) * self.ppf, unten), QColor(80, 140, 255, 60))

        # Spurköpfe
        g.fillRect(0, 0, KOPF, unten, QColor("#303030"))
        schneiden = self.werkzeug == "schnitt"
        g.setPen(QColor("#ff8080" if schneiden else "#9fd09f" if vorschau else "#ccc"))
        g.drawText(QRectF(6, 0, KOPF - 8, LINEAL), Qt.AlignVCenter,
                   "✂ Schneiden" if schneiden else "Videozeit" if vorschau else "Konzertzeit")
        if self.trimmen:
            g.setPen(QColor("#ffd200"))
            g.drawText(QRectF(12, LINEAL, KOPF - 14, GRIFF), Qt.AlignVCenter, "Schnitte bearbeiten")
        g.fillRect(0, WIEDER_Y, KOPF, WIEDER - 1, QColor("#3d4f6a" if self.wiedergabe_gewaehlt else "#3a3a3a"))
        g.setPen(QColor("#fff"))
        g.drawText(QRectF(12, WIEDER_Y, KOPF - 14, WIEDER), Qt.AlignVCenter, "▶  Wiedergabe")
        for i, k in enumerate(p.kameras):
            y = SPUREN_Y + i * SPUR
            if self._spur_gewaehlt(i):
                g.fillRect(0, y, KOPF, SPUR - 1, QColor("#3d4f6a"))
            g.fillRect(0, y + 4, 6, SPUR - 9, farbe(i))
            g.setPen(QColor("#eee"))
            g.drawText(QRectF(12, y, KOPF - 60, SPUR), Qt.AlignVCenter, f"{i + 1}  {k.name}")
            self._knopf(g, KOPF - 46, y + 8, "👁" if k.sichtbar else "–", k.sichtbar)
            self._knopf(g, KOPF - 24, y + 8, "🔊" if k.ton else "🔇", k.ton)
        g.setPen(QColor("#eee"))
        g.drawText(QRectF(12, ym, KOPF - 40, MASTER), Qt.AlignVCenter, "Pultton")
        self._knopf(g, KOPF - 24, ym + MASTER / 2 - 10, "🔇" if p.master.stumm else "🔊", not p.master.stumm)
        if self.ausrichten:
            g.setPen(QColor("#ffd200"))
            g.drawText(QRectF(12, LINEAL, KOPF - 14, GRIFF), Qt.AlignVCenter, "Material ausrichten")
        g.setPen(QColor("#eee"))
        g.drawText(QRectF(12, yk, KOPF - 20, MARKER), Qt.AlignVCenter, "Lieder")

        # Geist beim Ziehen eines Clips
        if self._ziehen and self._ziehen[0] == "clip" and self._maus:
            _, quelle, ki, von, bis = self._ziehen
            ziel = self._zeile(self._maus.y())[0]
            if quelle == "kamera":
                passt = ziel == "wiedergabe"
                c = QColor(farbe(ki))
            else:
                passt = ziel != "wiedergabe"
                c = QColor(farbe(ki)) if ki is not None else QColor("#666")
            if passt:
                rahmen_y = WIEDER_Y if quelle == "kamera" else SPUREN_Y + (ki or 0) * SPUR
                rahmen_h = WIEDER if quelle == "kamera" else SPUR
                g.setPen(QPen(QColor("#40ff80"), 2))
                for a0, a1 in self.achse.stuecke(von, bis):
                    g.drawRect(QRectF(self._xa(a0), rahmen_y + 1, (a1 - a0) * self.ppf, rahmen_h - 3))
            c.setAlpha(140)
            for a0, a1 in self.achse.stuecke(von, bis):
                g.fillRect(QRectF(self._xa(a0), self._maus.y() - 12, (a1 - a0) * self.ppf, 24), c)

        # Mauslinie: zeigt bildgenau, wo die Maus steht (Zeit oben im Lineal)
        if self._maus is not None and self._maus.x() >= KOPF and self.schnittmarke is None:
            mf = self._frame(self._maus.x())
            x = self._x(mf)
            g.setPen(QPen(QColor(220, 220, 220, 140), 1, Qt.DashLine))
            g.drawLine(QPointF(x, LINEAL), QPointF(x, unten))
            text = zeitcode(mf, fps)
            g.fillRect(QRectF(x + 2, LINEAL - 13, 74, 12), QColor(40, 40, 40, 220))
            g.setPen(QColor("#ddd"))
            g.setFont(QFont("DejaVu Sans Mono", 8))
            g.drawText(QRectF(x + 4, LINEAL - 13, 72, 12), Qt.AlignVCenter, text)
            g.setFont(QFont("DejaVu Sans", 9))

        if self._ziehen and self._ziehen[0] == "lupe" and abs(self._ziehen[2] - self._ziehen[1]) > 6:
            _, x0, x1, _ = self._ziehen
            g.fillRect(QRectF(min(x0, x1), LINEAL, abs(x1 - x0), unten - LINEAL), QColor(90, 150, 255, 50))
            g.setPen(QPen(QColor("#9fc8ff"), 1, Qt.DashLine))
            g.drawLine(QPointF(x0, LINEAL), QPointF(x0, unten))
            g.drawLine(QPointF(x1, LINEAL), QPointF(x1, unten))
        if self._ziehen and self._ziehen[0] == "rahmen":
            _, x0, y0, x1, y1 = self._ziehen[:5]
            g.setPen(QPen(QColor("#9fc8ff"), 1, Qt.DashLine))
            g.setBrush(QColor(90, 150, 255, 40))
            g.drawRect(QRectF(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0)))
            g.setBrush(Qt.NoBrush)
        # Abspielkopf und Schnittmarke
        x = self._x(self.position)
        if x >= KOPF:
            g.setPen(QPen(QColor("#ff4040"), 2))
            g.drawLine(QPointF(x, 0), QPointF(x, unten))
        if self.schnittmarke is not None:
            x = self._x(self.schnittmarke)
            if x >= KOPF:
                g.setPen(QPen(QColor("#ffa000"), 2, Qt.DashLine))
                g.drawLine(QPointF(x, 0), QPointF(x, unten))
                text = "✂ " + zeitcode(self.schnittmarke, fps)
                g.fillRect(QRectF(x + 2, 1, 92, LINEAL - 4), QColor("#ffa000"))
                g.setPen(QColor("#000"))
                g.drawText(QRectF(x + 5, 1, 90, LINEAL - 4), Qt.AlignVCenter, text)

    def _clip_bereich(self, teil):
        """(von, bis) eines platzierten Clips in Frames – beim Ziehen die Vorschau-Lage."""
        if self._ziehen and self._ziehen[0] == "trimzug" and self._ziehen[1] is teil:
            _, _, seite, _, _, rand, _, (v, n) = self._ziehen
            return (rand, v + n) if seite == "anfang" else (v, rand)
        if self._ziehen and self._ziehen[0] == "clipzug" and self._ziehen[1] is teil:
            v = self._ziehen[4]
        elif teil.versatz is None:
            return None
        elif self._ziehen and self._ziehen[0] == "gruppenzug" and any(teil is x for x in self._ziehen[1]):
            v = round(teil.versatz * self.p.fps) + self._ziehen[4]
        else:
            v = round(teil.versatz * self.p.fps)
        n = teil.frames if hasattr(teil, "frames") else int(round(teil.dauer * float(self.p.fps)))
        return v, v + n

    def _clips_zeichnen(self, g, teile, y, h, offen, fuellen=True):
        """Ausrichten: jeder Clip einzeln mit Rahmen und Namen (gelb = verschiebbar)."""
        b = self.width()
        for t in teile:
            mb = self._clip_bereich(t)
            if not mb:
                continue
            gewaehlt = self._markiert(t)
            g.setPen(QPen(QColor("#ffffff" if gewaehlt else "#ffd200" if offen else "#000"), 2 if gewaehlt else 1))
            g.setBrush(Qt.NoBrush)
            for a0, a1 in self.achse.stuecke(*mb):
                x0, x1 = self._xa(a0), self._xa(a1)
                if x1 < KOPF or x0 > b:
                    continue
                r = QRectF(max(KOPF, x0), y, min(b, x1) - max(KOPF, x0), h)
                g.drawRect(r)
                if r.width() > 40:
                    g.setPen(QColor("#fff" if fuellen else "#cfe"))
                    name = t.name if hasattr(t, "name") else (t.titel or Path(t.datei).name)
                    g.drawText(r.adjusted(4, 0, -2, 0), Qt.AlignVCenter, name)
                    g.setPen(QPen(QColor("#ffffff" if gewaehlt else "#ffd200" if offen else "#000"), 2 if gewaehlt else 1))

    def _clip_welle(self, g, y, h):
        """Hüllkurve des gewählten Clips (orange) über dem Pultton – zum Anlegen von Hand."""
        teil, env = self.clip_env
        mb = self._clip_bereich(teil)
        if mb is None and id(teil) in self.vorschlag_lage:      # Vorschlag: an seiner vorgeschlagenen Lage
            v = self.vorschlag_lage[id(teil)]
            mb = (v, v + teil.frames)
        if not mb or env is None or not len(env):
            return
        fps = float(self.p.fps)
        spalten = np.arange(KOPF, self.width())
        frames = self.achse.zu_master_feld(self.links + (spalten - KOPF) / self.ppf)
        if hasattr(teil, "frames"):
            idx = ((frames - mb[0]) / fps * 100).astype(np.int64)
        else:                                  # Pultton: Hüllkurve der ganzen Datei
            sek = teil.beginn + (frames - self._zieh_start(teil)) / fps * self.p.master.tempo
            idx = (sek * 100).astype(np.int64)
        breite = max(1, int(np.ceil(100 / fps / self.ppf)))
        gueltig = (idx >= 0) & (idx < len(env)) & (frames >= mb[0]) & (frames < mb[1])
        if not gueltig.any():
            return
        norm = env.max() + 1e-9
        c = QColor("#ff9a30")
        c.setAlpha(170)
        g.setPen(c)
        mitte = y + h / 2
        for j in np.nonzero(gueltig)[0]:
            a = np.sqrt(env[idx[j]: idx[j] + breite].max() / norm) * h / 2
            g.drawLine(QPointF(spalten[j], mitte - a), QPointF(spalten[j], mitte + a))

    def _ablage_geist(self):
        teil, spur, start = self._ablage
        n = teil.frames if hasattr(teil, "frames") else int(round(teil.dauer * float(self.p.fps)))
        frei = spur is not False and self.p.platz_frei(teil, start)
        return (spur if spur is not False else 0), start, start + n, frei, \
            "hier ablegen" if frei else "belegt – hier nicht", None

    def _vorschlag_rahmen(self, g, mb, y, h):
        """Vorläufig abgelegter Vorschlag: gestrichelter heller Rahmen und Hinweis."""
        g.setPen(QPen(QColor("#40d080"), 2, Qt.DashLine))
        g.setBrush(Qt.NoBrush)
        for a0, a1 in self.achse.stuecke(*mb):
            x0, x1 = max(KOPF, self._xa(a0)), min(self.width(), self._xa(a1))
            if x1 - x0 > 2:
                g.drawRect(QRectF(x0 + 1, y, x1 - x0 - 2, h))
                if x1 - x0 > 3 * KNOPF_B + 90:
                    g.setPen(QColor("#d8ffe8"))
                    g.drawText(QRectF(x1 - 3 * KNOPF_B - 90, y, 78, h), Qt.AlignVCenter | Qt.AlignRight, "Vorschlag")
                    g.setPen(QPen(QColor("#40d080"), 2, Qt.DashLine))

    def vorschlag_knoepfe(self):
        """Knöpfe ✓ → ✗ am rechten Ende jedes Vorschlags – reicht er über den
        Rand hinaus, am rechten Rand: [(Rechteck, Teil, Aktion, möglich, Tipp)]."""
        if not self.p:
            return []
        b = self.width()
        ym = SPUREN_Y + len(self.p.kameras) * SPUR
        ziele = []
        for i, k in enumerate(self.p.kameras):
            ziele += [(t, SPUREN_Y + i * SPUR + 4, SPUR - 9, True) for t in k.teile if id(t) in self.vorlaeufig]
        ziele += [(t, ym + 1, MASTER - 3, True) for t in self.p.master.teile if id(t) in self.vorlaeufig]
        ziele += [(t, ym + 1 if spur is None else SPUREN_Y + spur * SPUR + 2, MASTER - 3 if spur is None else SPUR - 5,
                   frei) for spur, _, _, frei, _, t in self.geister if t is not None]
        aus = []
        for t, y, h, frei in ziele:
            mb = self._clip_bereich(t) if id(t) in self.vorlaeufig else \
                next((von, bis) for _, von, bis, _, _, x in self.geister if x is t)
            if not mb:
                continue
            sicht = [(max(KOPF, self._xa(a0)), min(b, self._xa(a1))) for a0, a1 in self.achse.stuecke(*mb)]
            sicht = [(x0, x1) for x0, x1 in sicht if x1 > x0]
            if not sicht:
                continue
            x0, x1 = sicht[-1]
            breit = 3 * KNOPF_B + 4
            links = max(min(x1, b - 4) - 3 - breit, x0 + 3)
            kh = min(h - 6, 22)
            ky = y + (h - kh) / 2
            mehr = id(t) in self.vorschlag_mehr
            for j, (akt, moeglich, tipp) in enumerate((
                    ("ok", frei, "Vorschlag bestätigen – der Clip bleibt hier liegen" if frei else
                     "Belegt: überlappt einen Clip – Rechtsklick: Platz schaffen, oder → nächster Treffer"),
                    ("weiter", mehr, "Nächster Treffer (N)" if mehr else "Kein weiterer Treffer"),
                    ("weg", True, "Verwerfen – zurück in den Korb"))):
                aus.append((QRectF(links + j * (KNOPF_B + 2), ky, KNOPF_B, kh), t, akt, moeglich, tipp))
        return aus

    def _knopf_bei(self, pos):
        return next((k for k in self.vorschlag_knoepfe() if k[0].contains(pos)), None)

    def _knoepfe_zeichnen(self, g):
        zeichen = {"ok": ("✓", "#2f8f55"), "weiter": ("→", "#3d6fb0"), "weg": ("✗", "#a84040")}
        maus = self._maus
        g.setFont(QFont("DejaVu Sans", 10, QFont.Bold))
        for r, _, akt, moeglich, _ in self.vorschlag_knoepfe():
            text, grund = zeichen[akt]
            c = QColor(grund if moeglich else "#3a3a3a")
            if moeglich and maus is not None and r.contains(maus):
                c = c.lighter(140)
            g.setPen(QPen(QColor("#111"), 1))
            g.setBrush(c)
            g.drawRoundedRect(r, 3, 3)
            g.setPen(QColor("#fff" if moeglich else "#777"))
            g.drawText(r, Qt.AlignCenter, text)
        g.setBrush(Qt.NoBrush)
        g.setFont(QFont("DejaVu Sans", 9))

    def _balken(self, g, von, bis, y, h, pinsel):
        """Master-Intervall als Balken (in der Vorschau ggf. mehrere Stücke)."""
        for a0, a1 in self.achse.stuecke(von, bis):
            x0 = max(KOPF, self._xa(a0))
            x1 = min(self.width(), self._xa(a1))
            if x1 > x0:
                g.fillRect(QRectF(x0, y, max(1.0, x1 - x0), h), pinsel)

    def _umriss(self, g, von, bis, y, h, c):
        g.setPen(QPen(c, 1, Qt.DashLine))
        g.setBrush(Qt.NoBrush)
        for a0, a1 in self.achse.stuecke(von, bis):
            x0 = max(KOPF, self._xa(a0))
            x1 = min(self.width(), self._xa(a1))
            if x1 - x0 > 2:
                g.drawRect(QRectF(x0 + 1, y, x1 - x0 - 2, h))

    def _knopf(self, g, x, y, text, an, warn=False):
        g.fillRect(QRectF(x, y, 20, 20), QColor("#8a6a10" if warn else "#4a4a4a" if an else "#2a2a2a"))
        g.setPen(QColor("#fff" if an else "#777"))
        g.drawText(QRectF(x, y, 20, 20), Qt.AlignCenter, text)

    def _pultton_uebergaenge(self):
        """Lücken und Stöße zwischen den Pultton-Clips an ihrer aktuellen (auch
        Zieh-)Lage, ab 0: [(von, bis, methode, lücke?)] in Frames."""
        bereiche = sorted((mb, t) for t in self.p.master.teile if (mb := self._clip_bereich(t)))
        aus, vorher = [], 0
        for (von, bis), t in bereiche:
            if von > vorher:
                aus.append((vorher, von, t.messung.get("methode", ""), True))
            elif von == vorher and vorher > 0:
                aus.append((von, von, "", False))
            vorher = max(vorher, bis)
        return aus

    def _zieh_start(self, teil):
        """Start (Frames) eines Clips, an dem sein Inhalt gerade liegt – beim
        Verschieben die Zieh-Lage, beim Kürzen bleibt der Inhalt, wo er ist."""
        if self._ziehen and self._ziehen[0] == "clipzug" and self._ziehen[1] is teil:
            return self._ziehen[4]
        if self._ziehen and self._ziehen[0] == "gruppenzug" and any(teil is x for x in self._ziehen[1]):
            return teil.versatz * float(self.p.fps) + self._ziehen[4]
        return teil.versatz * float(self.p.fps)

    def _welle_teile(self, g, y, h):
        """Pultton-Wellenform je Clip aus der Hüllkurve seiner Datei."""
        fps = float(self.p.fps)
        tempo = self.p.master.tempo
        teile = [t for t in self.p.master.teile if t.versatz is not None]
        envs = {t.datei: self.teil_envs.get(t.datei) for t in teile}
        norm = max([e.max() for e in envs.values() if e is not None and len(e)] + [1e-9])
        spalten = np.arange(KOPF, self.width())
        achse = self.links + (spalten - KOPF) / self.ppf
        frames = self.achse.zu_master_feld(achse)
        breite = max(1, int(np.ceil(100 / fps / self.ppf * tempo)))
        mitte = y + h / 2
        for t in teile:
            mb = self._clip_bereich(t)
            env = envs[t.datei]
            if not mb:
                continue
            if env is None:
                self.env_anfordern(t)
                x0, x1 = max(KOPF, self._x(mb[0])), min(self.width(), self._x(mb[1]))
                if x1 - x0 > 120:
                    g.setPen(QColor("#7aa"))
                    g.drawText(QRectF(x0 + 4, y, x1 - x0 - 8, h), Qt.AlignCenter, "Wellenform wird berechnet …")
                continue
            sek = t.beginn + (frames - self._zieh_start(t)) / fps * tempo
            idx = (sek * 100).astype(np.int64)
            gueltig = (frames >= mb[0]) & (frames < mb[1]) & (idx >= 0) & (idx < len(env)) & \
                (achse < self.achse.laenge)
            g.setPen(QColor("#5fb0b0"))
            for j in np.nonzero(gueltig)[0]:
                a = np.sqrt(env[idx[j]: idx[j] + breite].max() / norm) * h / 2
                g.drawLine(QPointF(spalten[j], mitte - a), QPointF(spalten[j], mitte + a))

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

    def _schnitt_bei(self, x, fang=GRIFF_B / 2):
        """Index des Schnitts nahe der Pixelspalte x (nur sichtbare). Der nächste
        gewinnt; bei eng liegenden Schnitten greift jeder nur bis zur Mitte
        zum Nachbarn, damit ein Klick nie den falschen erwischt."""
        lagen = [(self._x(von), idx) for idx, von, _, _ in self._sichtbare_abschnitte()
                 if idx and self._schnitt_sichtbar(idx)]
        beste = None
        for j, (xs, idx) in enumerate(lagen):
            grenze = fang
            for k in (j - 1, j + 1):
                if 0 <= k < len(lagen):
                    grenze = min(grenze, abs(lagen[k][0] - xs) / 2)
            d = abs(xs - x)
            if d <= grenze and (beste is None or d < beste[0]):
                beste = (d, idx)
        return beste[1] if beste else None

    def _cursor(self, pos):
        if self._ziehen and self._ziehen[0] == "schieben":
            self.setCursor(Qt.ClosedHandCursor)
            return
        if self.strg and not self._ziehen:
            self.setCursor(Qt.OpenHandCursor)              # Strg: Zeitleiste greifen
            return
        knopf = self._knopf_bei(pos) if pos is not None and not self._ziehen else None
        self.setToolTip(knopf[4] if knopf else "")
        if knopf:
            self.setCursor(Qt.PointingHandCursor)
            return
        inhalt = pos is not None and pos.x() >= KOPF and self._zeile(pos.y())[0] not in ("lineal", "griff")
        if self.werkzeug == "schnitt" and (inhalt or pos is None):
            self.setCursor(schneide_cursor())
            return
        if self.werkzeug == "lupe" and (inhalt or pos is None):
            m = QApplication.keyboardModifiers()
            self.setCursor(lupen_cursor(bool(m & (Qt.ShiftModifier | Qt.AltModifier))))
            return
        if self._ziehen and self._ziehen[0] == "clip":
            self.setCursor(Qt.ClosedHandCursor)
            return
        if self._ziehen and self._ziehen[0] == "trimzug":
            self.setCursor(Qt.SizeHorCursor)
            return
        if pos is not None and self.ausrichten and pos.x() >= KOPF:
            art, i = self._zeile(pos.y())
            if art in ("kamera", "master"):
                schluessel = "Master" if art == "master" else self.p.kameras[i].name
                if schluessel in self.entsperrt and self._rand_bei(art, i, pos.x()) is not None:
                    self.setCursor(Qt.SizeHorCursor)
                    return
                if schluessel in self.entsperrt and self._clip_bei(art, i, self._frame(pos.x())) is not None:
                    self.setCursor(Qt.OpenHandCursor)
                    return
        if self._ziehen and self._ziehen[0] == "schnitt":
            self.setCursor(Qt.SizeHorCursor)
            return
        if pos is not None and self.trimmen and pos.x() >= KOPF and self._zeile(pos.y())[0] != "lineal" \
                and (s := self._schnitt_bei(pos.x())) is not None:
            # gewählter Schnitt: ziehen; anderer: erst anklicken (wählen)
            self.setCursor(Qt.SizeHorCursor if s == self.aktiver_schnitt else Qt.PointingHandCursor)
            return
        self.setCursor(Qt.ArrowCursor)

    def abbrechen(self):
        """Esc: laufendes Ziehen abbrechen. True, wenn es etwas abzubrechen gab."""
        if self._ziehen and self._ziehen[0] in ("clipzug", "clip", "auswahl", "trimzug", "gruppenzug", "rahmen",
                                                "lupe", "schieben"):
            if self._ziehen[0] == "auswahl":
                self.auswahl = None
            self._ziehen = None
            self._ablage = None
            self._cursor(None)
            self.update()
            return True
        return False

    def _clip_bei(self, art, i, frame):
        teile = self.p.master.teile if art == "master" else self.p.kameras[i].teile
        for t in teile:
            mb = self._clip_bereich(t)
            if mb and mb[0] <= frame < mb[1]:
                return t
        return None

    def _belegt(self, kamera, von, bis):
        """Teile von [von, bis), in denen die Kamera Material hat (auch während des Ziehens)."""
        aus = []
        for t in kamera.teile:
            mb = self._clip_bereich(t)
            if mb and mb[0] < bis and mb[1] > von:
                aus.append((max(von, mb[0]), min(bis, mb[1])))
        return sorted(aus)

    @property
    def entsperrt(self):
        """Spuren, in denen Clips bewegt werden dürfen: beim Ausrichten alle, sonst keine.
        (Früher gab es Schlösser je Spur – der Modus selbst ist jetzt die Erlaubnis.)"""
        if not (self.ausrichten and self.p):
            return set()
        return {"Master"} | {k.name for k in self.p.kameras}

    def markierte(self):
        """Markierte Clips: die Mehrfachauswahl, sonst der eine gewählte."""
        if self.auswahl_clips:
            return list(self.auswahl_clips)
        return [self.gewaehlter_clip] if self.gewaehlter_clip is not None else []

    def _markiert(self, t):
        return t is self.gewaehlter_clip or any(t is x for x in self.auswahl_clips)

    def clips_abwaehlen(self):
        self.gewaehlter_clip = None
        self.auswahl_clips = []
        self.clip_env = None
        self.update()

    def _spur_schluessel(self, t):
        k = self.p.spur_von(t)
        return "Master" if k is None else k.name

    def _rahmen_clips(self, x0, y0, x1, y1):
        """Platzierte Clips, die das Rechteck (Pixel) berühren."""
        xa, xb = sorted((x0, x1))
        ya, yb = sorted((y0, y1))
        fa, fb = self._frame(max(KOPF, xa)), self._frame(max(KOPF, xb)) + 1
        zeilen = [(SPUREN_Y + i * SPUR, SPUREN_Y + (i + 1) * SPUR, k.teile) for i, k in enumerate(self.p.kameras)]
        ym = SPUREN_Y + len(self.p.kameras) * SPUR
        zeilen.append((ym, ym + MASTER, self.p.master.teile))
        aus = []
        for z0, z1, teile in zeilen:
            if z1 <= ya or z0 >= yb:
                continue
            for t in teile:
                mb = self._clip_bereich(t)
                if mb and mb[0] < fb and mb[1] > fa:
                    aus.append(t)
        return aus

    def _geist_bei(self, art, i, frame):
        """Vorschlag (Teil) unter der Maus – gestrichelt in der Spur."""
        spur = None if art == "master" else i
        for g_spur, von, bis, _, _, teil in self.geister:
            if teil is not None and g_spur == spur and von <= frame < bis:
                return teil
        return None

    def _spur_teile(self, art, i):
        return self.p.master.teile if art == "master" else self.p.kameras[i].teile

    def _rand_bei(self, art, i, x):
        """(Teil, "anfang"/"ende") für einen Clip-Rand unter der Maus – der nähere gewinnt."""
        beste = None
        for t in self._spur_teile(art, i):
            mb = self._clip_bereich(t)
            if not mb:
                continue
            for seite, f in (("anfang", mb[0]), ("ende", mb[1])):
                d = abs(self._x(f) - x)
                # bei sehr kurzen Clips nicht beide Ränder gleichzeitig greifbar machen
                if d <= min(RAND, max(2.0, (self._x(mb[1]) - self._x(mb[0])) / 3)) and (beste is None or d < beste[0]):
                    beste = (d, t, seite)
        return beste[1:] if beste else None

    def _rastpunkte(self, teil):
        """0, Abspielkopf und die Ränder der anderen Clips derselben Spur."""
        punkte = [0, self.position]
        try:
            for von, bis in self.p._nachbarn(teil):
                punkte += [von, bis]
        except KeyError:
            pass
        return punkte

    def _einrasten(self, frame, teil, laenge=None):
        """Frame (Clip-Anfang; mit ``laenge`` auch das Ende) an nahe Rastpunkte ziehen."""
        beste = None
        for p in self._rastpunkte(teil):
            for kante, ziel in ((frame, p),) + (((frame + laenge, p),) if laenge else ()):
                d = abs(self._x(kante) - self._x(ziel))
                if d <= RAST and (beste is None or d < beste[0]):
                    beste = (d, frame + ziel - kante)
        return beste[1] if beste else frame

    def _ablage_ziel(self, e):
        """(Teil, Spur, Start) für ein Ziehen aus dem Korb; Spur False = falsche Spur."""
        teil, spur = self.teil_finden(int(bytes(e.mimeData().data(MIME)).decode()))
        if teil is None:
            return None
        pos = e.position()
        art, i = self._zeile(pos.y())
        passt = (art == "master" and spur is None) or (art == "kamera" and i == spur)
        n = teil.frames if hasattr(teil, "frames") else int(round(teil.dauer * float(self.p.fps)))
        return teil, (spur if passt else False), self._einrasten(self._frame(pos.x()), teil, n)

    def dragEnterEvent(self, e):
        if self.p and self.ausrichten and e.mimeData().hasFormat(MIME):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        self._ablage = self._ablage_ziel(e)
        e.acceptProposedAction()
        self.update()

    def dragLeaveEvent(self, e):
        self._ablage = None
        self.update()

    def dropEvent(self, e):
        ziel = self._ablage_ziel(e)
        self._ablage = None
        self.update()
        if ziel and ziel[1] is not False:
            self.clipAbgelegt.emit(ziel[0], ziel[2])
            e.acceptProposedAction()

    def mousePressEvent(self, e):
        if not self.p:
            return
        x, y = e.position().x(), e.position().y()
        self._maus = e.position()
        if e.button() == Qt.MiddleButton:
            self._ziehen = ("schieben", x, self.links)
            self.setCursor(Qt.ClosedHandCursor)
            return
        art, i = self._zeile(y)
        if x < KOPF:
            self._kopf_klick(art, i, x, y)
            return
        frame = self._frame(x)
        if e.button() == Qt.LeftButton and (self.strg or e.modifiers() & Qt.ControlModifier):
            # Strg: Hand – Zeitleiste nach links/rechts ziehen (in jedem Werkzeug)
            self._ziehen = ("schieben", x, self.links)
            self.setCursor(Qt.ClosedHandCursor)
            return
        inhalt = art not in ("lineal", "griff")
        if self.werkzeug == "lupe" and inhalt:
            if e.button() == Qt.RightButton:
                self.zoomen(0.5, frame)                      # Rechtsklick: weiter weg
            elif e.button() == Qt.LeftButton:
                raus = bool(e.modifiers() & (Qt.ShiftModifier | Qt.AltModifier))
                self._ziehen = ("lupe", x, x, raus)
            return
        if e.button() == Qt.LeftButton and (knopf := self._knopf_bei(e.position())) is not None:
            _, teil, akt, moeglich, tipp = knopf
            if moeglich:
                self.vorschlagAktion.emit(teil, akt)
            else:
                QToolTip.showText(e.globalPosition().toPoint(), tipp, self)
            return
        if e.button() == Qt.RightButton:
            self._kontextmenue(e, art, i, frame)
            return
        if e.button() != Qt.LeftButton:
            return
        if self.werkzeug == "schnitt" and inhalt:
            # Schnitt an der Mauslinie (bildgenau); der Abspielkopf bleibt, wo er ist
            self.schnittmarkeBewegt.emit(max(0, frame))
            self.schnittKlick.emit()
            return
        geist = self._geist_bei(art, i, frame) if art in ("kamera", "master") else None
        if geist is not None and not (self.ausrichten and self._clip_bei(art, i, frame) is not None):
            # Klick auf einen Vorschlag: wählen (Korb, orange Ton-Welle) – nichts wird abgelegt
            self.vorschlagAktion.emit(geist, "waehlen")
            self.update()
            return
        dazu = bool(e.modifiers() & Qt.ShiftModifier)
        if self.ausrichten and art in ("kamera", "master") and (dazu or (
                self.werkzeug == "lasso" and not ((t0 := self._clip_bei(art, i, frame)) is not None
                                                  and self._markiert(t0)))):
            # Auswahlrechteck (Lasso, beim Schieben mit Umschalt); ohne Ziehen:
            # Umschalt+Klick = Clip dazu/heraus, Lasso-Klick = nur dieser Clip
            self._ziehen = ("rahmen", x, y, x, y, dazu)
            self.update()
            return
        if self.ausrichten and art in ("kamera", "master"):
            schluessel = "Master" if art == "master" else self.p.kameras[i].name
            rand = self._rand_bei(art, i, x) if schluessel in self.entsperrt and self.werkzeug != "lasso" else None
            if rand is not None:
                teil, seite = rand
                self.gewaehlter_clip = teil
                self.clipGewaehlt.emit(teil)
                v = round(teil.versatz * self.p.fps)
                n = teil.frames if hasattr(teil, "frames") else int(round(teil.dauer / self.p.master.tempo
                                                                          * float(self.p.fps)))
                start = v if seite == "anfang" else v + n
                grenzen = self.p.trim_grenzen(teil, seite)
                self._ziehen = ("trimzug", teil, seite, x, start, start, grenzen, (v, n))
                self._cursor(None)
                self.update()
                return
            teil = self._clip_bei(art, i, frame)
            if teil is not None:
                gruppe = [t for t in self.auswahl_clips] if len(self.auswahl_clips) > 1 and \
                    any(teil is t for t in self.auswahl_clips) else []
                if not gruppe:
                    self.auswahl_clips = []
                self.gewaehlter_clip = teil
                self.clipGewaehlt.emit(teil)
                if gruppe and all(self._spur_schluessel(t) in self.entsperrt for t in gruppe):
                    self._ziehen = ("gruppenzug", gruppe, x, self.p.gruppen_spielraum(gruppe), 0, teil)
                    self.setCursor(Qt.ClosedHandCursor)
                    self.update()
                    return
                schluessel = "Master" if art == "master" else self.p.kameras[i].name
                if schluessel in self.entsperrt and not gruppe:
                    v0 = round(teil.versatz * self.p.fps)
                    self._ziehen = ("clipzug", teil, x, self.p.spielraum(teil), v0, v0)
                    self.setCursor(Qt.ClosedHandCursor)
                    self.update()
                    return
        if e.modifiers() & Qt.ShiftModifier:
            self._ziehen = ("auswahl", frame)
            self.auswahl = (frame, frame)
        elif self.trimmen and art != "lineal" and (s := self._schnitt_bei(x)) is not None:
            if s == self.aktiver_schnitt:           # gewählter Schnitt: ziehen
                self._ziehen = ("schnitt", s, x - self._x(self.p.schnitt[s].ab))   # Rückgängig erst bei Bewegung
                self._schnitt_gemerkt = False
            else:                                   # anderer Schnitt: nur wählen – nichts verrutscht
                self.aktiver_schnitt = s
                self.schnittGewaehlt.emit(s)
                self._ziehen = ("nichts",)
        elif self.trimmen and self.aktiver_schnitt is not None and art in ("kamera", "wiedergabe", "griff", "master"):
            self.aktiver_schnitt = None             # Klick daneben: Schnitt abwählen (Modus bleibt)
            self.schnittGewaehlt.emit(-1)
            self._ziehen = ("nichts",)
        elif art in ("kamera", "wiedergabe"):
            # Klick in eine Spur: der Abspielkopf bleibt stehen (wie in Premiere/
            # Resolve/Kdenlive), gesetzt wird er nur im Zeitlineal. Welche Spur
            # der Monitor zeigt, ändert nur ein Klick auf den Spurkopf.
            self._ziehen = ("klick", art, i, x, y, frame)
        elif art in ("lineal", "griff"):
            self._ziehen = ("kopf",)
            self.positionGewaehlt.emit(max(0, frame))
        self.update()

    def mouseMoveEvent(self, e):
        if not self.p:
            return
        x, y = e.position().x(), e.position().y()
        self._maus = e.position()
        if self._ziehen is None:
            if self.schnittmarke is not None and x >= KOPF:
                self.schnittmarkeBewegt.emit(max(0, self._frame(x)))
            self._cursor(e.position())
            self.update()                          # Mauslinie folgt
            return
        if self._ziehen[0] == "schieben":
            _, x0, links0 = self._ziehen
            self._links_setzen(links0 - (x - x0) / self.ppf)
            return
        if self._ziehen[0] == "rahmen":
            _, x0, y0, _, _, dazu = self._ziehen
            self._ziehen = ("rahmen", x0, y0, x, y, dazu)
            self.update()
            return
        if self._ziehen[0] == "lupe":
            _, x0, _, raus = self._ziehen
            self._ziehen = ("lupe", x0, max(KOPF, x), raus)
            self.update()
            return
        if self._ziehen[0] == "gruppenzug":
            _, teile, x0, (lo, hi), _, geklickt = self._ziehen
            d = 0 if abs(x - x0) < 4 else int(round((x - x0) / self.ppf))
            if lo is not None:
                d = max(d, lo)
            if hi is not None:
                d = min(d, hi)
            self._ziehen = ("gruppenzug", teile, x0, (lo, hi), d, geklickt)
            self.update()
            return
        if self._ziehen[0] == "trimzug":
            _, teil, seite, x0, start, _, (lo, hi), lage = self._ziehen
            if abs(x - x0) < 3:
                rand = start
            else:
                rand = self._einrasten(start + int(round((x - x0) / self.ppf)), teil)
            rand = max(lo, min(hi, rand))
            self._ziehen = ("trimzug", teil, seite, x0, start, rand, (lo, hi), lage)
            self.update()
            return
        if self._ziehen[0] == "clipzug":
            _, teil, x0, (links, rechts), _, v0 = self._ziehen
            if abs(x - x0) < 4 and self._ziehen[4] == v0:      # Totzone: Zittern beim Anklicken verschiebt nichts
                return
            n = teil.frames if hasattr(teil, "frames") else int(round(teil.dauer / self.p.master.tempo
                                                                      * float(self.p.fps)))
            v = self._einrasten(v0 + int(round((x - x0) / self.ppf)), teil, n)
            if links is not None:
                v = max(v, links)           # nie über den Nachbarn
            if rechts is not None:
                v = min(v, rechts)
            self._ziehen = ("clipzug", teil, x0, (links, rechts), v, v0)
            self.update()
            return
        frame = max(0, self._frame(x))
        art = self._ziehen[0]
        if art == "klick":
            _, quelle, ki, x0, y0, f0 = self._ziehen
            if abs(x - x0) < 6 and abs(y - y0) < 6:
                return
            if abs(y - y0) > abs(x - x0):
                # senkrecht gezogen → Clip greifen (Abschnitt unter dem Startpunkt)
                idx = self.p.abschnitt_index(f0)
                von, bis = self.p.schnitt[idx].ab, self.p.abschnitt_ende(idx)
                if quelle == "wiedergabe":
                    kam = self.p.schnitt[idx].kamera
                    ki = [k.name for k in self.p.kameras].index(kam) if kam else None
                    if kam is None:
                        self._ziehen = ("nichts",)
                        return
                self._ziehen = ("clip", quelle, ki, von, bis)
                self._cursor(None)
            else:
                self._ziehen = ("nichts",)         # waagrecht in einer Spur: nichts (kein Abspielkopf)
        if self._ziehen[0] == "schnitt":
            _, idx, versatz = self._ziehen
            alt = self.p.schnitt[idx].ab
            if self._frame(x - versatz) != alt and not self._schnitt_gemerkt:
                self.vorAenderung.emit()
                self._schnitt_gemerkt = True
            self.p.schnitt_verschieben(idx, self._frame(x - versatz))
            if self.p.schnitt[idx].ab != alt:
                self.geaendert.emit()
                self.schnittBewegt.emit(idx)
        elif self._ziehen[0] == "auswahl":
            self.auswahl = (self._ziehen[1], frame)
        elif self._ziehen[0] == "kopf":
            self.positionGewaehlt.emit(frame)
        self.update()

    def mouseReleaseEvent(self, e):
        z = self._ziehen
        self._ziehen = None
        if z and z[0] == "clipzug":
            _, teil, _, _, v, v0 = z
            if v != v0:
                self.clipVerschoben.emit(teil, v)
        if z and z[0] == "gruppenzug" and z[4]:
            self.gruppeVerschoben.emit(z[1], z[4])
        elif z and z[0] == "gruppenzug" and self.werkzeug == "lasso":
            self.auswahl_clips = [z[5]]              # Lasso: Klick ohne Ziehen = nur dieser Clip
            self.clipsMarkiert.emit(1)
        if z and z[0] == "lupe":
            _, x0, x1, raus = z
            if abs(x1 - x0) > 6:                    # Bereich gezogen: genau diesen zeigen
                a0, a1 = sorted((self.links + (x0 - KOPF) / self.ppf, self.links + (x1 - KOPF) / self.ppf))
                self.ppf = min(PPF_MAX, max(self.ppf_min, (self.width() - KOPF) / max(1.0, a1 - a0)))
                self._links_setzen(a0)
            else:                                   # Klick: an der Klickstelle näher bzw. weiter weg
                self.zoomen(0.5 if raus else 2.0, self._frame(x0))
        if z and z[0] == "rahmen":
            _, x0, y0, x1, y1, dazu = z
            if abs(x1 - x0) < 4 and abs(y1 - y0) < 4:
                art, i = self._zeile(y0)
                t = self._clip_bei(art, i, self._frame(x0)) if art in ("kamera", "master") else None
                alt = self.markierte()
                if not dazu:                        # Lasso-Klick: nur dieser Clip (bzw. keiner)
                    self.auswahl_clips = [t] if t is not None else []
                    self.gewaehlter_clip = t
                    if t is not None:
                        self.clipGewaehlt.emit(t)
                elif t is not None:                 # Umschalt+Klick: dazu bzw. heraus
                    self.auswahl_clips = [x for x in alt if x is not t] if any(x is t for x in alt) else alt + [t]
                    self.gewaehlter_clip = self.auswahl_clips[-1] if self.auswahl_clips else None
            else:
                neu = self._rahmen_clips(x0, y0, x1, y1)
                alt = self.markierte() if dazu else []
                self.auswahl_clips = alt + [t for t in neu if not any(t is x for x in alt)]
                self.gewaehlter_clip = self.auswahl_clips[-1] if self.auswahl_clips else None
            self.clipsMarkiert.emit(len(self.auswahl_clips))
        if z and z[0] == "trimzug":
            _, teil, seite, _, start, rand, _, _ = z
            if rand != start:
                self.clipGetrimmt.emit(teil, seite, rand)
        if z and z[0] == "auswahl" and self.auswahl[0] == self.auswahl[1]:
            self.auswahl = None
        if z and z[0] == "clip":
            _, quelle, ki, von, _ = z
            ziel = self._zeile(e.position().y())[0]
            if quelle == "kamera" and ziel == "wiedergabe":
                self.kameraGewaehlt.emit(von, self.p.kameras[ki].name)
            elif quelle == "wiedergabe" and ziel != "wiedergabe":
                self.nachHause.emit(von)
        self._cursor(e.position())
        self.update()

    def mouseDoubleClickEvent(self, e):
        if not self.p or e.position().x() < KOPF or self.werkzeug in ("schnitt", "lupe") or self.strg \
                or e.modifiers() & Qt.ControlModifier:
            return
        art, i = self._zeile(e.position().y())
        frame = self._frame(e.position().x())
        if art == "kamera":
            self.kameraGewaehlt.emit(frame, self.p.kameras[i].name)
        elif art == "wiedergabe":
            self.nachHause.emit(frame)
        elif art == "marker" and (m := self._marker_bei(e.position().x())) is not None:
            self._marker_umbenennen(m)

    def _marker_bei(self, x):
        nah = [(abs(self._x(m.bei) - x), n) for n, m in enumerate(self.p.marker)]
        nah = [x for x in nah if x[0] <= 8]
        return self.p.marker[min(nah)[1]] if nah else None

    def _marker_umbenennen(self, m):
        titel, ok = QInputDialog.getText(self, "Lied-Marker", "Titel:", text=m.titel)
        if ok and titel.strip() and titel.strip() != m.titel:
            self.vorAenderung.emit()
            m.titel = titel.strip()
            self.geaendert.emit()

    def _marker_aendern(self, m, aktion):
        self.vorAenderung.emit()
        if aktion == "weg":
            self.p.marker.remove(m)
        else:
            m.bei = self.position
            self.p.marker.sort(key=lambda x: x.bei)
        self.geaendert.emit()

    def _kopf_klick(self, art, i, x, y):
        if art == "kamera":
            k = self.p.kameras[i]
            if KOPF - 46 <= x < KOPF - 26:
                self.spurUmschalten.emit(k.name, "sichtbar")
            elif x >= KOPF - 24:
                self.spurUmschalten.emit(k.name, "ton")
            else:
                self.spurGewaehlt.emit(i, True)
        elif art == "master" and x >= KOPF - 24:
            self.spurUmschalten.emit("Master", "ton")
        elif art == "wiedergabe":
            self.spurGewaehlt.emit(-1, True)

    def _kontextmenue(self, e, art, i, frame):
        menue = QMenu(self)
        vorl = self._clip_bei(art, i, frame) if art in ("kamera", "master") else None
        if vorl is not None and id(vorl) in self.vorlaeufig:
            # vorläufig abgelegter Vorschlag: bestätigen, anderer Treffer oder zurück in den Korb
            self.vorschlagAktion.emit(vorl, "waehlen")
            menue.addAction("✓ Vorschlag bestätigen", lambda: self.vorschlagAktion.emit(vorl, "ok"))
            menue.addAction("Nächster Treffer\tN", lambda: self.vorschlagAktion.emit(vorl, "weiter"))
            menue.addAction("✗ Vorschlag verwerfen (zurück in den Korb)", lambda: self.vorschlagAktion.emit(vorl, "weg"))
            menue.exec(e.globalPosition().toPoint())
            return
        geist = self._geist_bei(art, i, frame) if art in ("kamera", "master") else None
        if geist is not None and not (self.ausrichten and self._clip_bei(art, i, frame) is not None):
            self.vorschlagAktion.emit(geist, "waehlen")
            frei = next(g[3] for g in self.geister if g[5] is geist)
            a = menue.addAction("✓ Vorschlag übernehmen (hier ablegen)", lambda: self.vorschlagAktion.emit(geist, "ok"))
            a.setEnabled(frei)
            if not frei:
                menue.addAction("Belegt – hier überlappt der Vorschlag einen Clip").setEnabled(False)
                menue.addAction("Platz schaffen: Pause verlängern (Pultton-Teil samt Anhang nach hinten) …",
                                lambda: self.vorschlagAktion.emit(geist, "platz"))
            menue.addAction("Hinspringen und ansehen", lambda: self.vorschlagAktion.emit(geist, "zeigen"))
            menue.addAction("Nächster Treffer\tN", lambda: self.vorschlagAktion.emit(geist, "weiter"))
            menue.addAction("✗ Vorschlag verwerfen", lambda: self.vorschlagAktion.emit(geist, "weg"))
            menue.exec(e.globalPosition().toPoint())
            return
        if self.ausrichten and art in ("kamera", "master"):
            teil = self._clip_bei(art, i, frame)
            if teil is not None and len(self.auswahl_clips) > 1 and any(teil is t for t in self.auswahl_clips):
                n = len(self.auswahl_clips)
                menue.addAction(f"{n} markierte Clips neu einmessen (nach Ton)\tE",
                                lambda: self.clipAktion.emit(None, "einmessen"))
                menue.addAction(f"{n} markierte Clips zurück in den Korb\tEntf",
                                lambda: self.clipAktion.emit(None, "korb"))
                menue.addAction(f"{n} markierte Clips aus dem Projekt entfernen\tUmschalt+Entf",
                                lambda: self.clipAktion.emit(None, "entfernen"))
                menue.addAction("Markierung aufheben\tEsc", self.clips_abwaehlen)
                menue.exec(e.globalPosition().toPoint())
                return
            if teil is not None:
                self.auswahl_clips = []
                self.gewaehlter_clip = teil
                self.clipGewaehlt.emit(teil)
                self.update()
                eintraege = ([("Neu einmessen (nach Ton)\tE", "einmessen")] if hasattr(teil, "frames") else []) + \
                    [("Am Abspielkopf teilen\tS", "teilen")]
                if hasattr(teil, "frames"):
                    eintraege.append(("Im Schnitteditor teilen …", "schnitteditor"))
                eintraege += [("Zurück in den Korb\tEntf", "korb"),
                              ("Aus dem Projekt entfernen\tUmschalt+Entf", "entfernen"),
                              ("Durch andere Datei ersetzen …", "ersetzen")]
                for text, was in eintraege:
                    menue.addAction(text, lambda w=was: self.clipAktion.emit(teil, w))
                menue.exec(e.globalPosition().toPoint())
                return
        if art == "marker" and (m := self._marker_bei(e.position().x())) is not None:
            menue.addAction(f"„{m.titel}“ umbenennen …", lambda: self._marker_umbenennen(m))
            menue.addAction("An den Abspielkopf verschieben", lambda: self._marker_aendern(m, "hier"))
            menue.addAction("Lied-Marker löschen", lambda: self._marker_aendern(m, "weg"))
        if art == "kamera":
            name = self.p.kameras[i].name
            menue.addAction(f"„{name}“ in die Wiedergabespur (Abschnitt)",
                            lambda: self.kameraGewaehlt.emit(frame, name))
        elif art == "wiedergabe" and self.p.kamera_bei(frame):
            menue.addAction(f"„{self.p.kamera_bei(frame)}“ nach Hause schicken (schwarz)",
                            lambda: self.nachHause.emit(frame))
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

    def leaveEvent(self, e):
        self._maus = None
        self.update()

    def wheelEvent(self, e):
        if not self.p:
            return
        d = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            self.zoomen(1.25 if d > 0 else 0.8, self._frame(e.position().x()))
        elif self.schnittmarke is not None:
            # Werkzeug Schnitt: Marke bildweise (Alt dreht bei Qt die Richtung → x oder y)
            self.schnittmarkeBewegt.emit(max(0, self.schnittmarke + (1 if d > 0 else -1)))
        else:
            self._links_setzen(self.links - d / 120 * 0.1 * self.sichtbar)


_SCHNEIDE_CURSOR = None


_LUPEN_CURSOR = {}


def lupen_cursor(raus=False):
    """Lupe mit + (näher) bzw. − (weiter weg)."""
    if raus not in _LUPEN_CURSOR:
        bild = QPixmap(32, 32)
        bild.fill(Qt.transparent)
        g = QPainter(bild)
        g.setRenderHint(QPainter.Antialiasing)
        for farbe, breite in (("#000", 5), ("#fff", 2.5)):
            g.setPen(QPen(QColor(farbe), breite))
            g.setBrush(Qt.NoBrush)
            g.drawEllipse(QRectF(3, 3, 17, 17))
            g.drawLine(QPointF(18, 18), QPointF(28, 28))
            g.drawLine(QPointF(7.5, 11.5), QPointF(15.5, 11.5))
            if not raus:
                g.drawLine(QPointF(11.5, 7.5), QPointF(11.5, 15.5))
        g.end()
        _LUPEN_CURSOR[raus] = QCursor(bild, 11, 11)
    return _LUPEN_CURSOR[raus]


def schneide_cursor():
    """Senkrechter Strich „|“ mit Kerben – Mauszeiger beim Werkzeug Schnitt."""
    global _SCHNEIDE_CURSOR
    if _SCHNEIDE_CURSOR is None:
        bild = QPixmap(32, 32)
        bild.fill(Qt.transparent)
        g = QPainter(bild)
        g.setPen(QPen(QColor("#000"), 4))
        g.drawLine(16, 2, 16, 30)
        g.setPen(QPen(QColor("#ff5050"), 2))
        g.drawLine(16, 2, 16, 30)
        g.setPen(QPen(QColor("#ffffff"), 2))
        for y in (3, 29):
            g.drawLine(11, y, 21, y)
        g.end()
        _SCHNEIDE_CURSOR = QCursor(bild, 16, 16)
    return _SCHNEIDE_CURSOR
