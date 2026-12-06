"""Videoanzeige mit libmpv, eingebettet in ein Qt-Widget.

Gespielt wird die Schnittliste aus ``proxy.schnittliste``: Pultton plus je
Kamera eine Spur aus kleinen Clip-Proxies, von mpv live im Raster
zusammengesetzt (``lavfi-complex``). Die Programmansicht (aktive Kamera
bildfüllend) entsteht durch Zoom und Verschieben desselben Bildes – sie kann
nicht asynchron werden. In der Schnittvorschau enthält die Schnittliste nur
die behaltenen Bereiche; die Abspielzeit ist dann die Zeit im fertigen Video.

Das Hauptfenster hat einen Monitor (mit Ton): gewählte Spur, Wiedergabespur
oder Mosaik. Nur beim Schnitte-Bearbeiten kommt ein zweiter, stummer Player
auf derselben Datei dazu (Aus | Ein). Ein Klick auf eine Mosaik-Kachel meldet
``kachelGeklickt``, ein Doppelklick ins Bild ``doppelklick`` (Vollbild).
"""

import locale
import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget

from .. import proxy


class Player(QWidget):
    fehler = Signal(str)
    kachelGeklickt = Signal(int)     # Klick auf eine Kachel im Mosaik
    doppelklick = Signal()           # Doppelklick ins Bild

    def __init__(self, parent=None, ton=True):
        super().__init__(parent)
        self.ton = ton
        self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setMinimumSize(320, 180)
        self.setStyleSheet("background: black;")
        self.mpv = None
        self.fps = 25.0
        self.namen = []
        self.aktiv = 0
        self.programm = False
        self.hinweis = ""
        self.sauber = False       # Schnittvorschau: keine Beschriftung
        self.dunkel = 0.0         # 0 = Bild, 1 = schwarz (Schwarzblenden, Lücken)
        self.titel = ""

    def _mpv(self):
        if self.mpv is None:
            import mpv
            locale.setlocale(locale.LC_NUMERIC, "C")       # verlangt libmpv
            self.mpv = mpv.MPV(wid=str(int(self.winId())), keep_open="always", osc=False,
                               input_default_bindings=False, input_vo_keyboard=False,
                               hr_seek="yes", hwdec="auto-safe", pause=True,
                               osd_level=0, idle=True, vo="gpu,x11",
                               **({} if self.ton else {"aid": "no"}))
            self.mpv.register_key_binding("MBTN_LEFT", self._maus_klick)
            self.mpv.register_key_binding("MBTN_LEFT_DBL", self._doppel)
        return self.mpv

    def _doppel(self, zustand, *_):
        if zustand.startswith(("d", "p")):
            self.doppelklick.emit()           # mpv-Thread → GUI-Thread (queued)

    def mouseDoubleClickEvent(self, e):
        self.doppelklick.emit()               # falls Qt den Doppelklick bekommt (noch kein Video)

    def _maus_klick(self, zustand, *_):
        """Läuft im mpv-Thread; das Signal wird in den GUI-Thread gereicht."""
        if not zustand.startswith(("d", "p")) or self.programm or not self.namen:
            return
        try:
            x, y = self.mpv.mouse_pos["x"], self.mpv.mouse_pos["y"]
            dim = self.mpv.osd_dimensions
            breite, hoehe = self.mpv.width or 16, self.mpv.height or 9
        except Exception:                           # noqa: BLE001
            return
        w, h = dim["w"], dim["h"]
        skala = min(w / breite, h / hoehe)
        vb, vh = breite * skala, hoehe * skala
        n = proxy.raster(len(self.namen))
        sx, sy = int((x - (w - vb) / 2) / vb * n), int((y - (h - vh) / 2) / vh * n)
        if 0 <= sx < n and 0 <= sy < n and sy * n + sx < len(self.namen):
            self.kachelGeklickt.emit(sy * n + sx)

    def laden(self, quelle, fps, namen, start=0, lavfi=None):
        """Schnittliste (oder eine einzelne Datei) laden. ``lavfi`` setzt die
        Spuren zusammen; ``start`` in Frames der geladenen Zeitbasis."""
        self.fps = float(fps)
        self.namen = list(namen)
        m = self._mpv()
        m.pause = True
        m["lavfi-complex"] = lavfi or ""
        m.loadfile(str(quelle), start=f"{max(0, start) / self.fps + 0.001:.6f}")
        self._letzte = None

    def schliessen(self):
        if self.mpv:
            self.mpv.terminate()
            self.mpv = None

    # ---------- Steuerung ----------

    @property
    def geladen(self):
        return self.mpv is not None and self.mpv.path is not None

    def frame(self):
        if not self.geladen:
            return 0
        t = self.mpv.time_pos
        return int(round((t or 0.0) * self.fps))

    def springen(self, frame):
        if self.geladen:
            try:
                self.mpv.seek(max(0, frame) / self.fps + 0.001, reference="absolute", precision="exact")
            except SystemError:
                pass        # Datei lädt noch

    def schritt(self, n):
        if not self.geladen:
            return
        self.mpv.pause = True
        if n == 1:
            self.mpv.command("frame-step")
        elif n == -1:
            self.mpv.command("frame-back-step")
        else:
            self.springen(self.frame() + n)

    def abspielen_umschalten(self):
        if self.geladen:
            self.mpv.pause = not self.mpv.pause

    def tempo(self, x):
        if self.mpv is not None:
            self.mpv.speed = x

    def abspielen(self, an):
        if self.geladen:
            self.mpv.pause = not an

    @property
    def spielt(self):
        return self.geladen and not self.mpv.pause

    def pause(self):
        if self.geladen:
            self.mpv.pause = True

    # ---------- Ansicht ----------

    def ansicht(self, aktiv, programm=None, hinweis="", sauber=False, dunkel=0.0, titel=""):
        """Aktive Kamera hervorheben bzw. (Programmansicht) bildfüllend zeigen.
        aktiv None/-1 in der Programmansicht = schwarz (leere Wiedergabespur).
        sauber: ohne Beschriftung (Schnittvorschau); dunkel: Schwarzanteil 0…1;
        titel: Beschriftung oben links."""
        if programm is not None:
            self.programm = programm
        if self.programm and (aktiv is None or aktiv < 0):
            aktiv, dunkel = -1, 1.0
        dunkel = round(min(1.0, max(0.0, dunkel)), 2)
        zustand = (aktiv, self.programm, hinweis, sauber, dunkel, titel)
        aenderung = zustand != getattr(self, "_letzte", None)
        self.aktiv, self.hinweis, self.sauber, self.dunkel, self.titel = aktiv, hinweis, sauber, dunkel, titel
        if not self.geladen or not aenderung:
            return
        self._letzte = zustand
        n = proxy.raster(len(self.namen))
        if self.programm:
            x, y = proxy.kachel_position(max(0, aktiv), len(self.namen))
            self.mpv.video_zoom = math.log2(n)
            self.mpv.video_pan_x = 0.5 - (x + 0.5) / n
            self.mpv.video_pan_y = 0.5 - (y + 0.5) / n
        else:
            self.mpv.video_zoom = 0
            self.mpv.video_pan_x = 0
            self.mpv.video_pan_y = 0
        self._overlay()

    def _overlay(self):
        """Kamerarahmen und Namen als mpv-OSD (ASS-Zeichnung)."""
        try:
            dim = self.mpv.osd_dimensions
        except Exception:
            return
        if not dim or not dim.get("w"):
            return
        w, h = dim["w"], dim["h"]
        # Videorechteck ohne Zoom selbst berechnen (die OSD-Ränder enthalten den Zoom)
        try:
            breite, hoehe = self.mpv.width or 16, self.mpv.height or 9
        except Exception:
            breite, hoehe = 16, 9
        skala = min(w / breite, h / hoehe)
        vb, vh = breite * skala, hoehe * skala
        x0, y0 = (w - vb) / 2, (h - vh) / 2
        n = proxy.raster(len(self.namen))
        ereignisse = []
        if self.programm:
            # Nachbarkacheln abdecken: nach dem Zoom liegt die aktive Kachel
            # genau im ursprünglichen Videorechteck.
            for r in ((0, 0, x0 + 2, h), (x0 + vb - 2, 0, w, h), (0, 0, w, y0 + 2), (0, y0 + vh - 2, w, h)):
                if r[2] > r[0] and r[3] > r[1]:
                    ereignisse.append(_flaeche(*r))
            if self.dunkel > 0:
                ereignisse.append(_flaeche(x0, y0, x0 + vb, y0 + vh, deckung=self.dunkel))
            if self.titel and not self.sauber:
                ereignisse.append(_text(x0 + 12, y0 + 10, self.titel, 26))
        else:
            kb, kh = vb / n, vh / n
            for i, name in enumerate(self.namen):
                x, y = proxy.kachel_position(i, len(self.namen))
                kx, ky = x0 + x * kb, y0 + y * kh
                ereignisse.append(_text(kx + 8, ky + 6, f"{i + 1}  {name}", 20))
                if i == self.aktiv:
                    ereignisse.append(_rahmen(kx + 2, ky + 2, kx + kb - 2, ky + kh - 2))
        if self.hinweis:
            ereignisse.append(_text(x0 + 12, y0 + vh - 40, self.hinweis, 22, farbe="&H4040FF&"))
        self.mpv.command("osd-overlay", 1, "ass-events", "\n".join(ereignisse), w, h, 0, "no", "no")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._letzte = None


