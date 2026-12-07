"""Bedienleiste direkt über der Zeitleiste: Werkzeuge (Auswahl, Lasso,
Schieben, Schneiden, Schnitte bearbeiten, Lupe), Transport, Zeitanzeige,
Schnittwerkzeuge, Monitor (Spur/Mosaik), Schnittvorschau,
Schnitte bearbeiten und Zoom.

Die Knöpfe benutzen dieselben QActions wie Menü und Tastenkürzel.
"""

import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollBar, QSlider, QToolButton, QWidget

from .zeitleiste import PPF_MAX


def _knopf(aktion, text=None, breit=False):
    k = QToolButton()
    k.setDefaultAction(aktion)
    k.setFocusPolicy(Qt.NoFocus)
    k.setToolButtonStyle(Qt.ToolButtonTextOnly)
    if text:
        aktion.setIconText(text)       # Knopf zeigt iconText; Menü behält den langen Text
    k.setMinimumWidth(k.sizeHint().width() if breit else 30)
    return k


def _trenner():
    t = QFrame()
    t.setFrameShape(QFrame.VLine)
    t.setStyleSheet("color: #555;")
    return t


class Bedienleiste(QWidget):
    zoomGewaehlt = Signal(float)          # Pixel pro Bild

    def __init__(self, fenster, parent=None):
        super().__init__(parent)
        self.setStyleSheet("""
            QWidget { background: #2b2b2b; }
            QToolButton { color: #e6e6e6; background: #3a3a3a; border: 1px solid #4a4a4a;
                          border-radius: 3px; padding: 3px 6px; }
            QToolButton:hover { background: #474747; }
            QToolButton:checked { background: #3d7bd9; border-color: #5a95ee; }
            QLabel { color: #e6e6e6; }
        """)
        h = QHBoxLayout(self)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(4)
        f = fenster

        # Werkzeuge der Zeitleiste – genau eins ist aktiv
        self.werkzeuge = {}
        for name, akt, text, taste in (("auswahl", f.a_w_auswahl, "↖", "Esc"), ("lasso", f.a_w_lasso, "⬚", "R"),
                                       ("schieben", f.a_ausrichten, "✥", "A"), ("schnitt", f.a_w_schnitt, "✂", "B"),
                                       ("trimmen", f.a_trim, "⇤⇥", "T"), ("lupe", f.a_w_lupe, "🔍", "Z")):
            k = _knopf(akt, text)
            k.setMinimumWidth(34)
            k.setToolTip(f"<b>{akt.text().replace('&', '').replace('Werkzeug: ', '')}</b> ({taste})<br>"
                         f"{akt.statusTip()}")
            self.werkzeuge[name] = k
            h.addWidget(k)
        h.addWidget(_trenner())

        # Transport
        for akt, text in ((f.a_anfang_springen, "⏮"), (f.a_schnitt_zurueck, "⏪"), (f.a_bild_zurueck, "◀|"),
                          (f.a_play, "▶"), (f.a_bild_vor, "|▶"), (f.a_schnitt_vor, "⏩"), (f.a_ende_springen, "⏭")):
            k = _knopf(akt, text)
            if akt is f.a_play:
                k.setMinimumWidth(44)
                self.play_knopf = k
            h.addWidget(k)

        self.zeit = QLabel("0:00:00:00")
        self.zeit.setFont(QFont("DejaVu Sans Mono", 13, QFont.Bold))
        self.zeit.setMinimumWidth(130)
        self.zeit.setAlignment(Qt.AlignCenter)
        self.zeit.setToolTip("Position (Konzertzeit bzw. in der Schnittvorschau Videozeit)")
        self.info = QLabel("")
        self.info.setStyleSheet("color: #aaa;")
        self.info.setToolTip("Gesamtlänge bzw. Position im fertigen Video, oben liegende Kamera")
        h.addSpacing(6)
        h.addWidget(self.zeit)
        h.addWidget(self.info)
        h.addWidget(_trenner())

        # Schnitt
        for akt, text in ((f.a_schnitt, "Schnitt (C)"), (f.a_leer, "0 Schwarz"),
                          (f.a_rein, "In"), (f.a_raus, "Out"),
                          (f.a_auslassen, "Auslassen"), (f.a_auslassen_s, "Auslassen + Schwarz"), (f.a_marker, "Marker")):
            h.addWidget(_knopf(akt, text, breit=True))
        h.addWidget(_trenner())

        # Ansicht
        h.addWidget(QLabel("Monitor:"))
        for akt, text in ((f.a_spur, "Spur"), (f.a_mosaik, "Mosaik")):
            h.addWidget(_knopf(akt, text, breit=True))
        h.addWidget(_trenner())
        h.addWidget(_knopf(f.a_vorschau_modus, "Schnittvorschau", breit=True))
        h.addStretch(1)

        # Zoom
        h.addWidget(QLabel("🔍"))
        h.addWidget(_knopf(f.a_zoom_raus, "−"))
        self.zoom = QSlider(Qt.Horizontal)
        self.zoom.setRange(0, 1000)
        self.zoom.setMinimumWidth(90)
        self.zoom.setMaximumWidth(240)
        self.zoom.setFocusPolicy(Qt.NoFocus)
        self.zoom.setToolTip("Zoom der Zeitleiste (Strg+Mausrad)")
        self.zoom.valueChanged.connect(self._zoom_bewegt)
        h.addWidget(self.zoom)
        h.addWidget(_knopf(f.a_zoom_rein, "+"))
        h.addWidget(_knopf(f.a_zoom_alles, "Alles", breit=True))
        self._ppf_min = 0.01

    # Zoomregler logarithmisch zwischen „ganzes Konzert“ und PPF_MAX
    def _zoom_bewegt(self, wert):
        lo, hi = math.log(self._ppf_min), math.log(PPF_MAX)
        self.zoomGewaehlt.emit(math.exp(lo + (hi - lo) * wert / 1000))

    def zoom_anzeigen(self, ppf, ppf_min):
        self._ppf_min = ppf_min
        lo, hi = math.log(ppf_min), math.log(PPF_MAX)
        wert = 0 if hi <= lo else int(round((math.log(max(ppf, ppf_min)) - lo) / (hi - lo) * 1000))
        self.zoom.blockSignals(True)
        self.zoom.setValue(wert)
        self.zoom.blockSignals(False)

    def spielt(self, an):
        self.play_knopf.setText("⏸" if an else "▶")


class Bildlauf(QScrollBar):
    """Horizontale Bildlaufleiste unter der Zeitleiste (in Achsen-Frames)."""

    def __init__(self, zeitleiste):
        super().__init__(Qt.Horizontal)
        self.z = zeitleiste
        self.setFocusPolicy(Qt.NoFocus)
        self.valueChanged.connect(lambda v: None if self._still else self.z.verschieben_auf(v))
        self._still = False

    def anzeigen(self):
        z = self.z
        sichtbar = int(z.sichtbar)
        self._still = True
        maximal = int(round(z.links_max))
        self.setRange(0, maximal)
        self.setVisible(maximal > 0)                  # ganzes Konzert sichtbar → keine Bildlaufleiste
        self.setPageStep(max(1, sichtbar))
        self.setSingleStep(max(1, sichtbar // 20))
        self.setValue(int(z.links))
        self._still = False