def _text(x, y, text, groesse, farbe="&HFFFFFF&"):
    return (f"{{\\an7\\pos({x:.0f},{y:.0f})\\fs{groesse}\\bord2\\3c&H000000&\\1c{farbe}"
            f"\\fnDejaVu Sans}}{text}")


def _flaeche(x0, y0, x1, y1, deckung=1.0):
    alpha = f"{int(round((1 - deckung) * 255)):02X}"
    return (f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H000000&\\1a&H{alpha}&\\p1}}"
            f"m {x0:.0f} {y0:.0f} l {x1:.0f} {y0:.0f} {x1:.0f} {y1:.0f} {x0:.0f} {y1:.0f}{{\\p0}}")


def _rahmen(x0, y0, x1, y1, staerke=5):
    def rechteck(a, b, c, d):
        return f"m {a:.0f} {b:.0f} l {c:.0f} {b:.0f} {c:.0f} {d:.0f} {a:.0f} {d:.0f}"
    s = staerke
    form = " ".join([rechteck(x0, y0, x1, y0 + s), rechteck(x0, y1 - s, x1, y1),
                     rechteck(x0, y0, x0 + s, y1), rechteck(x1 - s, y0, x1, y1)])
    return f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H00D7FF&\\p1}}{form}{{\\p0}}"
