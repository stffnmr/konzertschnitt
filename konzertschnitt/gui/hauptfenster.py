"""Hauptfenster: oben ein Monitor, darunter Bedienleiste, Zeitleiste und Bildlauf.

* Monitor: zeigt die angeklickte Spur – die Wiedergabespur (= fertiges
  Video) oder eine Kamera – oder (Tab) das Mosaik aller Kameras, die
  laufende umrahmt (Klick auf eine Kachel = Kamera ab hier). Doppelklick ins
  Bild = Video im Vollbild, die Tastenkürzel gehen weiter.
* Nur beim Schnitte-Bearbeiten teilt er sich: links das letzte Bild vor dem
  Schnitt („Aus“), rechts das erste danach („Ein“).
* Schnittvorschau (V): Zeitleiste und Wiedergabe in der Zeit des fertigen
  Videos, Auslassungen zusammengeschoben.
* Werkzeuge der Zeitleiste als Knöpfe darüber: Auswahl, Lasso, Schieben
  (Material ausrichten), Schneiden (an der Mauslinie), Schnitte bearbeiten,
  Lupe. Strg gehalten = Hand: Ziehen verschiebt die Zeitleiste.
* Materialkorb (links): Import legt nur in den Korb. „Passend einfügen“
  macht Vorschläge, die erst auf Bestätigung platziert werden. Clips
  verschieben geht nur im Modus „Material ausrichten“.
  Jede Aktion steht im Protokoll.

Speichern passiert automatisch (kurz nach jeder Änderung); Rückgängig hält
die Schnittentscheidungen der Sitzung vor.
"""

import copy
from dataclasses import replace
import sys
from pathlib import Path

import threading

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QKeySequence
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QComboBox, QDialogButtonBox, QDockWidget, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QPlainTextEdit, QAbstractSpinBox, QMessageBox, QProgressBar,
                               QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import analyse, kdenlive, proxy, sync
from ..projekt import Kamera, Marker, MasterTeil, Projekt
from .bedienleiste import Bedienleiste, Bildlauf
from .analyse import AnalyseDialog, ClipAnsicht
from .aufgaben import Aufgabenverwaltung
from .korb import Korb
from .player import Player
from .zeitleiste import Zeitleiste, farbe, zeitcode

ZUSTAND = ("schnitt", "auslassungen", "marker", "anfang", "ende", "kameras", "master",
           "ton_blende", "schwarz_blende", "anfang_schwarz", "ende_schwarz", "breite", "hoehe")


class Hauptfenster(QMainWindow):
    _huellkurveFertig = Signal(object, object)     # (Teil, Hüllkurve) aus dem Hintergrund
    _masterEnvFertig = Signal(str, object)         # (Pultton-Datei, Hüllkurve der ganzen Datei)

    def __init__(self):
        super().__init__()
        self.p: Projekt | None = None
        self.rueck, self.vor = [], []
        self.vorschau = False          # Schnittvorschau: Zeitleiste/Wiedergabe in der Zeit des fertigen Videos
        self.mosaik = False            # Monitor: Mosaik (alle Kameras) oder gewählte Spur
        self.quelle_an = False         # zweiter Player (Aus) – nur beim Schnitte-Bearbeiten
        self._video_voll = None        # Video-Vollbild: was vorher sichtbar war
        self.trimmen = False           # Schnitte bearbeiten
        self.werkzeug = "auswahl"      # auswahl | lasso | schieben | schnitt | trimmen | lupe
        self.schnittmarke = None       # Werkzeug Schnitt: Master-Frame unter der Maus
        self._tasten = set()           # gerade gedrückte Strg/Umschalt/Alt
        self._halt_bei = None          # „Schnitt ansehen“: hier anhalten (Master-Frame)
        self._edl = None               # behaltene Bereiche, die die Player gerade als EDL spielen
        self.aufgaben = Aufgabenverwaltung(self)
        self._neu_laden = False        # Proxy fertig geworden, während abgespielt wurde
        self._aenderungen = 0          # zählt Bearbeitungen (für Hintergrundaufgaben an Kopien)
        self._ticks = 0
        self.vorschlaege = {}          # id(Teil) → (Teil, [SyncErgebnis], gewählter Index)
        self._runde = None           # „Schritt für Schritt einfügen“: offene Clips, aktueller, Zähler, Ton-Cache
        self.ausrichten = False        # Modus „Material ausrichten“
        self._vorschau_veraltet = False
        self.einstellungen = QSettings("konzertschnitt", "konzertschnitt")

        self.quelle = Player(ton=False)
        self.programm = Player()
        for pl in (self.quelle, self.programm):
            pl.setFocusPolicy(Qt.NoFocus)
        for pl in (self.quelle, self.programm):
            pl.kachelGeklickt.connect(self._kachel)
            pl.doppelklick.connect(self.video_vollbild)
        self.zeitleiste = Zeitleiste()
        self.bildlauf = Bildlauf(self.zeitleiste)
        self._aktionen()
        self.bedien = Bedienleiste(self)
        self.korb = Korb(self)
        dock = QDockWidget("Material", self)
        dock.setObjectName("material")
        dock.setWidget(self.korb)
        dock.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable |
                         QDockWidget.DockWidgetClosable)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.resizeDocks([dock], [420], Qt.Horizontal)
        self.dock = dock
        # Seitenleiste ein/aus: beim Schneiden voller Platz für Monitore und Zeitleiste
        self.a_seitenleiste = dock.toggleViewAction()
        self.a_seitenleiste.setText("&Seitenleiste (Material, Protokoll, Aufgaben)")
        self.a_seitenleiste.setIconText("Seitenleiste")
        self.a_seitenleiste.setShortcut(QKeySequence("F9"))
        self.a_seitenleiste.setToolTip("Seitenleiste ein/aus (F9)")
        self.addAction(self.a_seitenleiste)
        self._menue_ansicht.addSeparator()
        self._menue_ansicht.addAction(self.a_seitenleiste)
        self.leiste.addSeparator()
        self.leiste.addAction(self.a_seitenleiste)
        self.a_seitenleiste.triggered.connect(self._seitenleiste_gemerkt)
        if not self.einstellungen.value("seitenleiste", True, type=bool):
            dock.hide()
        self.korb.teilGewaehlt.connect(self._teil_zeigen)
        self._huellkurveFertig.connect(self._huellkurve_da)
        unten = QWidget()
        v = QVBoxLayout(unten)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.bedien)
        self.modusband = QLabel()
        self.modusband.setWordWrap(False)
        self.modusband.hide()
        v.addWidget(self.modusband)
        v.addWidget(self.zeitleiste, 1)
        v.addWidget(self.bildlauf)
        self.monitore = QSplitter(Qt.Horizontal)
        self.monitore.addWidget(self.quelle)
        self.monitore.addWidget(self.programm)
        self.quelle.hide()
        self.unten = unten
        teiler = QSplitter(Qt.Vertical)
        teiler.addWidget(self.monitore)
        teiler.addWidget(unten)
        teiler.setStretchFactor(0, 1)
        teiler.setStretchFactor(1, 0)          # Zeitleiste ist so hoch wie ihre Spuren, der Rest geht an die Monitore
        self.setCentralWidget(teiler)
        self.zeitleiste.ansichtGeaendert.connect(self._zeitleiste_ansicht)
        self.bedien.zoomGewaehlt.connect(lambda ppf: self.zeitleiste.zoom_setzen(ppf))

        z = self.zeitleiste
        z.positionGewaehlt.connect(self._klick_position)
        z.vorAenderung.connect(self._merken)
        z.geaendert.connect(self._geaendert)
        z.spurUmschalten.connect(self._spur_umschalten)
        z.kameraGewaehlt.connect(self._kamera_fuer_abschnitt)
        z.nachHause.connect(lambda f: self._kamera_fuer_abschnitt(f, None))
        z.spurGewaehlt.connect(self._spur_waehlen)
        z.schnittKlick.connect(self.schnitt_setzen)
        z.schnittmarkeBewegt.connect(self._marke_bewegen)
        z.schnittGewaehlt.connect(self._schnitt_waehlen)
        z.schnittBewegt.connect(self._schnitt_bewegt)
        z.clipGewaehlt.connect(self._clip_gewaehlt)
        z.clipVerschoben.connect(self._clip_verschoben)
        z.clipAbgelegt.connect(lambda t, v: self._clip_verschoben(t, v, aus_korb=True))
        z.clipGetrimmt.connect(self._clip_getrimmt)
        z.env_anfordern = self._pultton_env_anfordern
        self._masterEnvFertig.connect(self._pultton_env_da)
        self._env_laeuft = set()
        z.clipAktion.connect(self._clip_aktion)
        z.gruppeVerschoben.connect(self._gruppe_verschoben)
        z.vorschlagAktion.connect(self._vorschlag_aktion)
        z.clipsMarkiert.connect(lambda n: self.statusBar().showMessage(
            f"{n} Clips markiert – gemeinsam ziehen oder ←/→, Entf = in den Korb, Esc = Markierung aufheben"
            if n > 1 else "", 6000))
        z.teil_finden = self._teil_finden

        self.status_pos = QLabel()
        self.status_fortschritt = QProgressBar()
        self.status_fortschritt.setMaximumWidth(260)
        self.status_fortschritt.setRange(0, 1000)
        self.status_fortschritt.hide()
        self.statusBar().addPermanentWidget(self.status_fortschritt)
        self.statusBar().addPermanentWidget(self.status_pos)
        self.aufgaben.geaendert.connect(self._aufgaben_anzeigen)
        self.aufgaben.meldung.connect(lambda text: self.statusBar().showMessage(text, 6000))

        self._speichern_timer = QTimer(self, singleShot=True, interval=1500, timeout=self._speichern)
        self._takt = QTimer(self, interval=40, timeout=self._tick)
        self._takt.start()
        QApplication.instance().installEventFilter(self)

        self.resize(1400, 900)
        self._titel()
        self._fensterknoepfe()

    # ================= Fenster: Vollbild, Fensterknöpfe, dunkle Titelleiste =================

    def _fensterknoepfe(self):
        """Im Vollbild gibt es keine Titelleiste – Minimieren, Vollbild und
        Schließen sitzen dann rechts in der Menüleiste."""
        leiste = QWidget()
        h = QHBoxLayout(leiste)
        h.setContentsMargins(0, 0, 4, 0)
        h.setSpacing(2)
        self._fk = {}
        for name, text, tipp, slot in (("min", "–", "Minimieren", self.showMinimized),
                                       ("voll", "❐", "Vollbild verlassen (F11)", lambda: self.vollbild_setzen(False)),
                                       ("zu", "✕", "Beenden (Strg+Q)", self.close)):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tipp)
            b.setFocusPolicy(Qt.NoFocus)
            b.setAutoRaise(True)
            b.setMinimumWidth(30)
            if name == "zu":
                b.setStyleSheet("QToolButton:hover { background: #c42b1c; color: white; }")
            b.clicked.connect(slot)
            h.addWidget(b)
            self._fk[name] = b
        self.menuBar().setCornerWidget(leiste, Qt.TopRightCorner)
        leiste.setVisible(False)
        self._fk_leiste = leiste

    def _seitenleiste_gemerkt(self, an):
        self.einstellungen.setValue("seitenleiste", bool(an))

    def vollbild_setzen(self, an):
        an = bool(an)
        self.a_vollbild.setChecked(an)
        self.einstellungen.setValue("vollbild", an)
        if an:
            self.showFullScreen()
        else:
            self.showNormal()
            self.showMaximized()
        self._fk_leiste.setVisible(an)
        self.menuBar().adjustSize()

    def showEvent(self, e):
        super().showEvent(e)
        self._titelleiste_dunkel()

    def _titelleiste_dunkel(self):
        """Fenstermodus: die Titelleiste des Fenstermanagers dunkel anfordern
        (Cinnamon/GNOME werten _GTK_THEME_VARIANT aus). Schlägt still fehl,
        wenn xprop fehlt oder der Fenstermanager das nicht kann."""
        import shutil
        import subprocess
        if sys.platform.startswith("linux") and shutil.which("xprop") and \
                QApplication.platformName() == "xcb":
            subprocess.Popen(["xprop", "-id", str(int(self.winId())), "-f", "_GTK_THEME_VARIANT", "8u",
                              "-set", "_GTK_THEME_VARIANT", "dark"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _player(self):
        return (self.programm, self.quelle)

    def _modus_anzeigen(self):
        """Farbiges Band über der Zeitleiste: welcher Modus gilt, was tun die Tasten, wie raus."""
        teile = []
        if self.werkzeug == "schnitt":
            teile.append(("#c03030", "SCHNEIDEN – Klick schneidet an der Mauslinie (Mausrad/←/→ = 1 Bild, C = an der "
                          "Marke) · Strg+Ziehen verschiebt · Esc beendet"))
        if self.werkzeug == "lupe":
            teile.append(("#5a5aa0", "LUPE – Klick = näher, Rechtsklick oder Umschalt+Klick = weiter weg, Ziehen = "
                          "genau diesen Bereich zeigen · Esc beendet"))
        if self.trimmen:
            if self.zeitleiste.aktiver_schnitt is None:
                teile.append(("#b08a00", "SCHNITTE BEARBEITEN – Schnitt anklicken (Dreieck oder Linie) oder ↑/↓ "
                              "wählt ihn · Esc beendet"))
            else:
                teile.append(("#b08a00", "SCHNITT GEWÄHLT – ziehen oder ←/→ (Umschalt 5, Alt 1 s) verschiebt, "
                              "Entf löscht, Leertaste = ansehen, Klick daneben = abwählen · Esc"))
        st = getattr(self, "_runde", None)
        if st:
            aktuell = st.get("aktuell")
            teile.append(("#2f6fa0", f"SCHRITT FÜR SCHRITT – {st['fertig']} bestätigt, "
                          f"{len(st['aus'])} verworfen · "
                          + (f"jetzt: {self._teil_name(aktuell)} – ansehen, dann ✓ Strg+Enter / ✗ verwerfen / N"
                             if aktuell is not None else "suche den nächsten …") + " · Esc beendet"))
        if self.werkzeug == "lasso":
            teile.append(("#c06010", "LASSO – Rechteck ziehen markiert Clips (Umschalt: dazu), markierte ziehen "
                          "oder ←/→ · Entf = zurück in den Korb · Esc beendet"))
        elif self.ausrichten:
            teile.append(("#c06010", "SCHIEBEN (Material ausrichten) – Clips ziehen, ←/→, Ränder ziehen · "
                          "Rechtsklick: neu einmessen, teilen, … · Entf = zurück in den Korb · Esc beendet"))
        if self.vorschau:
            teile.append(("#2f7a3a", "SCHNITTVORSCHAU – Zeitleiste in Videozeit, Auslassungen zusammengeschoben · V beendet"))
        if not teile:
            self.modusband.hide()
            return
        farbe = teile[0][0]
        self.modusband.setText("   ·   ".join(t for _, t in teile))
        self.modusband.setStyleSheet(f"background: {farbe}; color: white; font-weight: bold; padding: 3px 8px;")
        self.modusband.show()

    # ================= Aktionen, Menüs, Symbolleiste =================

    def _a(self, text, slot, kuerzel=None, tip=None):
        a = QAction(text, self)
        if kuerzel:
            a.setShortcuts([QKeySequence(k) for k in (kuerzel if isinstance(kuerzel, list) else [kuerzel])])
        if tip:
            a.setStatusTip(tip)
        a.triggered.connect(slot)
        self.addAction(a)
        return a

    def _aktionen(self):
        a = self._a
        self.a_neu = a("&Neues Projekt …", self.neu_dialog, "Ctrl+N")
        self.a_oeffnen = a("Ö&ffnen …", self.oeffnen_dialog, "Ctrl+O")
        self.a_import = a("Material &hinzufügen …", self.material_dialog, "Ctrl+I",
                          "Pultton-Teile, Kameras oder weitere Kamerateile ins Projekt holen")
        self.a_speichern = a("&Speichern", self._speichern, "Ctrl+S")
        self.a_kdenlive = a("Als &Kdenlive exportieren …", self.kdenlive_export, "Ctrl+E",
                            "Schnitt als .kdenlive – zum Feinschliff in Kdenlive")
        self.a_roh = a("Rohspuren als Kdenlive …", lambda: self.kdenlive_export(roh=True),
                       tip="Alle Kameras synchron und ungeschnitten – zum Arbeiten wie bisher")
        self.a_render = a("&Rendern …", self.rendern_dialog, "Ctrl+R")
        self.a_vorschau = a("&Probe-Video rendern (klein) …", lambda: self.rendern_dialog(vorschau=True))
        self.a_lieder = a("&Lieder einzeln rendern …", self.lieder_rendern,
                          tip="Je Lied-Marker eine Datei „01 Titel.mp4“ (bis zum nächsten Marker)")
        self.a_ende = a("&Beenden", self.close, "Ctrl+Q")

        self.a_rueck = a("&Rückgängig", self.rueckgaengig, "Ctrl+Z")
        self.a_vor = a("&Wiederholen", self.wiederholen, ["Ctrl+Shift+Z", "Ctrl+Y"])
        self.a_schnitt = a("&Schnitt am Abspielkopf", self.schnitt_setzen, ["C", "Ctrl+C"],
                           "Schnitt durch alle Spuren am Abspielkopf (auch beim Abspielen; "
                           "beim Werkzeug Schnitt an der Marke)")
        self.a_schnitt_weg = a("Schnitt &entfernen", self.schnitt_entfernen, ["Del", "Backspace"],
                               "Gewählten Schnitt bzw. Schnitt am Beginn des aktuellen Abschnitts entfernen")
        self.a_hoch = a("&Gewählte Spur in die Wiedergabe", self._gewaehlte_hoch, ["Return", "Enter"],
                        "Clip der gewählten Spur unter dem Abspielkopf in die Wiedergabespur")
        self.a_leer = a("Ab hier schwar&z (Wiedergabe leer)", lambda: self.kamera_ab_hier(None), "0",
                        "Schnitt am Abspielkopf, die Kamera geht nach Hause")
        self.a_rein = a("Bereich-Anfang (&In)", lambda: self._auswahl_setzen(0), "I")
        self.a_raus = a("Bereich-Ende (&Out)", lambda: self._auswahl_setzen(1), "O")
        self.a_auslassen = a("Bereich &auslassen", lambda: self.auslassen(False), "X",
                             "Markierten Bereich herausschneiden – Ton wird übergeblendet")
        self.a_auslassen_s = a("Bereich auslassen mit Schwarzblen&de", lambda: self.auslassen(True), "Shift+X",
                               "z. B. Halbzeit")
        self.a_wieder = a("Auslassung wieder&herstellen", self.wiederherstellen, "U")
        self.a_marker = a("Lied-&Marker …", self.marker_setzen, "M")
        self.a_anfang = a("Videoan&fang hier", lambda: self._grenze("anfang"), ["Shift+Home", "["])
        self.a_endeh = a("Videoe&nde hier", lambda: self._grenze("ende"), ["Shift+End", "]"])
        self.a_einst = a("Projekt&einstellungen …", self.einstellungen_dialog)
        self.a_trim = a("Werkzeug: Schnitte &bearbeiten", lambda an: self.werkzeug_setzen("trimmen" if an else None),
                        "T", "Schnitt anklicken (Dreieck oder Linie) = wählen; dann ziehen oder ←/→ (bildweise), "
                             "Entf löscht – Monitor zeigt Aus | Ein")
        self.a_w_auswahl = a("Werkzeug: A&uswahl", lambda: self.werkzeug_setzen("auswahl"),
                             tip="Standard: Abspielkopf im Lineal, Clips hoch/nach Hause ziehen, Umschalt+Ziehen "
                                 "= Zeitbereich (auch Esc)")
        self.a_w_lasso = a("Werkzeug: &Lasso", lambda an: self.werkzeug_setzen("lasso" if an else None), "R",
                           "Rechteck ziehen markiert Clips (Umschalt: dazu) – dann gemeinsam ziehen, ←/→, Entf")
        self.a_w_schnitt = a("Werkzeug: Sch&neiden", lambda an: self.werkzeug_setzen("schnitt" if an else None), "B",
                             "Klick schneidet an der Mauslinie (bildgenau, Mausrad = 1 Bild)")
        self.a_w_lupe = a("Werkzeug: Lu&pe", lambda an: self.werkzeug_setzen("lupe" if an else None), "Z",
                          "Klick = näher, Rechtsklick/Umschalt+Klick = weiter weg (an der Klickstelle), "
                          "Ziehen = Bereich zeigen")
        for x in (self.a_trim, self.a_w_auswahl, self.a_w_lasso, self.a_w_schnitt, self.a_w_lupe):
            x.setCheckable(True)
        self.a_w_auswahl.setChecked(True)
        a("Zurück / Modus beenden", self.esc, "Esc")

        fps = lambda: int(self._fps())                                  # noqa: E731
        self.a_play = a("Abspielen/Pause", self.player_umschalten, "Space")
        self.a_bild_zurueck = a("Bild zurück", lambda: self._schritt(-1, -1), "Left")
        self.a_bild_vor = a("Bild vor", lambda: self._schritt(1, 1), "Right")
        # Schrittweiten überall gleich – für Abspielkopf, gewählten Schnitt und gewählten Clip
        a("5 Bilder zurück", lambda: self._schritt(-5, -5), "Shift+Left")
        a("5 Bilder vor", lambda: self._schritt(5, 5), "Shift+Right")
        a("1 s zurück", lambda: self._schritt(-fps(), -fps()), "Alt+Left")
        a("1 s vor", lambda: self._schritt(fps(), fps()), "Alt+Right")
        a("10 s zurück", lambda: self._schritt(-10 * fps(), None), "PgUp")
        a("10 s vor", lambda: self._schritt(10 * fps(), None), "PgDown")
        self.a_schnitt_zurueck = a("Vorheriger Schnitt", lambda: self._schnitt_springen(-1), ["Up", "Ctrl+Left"])
        self.a_schnitt_vor = a("Nächster Schnitt", lambda: self._schnitt_springen(1), ["Down", "Ctrl+Right"])
        a("Vorheriges Lied", lambda: self._lied_springen(-1), "Ctrl+PgUp")
        a("Nächstes Lied", lambda: self._lied_springen(1), "Ctrl+PgDown")
        self.a_anfang_springen = a("Zum Anfang", self._zum_anfang, "Home")
        self.a_ende_springen = a("Zum Ende", self._zum_ende, "End")
        a("Spur darüber wählen", lambda: self._spur_wechseln(-1), "Shift+Up")
        a("Spur darunter wählen", lambda: self._spur_wechseln(1), "Shift+Down")
        a("Zurück und weiterspielen (J)", self.jkl_j, "J")
        a("Pause (K)", self.jkl_k, "K")
        a("Abspielen / schneller (L)", self.jkl_l, "L")

        gruppe = QActionGroup(self)
        self.a_spur = a("Monitor: gewählte &Spur", lambda: self.quelle_setzen(False),
                        tip="Der Monitor zeigt die angeklickte Spur – auch die Wiedergabespur (= fertiger Schnitt)")
        self.a_mosaik = a("Monitor: &Mosaik (alle Kameras)", lambda: self.quelle_setzen(True),
                          tip="Alle Kameras im Raster, die laufende umrahmt – Klick auf eine Kachel = Kamera ab hier")
        for x in (self.a_spur, self.a_mosaik):
            x.setCheckable(True)
            gruppe.addAction(x)
        self.a_spur.setChecked(True)
        self.a_tab = a("Monitor: Spur ↔ Mosaik", lambda: self.quelle_setzen(not self.mosaik), "Tab")
        self.a_vorschau_modus = a("&Schnittvorschau (Zeit des fertigen Videos)",
                                  lambda an: self.vorschau_setzen(an), "V")
        self.a_vorschau_modus.setCheckable(True)
        self.a_vollbild = a("&Vollbild", lambda an: self.vollbild_setzen(an), "F11",
                            "Ganzer Bildschirm ohne Fensterleiste – Fenster-Knöpfe sitzen dann rechts in der Menüleiste")
        self.a_vollbild.setCheckable(True)
        self.a_video_voll = a("&Video im Vollbild", lambda: self.video_vollbild(), "Shift+F11",
                              "Nur das Video, bildschirmfüllend – Tastenkürzel gehen weiter; Doppelklick oder Esc zurück")
        self.a_zoom_rein = a("Hineinzoomen", lambda: self.zeitleiste.zoomen(1.5), ["+", "="])
        self.a_zoom_raus = a("Herauszoomen", lambda: self.zeitleiste.zoomen(1 / 1.5), "-")
        self.a_zoom_alles = a("Ganzes Konzert zeigen", self.zeitleiste.alles_zeigen, "Shift+Z")

        self.a_passend = a("&Passend einfügen", self.passend_einfuegen, "Ctrl+P",
                           "Für die gewählten Clips im Korb (sonst alle) per Ton Plätze vorschlagen")
        self.a_schrittweise = a("&Schritt für Schritt einfügen", self.schrittweise_einfuegen,
                                tip="Gewählte (sonst alle) Kamera-Clips im Korb einzeln: der sicherste kommt vorläufig in "
                                    "die Spur, du bestätigst oder verwirfst, dann wird mit engerem Rahmen weitergesucht")
        self.a_schrittweise.setIconText("Schritt für Schritt einfügen")
        self.a_alles_auto = a("Korb: sichere Treffer sofort &platzieren …", self.alles_automatisch,
                              tip="Für jeden Clip im Korb wird der beste sichere Ton-Treffer ohne einzelne "
                                  "Nachfrage übernommen; unsichere bleiben im Korb (steht im Protokoll)")
        self.a_vorschlag_ok = a("Vorschlag &übernehmen", self.vorschlag_uebernehmen, "Ctrl+Return",
                                "Gewählte (sonst alle) Vorschläge platzieren")
        self.a_vorschlag_weiter = a("&Nächster Treffer", self.vorschlag_weiter, "N",
                                    "Beim gewählten Vorschlag die nächstbeste Stelle zeigen")
        self.a_vorschlag_weg = a("Vorschlag &verwerfen", self.vorschlag_verwerfen,
                                 tip="Gewählte (sonst alle) Vorschläge verwerfen")
        self.a_ausrichten = a("Werkzeug: Schieben (Material &ausrichten)",
                              lambda an: self.werkzeug_setzen("schieben" if an else None), "A",
                              "Modus: Clips verschieben, kürzen, teilen, neu einmessen, aus dem Korb ablegen – nur in diesem Modus")
        self.a_ausrichten.setCheckable(True)
        self.a_analysieren = a("Material a&nalysieren …", self.material_analysieren,
                               tip="Gewählte Dateien/Kamera: mehrere Takes in einer Datei? Gehören Dateien zusammen?")
        self.a_analysieren.setIconText("Material analysieren …")
        self.a_drift = a("Pultton-&Drift prüfen …", self.drift_pruefen,
                         tip="Wandert der Versatz aller Kameras gleich? Dann geht die Uhr des Pultrekorders falsch")
        self.a_drift.setIconText("Drift prüfen …")
        self.a_zurueck_korb = a("Zurück in den Korb", self.zurueck_in_korb,
                                tip="Gewählten Clip aus der Spur nehmen (nur beim Ausrichten)")
        self.a_clip_teilen = a("Clip am Abspielkopf &teilen", lambda: self.clip_teilen(), "S",
                               "Gewählten Clip in zwei Clips teilen (beim Ausrichten)")
        self.a_clip_einmessen = a("Clip &neu einmessen (nach Ton)", lambda: self.clip_neu_einmessen(), "E",
                                  "Gewählten bzw. markierte Kamera-Clips per Ton nahe ihrer Lage (±3 s) neu einmessen "
                                  "– z. B. nach dem Pultton-Angleich (beim Ausrichten)")
        self.a_clip_entfernen = a("Clip aus dem Projekt &entfernen", lambda: self.clip_entfernen(), "Shift+Del",
                                  "Gewählten Clip (Zeitleiste) bzw. gewählte Dateien im Korb aus dem Projekt nehmen "
                                  "– die Dateien selbst bleiben")
        self.a_clip_ersetzen = a("Clip durch andere Datei e&rsetzen …", lambda: self.clip_ersetzen(),
                                 tip="Gewählten Clip durch eine bearbeitete Fassung derselben Aufnahme ersetzen "
                                     "(gleicher Anfang)")
        for akt, kurz in ((self.a_passend, "Passend einfügen"), (self.a_alles_auto, "Sichere Treffer platzieren …"),
                          (self.a_vorschlag_ok, "✓ Übernehmen"), (self.a_vorschlag_weiter, "Nächster Treffer"),
                          (self.a_vorschlag_weg, "✗ Verwerfen"), (self.a_ausrichten, "Material ausrichten"),
                          (self.a_zurueck_korb, "↩ In den Korb")):
            akt.setIconText(kurz)
        self.a_sync_bericht = a("Sync-&Bericht / manuell korrigieren …", self.sync_bericht)
        self.a_pruefen = a("&Dateien prüfen (externe Bearbeitung) …", self.dateien_pruefen)
        self.a_proxy = a("Vorschau-Proxies neu erzeugen", lambda: self.proxy_erzeugen(neu=True))
        self.a_hilfe = a("&Tastenkürzel", self.hilfe, "F1")

        mb = self.menuBar()
        m = mb.addMenu("&Datei")
        for x in (self.a_neu, self.a_oeffnen, self.a_import, self.a_speichern, None, self.a_kdenlive, self.a_roh, None,
                  self.a_render, self.a_vorschau, self.a_lieder, None, self.a_einst, None, self.a_ende):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("&Bearbeiten")
        for x in (self.a_rueck, self.a_vor, None, self.a_w_auswahl, self.a_w_lasso, self.a_ausrichten,
                  self.a_w_schnitt, self.a_trim, self.a_w_lupe, None, self.a_schnitt, self.a_schnitt_weg, None,
                  self.a_hoch, self.a_leer, None, self.a_rein, self.a_raus, self.a_auslassen, self.a_auslassen_s,
                  self.a_wieder, None, self.a_marker, self.a_anfang, self.a_endeh):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("&Material")
        for x in (self.a_import, self.a_analysieren, None, self.a_passend, self.a_schrittweise, self.a_alles_auto, None,
                  self.a_zurueck_korb,
                  self.a_clip_einmessen, self.a_clip_teilen, self.a_clip_entfernen, self.a_clip_ersetzen):
            m.addSeparator() if x is None else m.addAction(x)
        self.m_kamera = mb.addMenu("&Kamera")
        m = mb.addMenu("&Sync")
        for x in (self.a_sync_bericht, self.a_drift):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("E&xtras")
        for x in (self.a_pruefen, self.a_proxy):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("&Ansicht")
        self._menue_ansicht = m
        for x in (self.a_spur, self.a_mosaik, self.a_tab, None, self.a_video_voll, self.a_vorschau_modus, None,
                  self.a_zoom_rein, self.a_zoom_raus, self.a_zoom_alles, None, self.a_vollbild):
            m.addSeparator() if x is None else m.addAction(x)
        mb.addMenu("&Hilfe").addAction(self.a_hilfe)

        for akt in list(self.actions()):
            if akt.shortcut().toString():
                akt.setToolTip(f"{akt.text().replace('&', '')}  ({tastenname(akt.shortcut())})")
        for akt, kurz in ((self.a_oeffnen, "Öffnen …"), (self.a_import, "Material hinzufügen …"),
                          (self.a_kdenlive, "Kdenlive …"), (self.a_render, "Rendern …"),
                          (self.a_rueck, "↶"), (self.a_vor, "↷")):
            akt.setIconText(kurz)
        self.leiste = self.addToolBar("Projekt")
        self.leiste.setObjectName("projekt")
        for x in (self.a_oeffnen, self.a_import, None, self.a_rueck, self.a_vor, None,
                  self.a_kdenlive, self.a_render):
            self.leiste.addSeparator() if x is None else self.leiste.addAction(x)
        self.kamera_leiste = self.addToolBar("Kameras")
        self.kamera_leiste.setObjectName("kameras")
        self._kamera_aktionen = []

    def _kameras_einrichten(self):
        for akt in self._kamera_aktionen:
            self.removeAction(akt)
        self._kamera_aktionen = []
        self.m_kamera.clear()
        self.kamera_leiste.clear()
        self.kamera_leiste.addWidget(QLabel("  Kamera: "))
        for i, k in enumerate(self.p.kameras[:9]):
            akt = self._a(f"{i + 1}  {k.name}", lambda _=False, n=k.name: self.kamera_ab_hier(n), str(i + 1),
                          f"Schnitt am Abspielkopf, ab hier {k.name} in der Wiedergabe")
            akt.setToolTip(f"Ab hier {k.name} in der Wiedergabe (Taste {i + 1}; Strg+{i + 1}: ganzer Abschnitt)")
            akt2 = self._a(f"{k.name} für ganzen Abschnitt", lambda _=False, n=k.name: self._kamera_fuer_abschnitt(
                self.zeitleiste.position, n), f"Ctrl+{i + 1}")
            self.m_kamera.addAction(akt)
            self.m_kamera.addAction(akt2)
            knopf = QToolButton()
            knopf.setDefaultAction(akt)
            knopf.setFocusPolicy(Qt.NoFocus)
            knopf.setStyleSheet(f"QToolButton {{ border-left: 6px solid {farbe(i).name()}; padding: 3px 8px; }}")
            self.kamera_leiste.addWidget(knopf)
            self._kamera_aktionen += [akt, akt2]
        akt0 = self._a("Schwarz für ganzen Abschnitt", lambda: self._kamera_fuer_abschnitt(
            self.zeitleiste.position, None), "Ctrl+0")
        self.m_kamera.addAction(akt0)
        self._kamera_aktionen.append(akt0)
        self.m_kamera.addSeparator()
        self.m_kamera.addAction(self.a_leer)
        self.m_kamera.addAction(self.a_hoch)
        for b in self.leiste.findChildren(QToolButton):
            b.setFocusPolicy(Qt.NoFocus)

    # ================= Projekt laden/speichern =================

    def oeffnen(self, pfad):
        try:
            p = Projekt.laden(pfad)
        except Exception as e:                      # noqa: BLE001
            QMessageBox.critical(self, "Öffnen", f"{pfad}:\n{e}")
            return
        for pl in self._player():
            pl.pause()
        if self.trimmen:
            self.trimmen_setzen(False)
        self.p = p
        self.rueck, self.vor = [], []
        self.einstellungen.setValue("zuletzt", str(p.pfad))
        self._kameras_einrichten()
        try:
            env = sync.huellkurve_laden(p)
        except Exception:                           # noqa: BLE001
            env = None
        self.zeitleiste.projekt_setzen(p, env)
        self._titel()
        self.vorschlaege = {}
        self._vorschlaege_abgleichen()          # vorläufig abgelegte Vorschläge aus der Projektdatei
        self.werkzeug_setzen("auswahl")
        self._geister()
        self.korb.aktualisieren()
        self.protokoll(f"Projekt geöffnet: {p.pfad.name}")
        korb = p.im_korb()
        if korb:
            self.protokoll(f"{len(korb)} Clip(s) liegen im Korb – „Passend einfügen“ oder beim Ausrichten ablegen")
        self.vorschau_aktualisieren()

    def vorschau_aktualisieren(self):
        """Alles zum Abspielen Nötige anstoßen – im Hintergrund, nichts blockiert:
        Pultton neu schreiben (wenn sich Teile, Lagen oder Tempo geändert haben)
        und fehlende Vorschau-Proxies erzeugen (einmal je Datei). Abgespielt wird
        sofort mit dem, was schon da ist; fehlende Proxies sind solange schwarz."""
        if not self.p:
            return
        p = self.p
        if sync.master_noetig(p) and not self.aufgaben.hat("pultton"):
            self.protokoll("Pultton neu schreiben …")

            def aufgabe(arb):
                kopie = arb.daten
                sync.master_schreiben(kopie, arb.meldung.emit)
                return kopie, sync.huellkurve_laden(kopie)

            def danach(erg):
                kopie, env = erg
                if self.p is not p:
                    return
                if kopie.master_stand() == p.master_stand():
                    for feld in ("datei", "dauer", "abtastrate", "dateigroesse", "geschrieben"):
                        setattr(p.master, feld, getattr(kopie.master, feld))
                    self._vorschau_veraltet = False
                    self.zeitleiste.env = env
                    self.zeitleiste.update()
                    p.speichern()
                    self._proxy_fertig()
                else:
                    self.vorschau_aktualisieren()      # inzwischen wieder geändert
            self._hintergrund("Pultton schreiben", aufgabe, danach, art="pultton",
                              vorbereiten=lambda: copy.deepcopy(self.p))
        fehlen = proxy.fehlende(p)
        if fehlen and not self.aufgaben.hat("proxy"):
            self.protokoll(f"{len(fehlen)} Vorschau-Proxy(s) erzeugen (einmal je Datei) – fehlende Clips solange schwarz")

            def aufgabe(arb):
                for n, d in enumerate(fehlen):
                    arb.meldung.emit(f"Vorschau-Proxy {n + 1}/{len(fehlen)}: {Path(d).name}")
                    proxy.clip_erzeugen(p, d, lambda a, n=n: arb.fortschritt.emit((n + a) / len(fehlen)))
                    arb.zwischen.emit(d)
                return len(fehlen)

            def danach(_):
                if self.p is p:
                    self._proxy_fertig()
                    if proxy.fehlende(p):
                        self.vorschau_aktualisieren()     # inzwischen neue Dateien importiert
            self._hintergrund("Vorschau-Proxies", aufgabe, danach, art="proxy",
                              zwischen=lambda _: self.p is p and self._proxy_fertig())
        self._proxy_laden()

    def _proxy_fertig(self):
        """Neuer Proxy oder Pultton fertig: Schnittliste neu laden – beim
        Abspielen erst beim nächsten Anhalten, damit nichts ruckelt."""
        if self.programm.spielt:
            self._neu_laden = True
        else:
            self._proxy_laden()

    def _proxy_laden(self):
        if not self.p:
            return
        self._neu_laden = False
        pos = self.zeitleiste.position
        self._edl = self.p.behaltene_bereiche() if self.vorschau else None
        namen = [k.name for k in self.p.kameras]
        liste, lavfi = proxy.schnittliste(self.p, self._edl)
        self._geladen = (liste, lavfi, namen)
        for pl in self._player():
            if pl is self.quelle and not self.quelle_an:
                continue
            pl.laden(liste, self.p.fps, namen, start=self._ziel(pos), lavfi=lavfi)
        self.springen(pos)
        self._ansicht(pos, erzwingen=True)

    def _speichern(self):
        if self.p:
            self.p.speichern()
            self._titel()

    def _titel(self):
        name = self.p.pfad.name if self.p else "kein Projekt"
        self.setWindowTitle(f"Konzertschnitt – {name}")

    def neu_dialog(self):
        d = ImportDialog(self)
        if d.exec() != QDialog.Accepted:
            return
        ziel, master, kameras = d.werte()

        def aufgabe(arb):
            p = Projekt.neu(master, kameras, basis=Path(ziel).parent, meldung=arb.meldung.emit)
            p.pfad = Path(ziel)
            p.speichern()
            return p.pfad
        self._hintergrund("Projekt anlegen", aufgabe, lambda pfad: self.oeffnen(pfad), art="lesen")

    def material_dialog(self):
        """Material nachträglich hinzufügen: Pultton-Teile, neue Kameras oder
        weitere Teile vorhandener Kameras. Schnitte bleiben erhalten."""
        if not self.p:
            self.neu_dialog()
            return
        self.dock.show()                              # Korb zeigt, wo das Material landet
        d = ImportDialog(self, self.p)
        if d.exec() != QDialog.Accepted:
            return
        _, master, kameras = d.werte()
        p = self.p
        self.protokoll("Import: Dateien werden untersucht …")

        def aufgabe(arb):
            # an einer Kopie vorbereiten (Umverpacken, Bilder zählen) – du schneidest derweil weiter
            return arb.daten.material_hinzufuegen(master, kameras, meldung=arb.meldung.emit)

        def danach(neue):
            if self.p is not p:
                return
            self._import_eintragen(neue)
        self._hintergrund("Material hinzufügen", aufgabe, danach, vorbereiten=lambda: copy.deepcopy(self.p))

    def _import_eintragen(self, neue):
        """Vorbereitete neue Teile in den aktuellen Stand eintragen (in den Korb)."""
        p = self.p
        if not neue:
            self.protokoll("Import: nichts Neues")
            return
        self._merken("Import")
        kameras_vorher = [k.name for k in p.kameras]
        bekannt = {p.datei(t.datei) for t in p.master.teile} | \
            {p.datei(t.quelle or t.datei) for k in p.kameras for t in k.teile}
        n = 0
        for name, t in neue:
            if p.datei(getattr(t, "quelle", "") or t.datei) in bekannt:
                continue
            if name is None:
                if any(x.versatz is not None for x in p.master.teile):
                    t.versatz, t.messung = None, {}
                p.master.teile.append(t)
            else:
                try:
                    k = p.kamera(name)
                except KeyError:
                    k = Kamera(name=name)
                    p.kameras.append(k)
                k.teile.append(t)
            n += 1
        p.master_aktualisieren()
        if [k.name for k in p.kameras] != kameras_vorher:
            self._kameras_einrichten()
            self.zeitleiste.projekt_setzen(p, self.zeitleiste.env)
        self.protokoll(f"Import: {n} neue Datei(en) liegen im Korb")
        self._material_geaendert()

    def _projekt_uebernehmen(self, p, ergebnisse, vorher=None):
        """Ergebnis eines Hintergrundjobs (an einer Kopie) übernehmen. Mit
        ``vorher`` (Zustand davor) bleibt es rückgängig machbar."""
        if self.trimmen:
            self.trimmen_setzen(False)
        self.p = p
        p.speichern()
        if vorher is not None:
            self.rueck.append(vorher)
            self.vor.clear()
        else:
            self.rueck, self.vor = [], []
        self.vorschlaege = {}
        self._vorschlaege_abgleichen()
        if self._runde:
            self._schritt_ende("neues Projekt")
        self._kameras_einrichten()
        self.zeitleiste.projekt_setzen(p, self.zeitleiste.env)
        self._titel()
        self._geister()
        self.korb.aktualisieren()
        if ergebnisse:
            self._sync_melden(ergebnisse)
        self.vorschau_aktualisieren()

    def _sync_melden(self, ergebnisse):
        p = self.p
        fps = float(p.fps)
        zeilen = [f"{k.name} {Path(t.datei).name}: {w}" for k, t, e in ergebnisse for w in e.warnungen(fps)]
        if len(p.master.teile) > 1:
            zeilen.append("Pultton-Übergänge:")
            for f, luecke, methode in p.master_uebergaenge():
                art = "lückenlos" if abs(luecke) < 0.002 else f"Lücke {luecke:.2f} s" if luecke > 0 \
                    else f"Überlappung {-luecke:.2f} s"
                zeilen.append(f"  bei {zeitcode(f, fps)}: {art} ({UEBERGANG.get(methode, methode)})")
        warnung = any(e.warnungen(fps) for _, _, e in ergebnisse) or \
            any(m == "geschätzt" for *_, m in p.master_uebergaenge())
        if zeilen:
            (QMessageBox.warning if warnung else QMessageBox.information)(
                self, "Sync", ("Bitte prüfen (Sync › Bericht):\n\n" if warnung else "") + "\n".join(zeilen))

    def oeffnen_dialog(self):
        pfad, _ = QFileDialog.getOpenFileName(self, "Projekt öffnen", self.einstellungen.value("zuletzt", ""),
                                              "Konzertschnitt-Projekt (*.json)")
        if pfad:
            self.oeffnen(pfad)

    # ================= Hintergrundaufgaben =================

    def _hintergrund(self, titel, aufgabe, danach=None, art="lesen", zwischen=None, vorbereiten=None):
        """Aufgabe starten – parallel zu anderen, sofern sie nicht aufeinander
        warten müssen (Regeln in aufgaben.py). Wartende starten von selbst."""
        return self.aufgaben.starten(titel, art, aufgabe, danach, zwischen, self._aufgabe_fehler, vorbereiten)

    @property
    def _job(self):
        """Läuft oder wartet noch eine Aufgabe?"""
        return self.aufgaben.aktiv

    def _aufgabe_fehler(self, titel, text):
        self.protokoll(f"{titel}: Fehler – {text}")
        QMessageBox.critical(self, titel, text)

    def _aufgaben_anzeigen(self):
        v = self.aufgaben
        self.korb.aufgaben_zeigen(v.laufend, v.wartend)
        if v.laufend or v.wartend:
            anteil = sum(a.anteil for a in v.laufend) / max(1, len(v.laufend))
            self.status_fortschritt.setValue(int(anteil * 1000))
            text = f"{len(v.laufend)} Aufgabe(n) laufen" + (f", {len(v.wartend)} wartet" if v.wartend else "")
            self.status_fortschritt.setFormat(text if len(v.laufend) != 1 else f"{v.laufend[0].titel} %p%")
            self.status_fortschritt.show()
        else:
            self.status_fortschritt.hide()

    def alles_automatisch(self):
        """Alles im Korb: je Clip der beste sichere Vorschlag wird direkt
        platziert – in Runden, denn Pultton-Teile finden ihren Platz erst über
        schon platzierte Kameras. Jede Platzierung steht im Protokoll und ist
        rückgängig machbar."""
        if not self.p or not self.p.im_korb():
            self.statusBar().showMessage("Der Korb ist leer", 3000)
            return
        n = len(self.p.im_korb())
        if QMessageBox.question(self, "Sichere Treffer platzieren", f"{n} Clip(s) im Korb ohne einzelne "
                                "Nachfrage platzieren?\n\nJe Clip wird der beste sichere Ton-Treffer übernommen, "
                                "unsichere Clips bleiben im Korb. Jede Platzierung steht im "
                                "Protokoll; Strg+Z macht alles auf einmal rückgängig.",
                                QMessageBox.Yes | QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self._auto_vorher = self._zustand()
        self._auto_vorher["_was"] = "Sichere Treffer platziert"
        self.protokoll("Sichere Treffer sofort platzieren …")
        self.passend_einfuegen(alle=True, automatisch=True)

    # ================= Korb: Vorschläge =================

    def protokoll(self, text):
        self.korb.melden(text)
        self.statusBar().showMessage(text, 6000)
        if self.p:
            try:
                with open(sync.cache_ordner(self.p) / "protokoll.txt", "a") as datei:
                    datei.write(f"{text}\n")
            except OSError:
                pass

    @staticmethod
    def _zuordnung(a, b):
        """Gleiche Teile in zwei Projektkopien: id(Teil in b) → Teil in a."""
        paare = list(zip(a.master.teile, b.master.teile))
        for ka, kb in zip(a.kameras, b.kameras):
            paare += list(zip(ka.teile, kb.teile))
        return {id(tb): ta for ta, tb in paare}

    def _teil_finden(self, ident):
        """id → (Teil, Spurindex oder None für Pultton)."""
        if not self.p:
            return None, None
        for t in self.p.master.teile:
            if id(t) == ident:
                return t, None
        for i, k in enumerate(self.p.kameras):
            for t in k.teile:
                if id(t) == ident:
                    return t, i
        return None, None

    def clip_umbenennen(self, t, text):
        """Eigener Name für einen Clip; leer bzw. der Dateiname = wieder ohne eigenen Namen."""
        if not self.p:
            return
        text = text.strip()
        datei = replace(t, titel="").name if hasattr(t, "name") else Path(t.datei).name
        neu = "" if text in ("", datei) else text
        if neu == t.titel:
            self.korb.aktualisieren()                 # nichts geändert (oder ungültig) – alte Anzeige
            return
        alt = self._teil_name(t)
        self._merken(f"{alt} umbenannt")
        t.titel = neu
        self.protokoll(f"Umbenannt: {alt} → {self._teil_name(t)}")
        self.korb.aktualisieren()
        self._geister()
        self._geaendert()

    def _teil_name(self, t):
        return t.name if hasattr(t, "name") else f"Pultton {t.titel or Path(t.datei).name}"

    def passend_einfuegen(self, alle=False, automatisch=False):
        if not self.p:
            return
        p = self.p
        teile = [] if alle else [t for t in self.korb.gewaehlte_teile(gruppen=True) if t.versatz is None]
        teile = teile or [t for _, t in p.im_korb()]
        if not teile:
            self.statusBar().showMessage("Nichts im Korb – zum Neu-Platzieren erst „Zurück in den Korb“", 4000)
            return
        if not automatisch:
            self.protokoll(f"Passend einfügen: suche Plätze für {len(teile)} Clip(s) …")
        self.dock.show()                              # Vorschläge und ihre Knöpfe stehen im Korb
        self.vorschau_aktualisieren()          # Pultton ggf. zuerst schreiben – diese Aufgabe wartet darauf

        def vorbereiten():
            kopie = copy.deepcopy(self.p)
            hin = self._zuordnung(kopie, self.p)
            noch = [t for t in teile if id(t) in hin and t.versatz is None]
            return kopie, self._zuordnung(self.p, kopie), [hin[id(t)] for t in noch]

        def aufgabe(arb):
            kopie, rueck, k_teile = arb.daten
            kams = [t for t in k_teile if not isinstance(t, MasterTeil)]
            mast = [t for t in k_teile if isinstance(t, MasterTeil)]
            erg = {}
            if kams:
                erg.update(sync.vorschlaege(kopie, kams, arb.meldung.emit, arb.fortschritt.emit))
            if mast:
                erg.update(sync.master_vorschlaege(kopie, mast, arb.meldung.emit))
            return kopie, rueck, erg

        def danach(daten):
            kopie, rueck, erg = daten
            if self.p is not p:
                return
            if automatisch:
                self._automatisch_uebernehmen(kopie, rueck, erg)
                return
            if kopie.master.geschrieben != self.p.master.geschrieben and \
                    kopie.master_stand() == self.p.master_stand():
                for feld in ("datei", "dauer", "abtastrate", "dateigroesse", "geschrieben"):
                    setattr(self.p.master, feld, getattr(kopie.master, feld))   # Pultton wurde geschrieben
            fps = float(self.p.fps)
            neue = []
            for ident, liste in erg.items():
                t = rueck[ident]
                if t.versatz is not None:          # inzwischen von Hand platziert
                    continue
                self.vorschlaege[id(t)] = (t, liste, 0)
                neue.append((t, liste))
            if any(liste for _, liste in neue):
                self._merken("Passend einfügen: Vorschläge vorläufig abgelegt")
            for t, liste in neue:
                if liste:
                    e = liste[0]
                    abgelegt = self._vorlaeufig_ablegen(t, liste, 0)
                    self.protokoll(f"Vorschlag {self._teil_name(t)}: {zeitcode(round(e.lage(self.p) * fps), fps)}, "
                                   + ("nahtloser Anschluss an das Nachbarstück derselben Datei"
                                      if getattr(e, "anschluss", False) else f"Güte {e.guete:.1f}")
                                   + (f" (+{len(liste) - 1} weitere Treffer)" if len(liste) > 1 else "")
                                   + (" – liegt vorläufig in der Spur" if abgelegt else " – überlappt, nur angezeigt"))
                else:
                    self.protokoll(f"Kein Treffer für {self._teil_name(t)} – beim Ausrichten von Hand ablegen")
            self._material_geaendert()
            erster = next((v for v in self.vorschlaege.values() if v[1]), None)
            if erster:
                self.springen(round(erster[1][erster[2]].lage(self.p) * fps))
                self.zeitleiste.zeigen(self.zeitleiste.position)
        self._hintergrund("Sichere Treffer platzieren" if automatisch else "Passend einfügen", aufgabe, danach,
                          vorbereiten=vorbereiten)

    def _automatisch_uebernehmen(self, kopie, rueck, erg):
        """Eine Runde „Sichere Treffer platzieren“: beste sichere freie Lage je Clip übernehmen."""
        fps = float(self.p.fps)
        platziert = 0
        for ident, liste in erg.items():
            t = rueck[ident]
            if t.versatz is not None:
                continue
            sicher = [e for e in liste if (isinstance(t, MasterTeil) or sync.verlaesslich(e, fps))
                      and self.p.platz_frei(t, round(e.lage(self.p) * fps))]
            if not sicher:
                continue
            e = sicher[0]
            if getattr(self, "_auto_vorher", None) is not None:      # alle Runden = ein Rückgängig-Schritt
                self.rueck.append(self._auto_vorher)
                self.vor.clear()
                self._auto_vorher = None
            info = ({"methode": "zeitstempel" if getattr(e, "zeitstempel", False) else "kamera",
                     "streuung_ms": round(e.streuung_ms, 3)} if isinstance(t, MasterTeil)
                    else {**e.als_dict(), "methode": "auto"})
            vorn = self.p.platzieren(t, e.lage(self.p), info)
            platziert += 1
            self.protokoll(f"Automatisch platziert: {self._teil_name(t)} bei "
                           f"{zeitcode(round(t.versatz * fps), fps)}, Güte {e.guete:.1f}"
                           + (f" – Projekt rückt {vorn} Bilder nach hinten" if vorn else ""))
            for w in ([] if isinstance(t, MasterTeil) else e.warnungen(fps)):
                self.protokoll(f"  ⚠ {self._teil_name(t)}: {w}")
        if platziert:
            self._material_geaendert()
        rest = self.p.im_korb()
        if platziert and rest:
            self.passend_einfuegen(alle=True, automatisch=True)      # nächste Runde
        else:
            for _, t in rest:
                self.protokoll(f"Kein sicherer Platz: {self._teil_name(t)} – passend einfügen oder von Hand")
            self.protokoll(f"Sichere Treffer platziert: fertig, {len(rest)} Clip(s) bleiben im Korb")

    def _aktionen_zustand(self):
        """Aktionen ausgrauen, die gerade nichts tun würden (auch die Korb-Knöpfe)."""
        p = self.p
        korb = bool(p and p.im_korb())
        self.a_passend.setEnabled(korb)
        self.a_alles_auto.setEnabled(korb)
        self.a_vorschlag_ok.setEnabled(bool(self.vorschlaege))
        self.a_vorschlag_weg.setEnabled(bool(self.vorschlaege))
        self.a_zurueck_korb.setEnabled(self.ausrichten)
        self.a_clip_teilen.setEnabled(self.ausrichten)
        self.a_clip_einmessen.setEnabled(self.ausrichten)
        self.a_clip_ersetzen.setEnabled(self.ausrichten)
        self.a_clip_entfernen.setEnabled(bool(p))
        self.a_drift.setEnabled(bool(p and any(t.versatz is not None for k in p.kameras for t in k.teile)))
        self.a_lieder.setEnabled(bool(p and p.marker))
        self._korb_zustand()

    def _korb_zustand(self):
        """Korb-Aktionen nach Zustand und Auswahl: Text, ausgegraut, und welche
        Knöpfe unter dem Korb überhaupt erscheinen (plus Hinweis)."""
        if not hasattr(self, "korb"):
            return
        p = self.p
        if not p:
            self.korb.knoepfe_zeigen([[self.a_neu, self.a_oeffnen]], "Kein Projekt geöffnet.")
            return
        sel = self.korb.gewaehlte_teile(gruppen=True)
        offen_sel = [t for t in sel if t.versatz is None and id(t) not in self.vorschlaege]
        offen = [t for _, t in p.im_korb() if id(t) not in self.vorschlaege]
        v_sel = [t for t in sel if id(t) in self.vorschlaege]
        n_v = len(v_sel) or len(self.vorschlaege)
        kams = [t for t in sel if not isinstance(t, MasterTeil)]
        # Passend einfügen: gewählte Clips im Korb, sonst alle
        self.a_passend.setEnabled(bool(offen_sel or offen))
        self.a_passend.setIconText(f"Passend einfügen ({len(offen_sel)} gewählt)" if offen_sel
                                   else f"Alle {len(offen)} im Korb passend einfügen" if len(offen) > 1
                                   else "Passend einfügen")
        alle = "" if v_sel else ("alle " if n_v > 1 else "")
        self.a_vorschlag_ok.setIconText(f"✓ {alle.capitalize()}{n_v} übernehmen" if n_v > 1 else "✓ Übernehmen")
        self.a_vorschlag_weg.setIconText(f"✗ {alle.capitalize()}{n_v} verwerfen" if n_v > 1 else "✗ Verwerfen")
        ziele = [self.vorschlaege[id(t)] for t in v_sel] or list(self.vorschlaege.values())
        self.a_vorschlag_weiter.setEnabled(any(len(liste) > 1 for _, liste, _ in ziele))
        self.a_analysieren.setEnabled(bool(kams))
        self.a_analysieren.setIconText(f"Takes suchen ({len(kams)} Clip{'s' if len(kams) > 1 else ''}) …"
                                       if kams else "Material analysieren …")
        zeilen = [[self.a_import]]
        kam_offen = [t for t in (offen_sel or ([] if sel else offen)) if not isinstance(t, MasterTeil)]
        self.a_schrittweise.setEnabled(bool(kam_offen) and not self._runde)
        if offen_sel or (offen and not sel):
            zeilen.append([self.a_passend, self.a_schrittweise] if len(kam_offen) > 1 else [self.a_passend])
        if kams:
            zeilen.append([self.a_analysieren])
        # Hinweis: der nächste sinnvolle Schritt
        if self.vorschlaege:
            hinweis = (f"{len(self.vorschlaege)} Vorschlag/Vorschläge liegen vorläufig in der Spur (grün "
                       "gestrichelt) – ansehen und abspielen wie jeden Clip. Entscheiden am Clip selbst: "
                       "✓ bestätigen, → nächster Treffer, ✗ zurück in den Korb. Rot gestrichelt = überlappt.")
        elif offen_sel:
            hinweis = f"{len(offen_sel)} gewählte Clip(s) im Korb: per Ton passend einfügen oder beim Ausrichten (A) " \
                      "in die Spur ziehen. Rechtsklick: mehr."
        elif sel and all(t.versatz is not None for t in sel):
            hinweis = "Platziert. Doppelklick springt hin. Verschieben, teilen, entfernen: Modus „Material " \
                      "ausrichten“ (A), Spur entsperren – oder Rechtsklick."
        elif offen:
            hinweis = f"{len(offen)} Clip(s) liegen noch im Korb – „Passend einfügen“ sucht per Ton Plätze. " \
                      "Clips wählen, um nur diese einzufügen oder nach Takes zu durchsuchen."
        elif not any(t for k in p.kameras for t in k.teile):
            hinweis = "Noch keine Kameras – „Material hinzufügen“."
        else:
            hinweis = "Alles platziert. Clip wählen für mehr (Rechtsklick)."
        self.korb.knoepfe_zeigen(zeilen, hinweis)

    def korb_menue(self, t, gruppe):
        """Rechtsklick im Korb: Einträge (Text, Funktion), None = Trenner,
        str = ausgegrauter Hinweis. ``t`` None = Spur-Zeile (``gruppe`` = ihre Clips)."""
        p = self.p
        if not p:
            return []
        if t is None:                                 # Pultton-/Kamera-Zeile
            aus = []
            if any(x.versatz is None and id(x) not in self.vorschlaege for x in gruppe):
                aus.append(("Alle Clips dieser Spur aus dem Korb passend einfügen", self.passend_einfuegen))
                if sum(1 for x in gruppe if x.versatz is None and not isinstance(x, MasterTeil)) > 1:
                    aus.append(("Clips dieser Kamera Schritt für Schritt einfügen …", self.schrittweise_einfuegen))
            if any(not isinstance(x, MasterTeil) for x in gruppe):
                aus.append(("Alle Clips dieser Kamera nach Takes durchsuchen …", self.material_analysieren))
            return aus
        aus = []
        kamera = not isinstance(t, MasterTeil)
        umbenennen = ("Umbenennen\tF2", lambda: self.korb.umbenennen(t))
        if id(t) in self.vorschlaege:
            aus += [("Vorschlag zeigen", lambda: self._teil_zeigen(t)), umbenennen,
                    None, "Bestätigen ✓, nächster Treffer →, verwerfen ✗: am Clip in der Zeitleiste"]
            return aus
        if t.versatz is None:
            if kamera:
                aus.append(("Ansehen … (Vorschau, ↑/↓ blättert)", lambda: self.clip_vorschau(t)))
            aus.append(("Passend einfügen (per Ton)", self.passend_einfuegen))
            if kamera:
                aus += [("Takes suchen (Material analysieren) …", self.material_analysieren),
                        ("Im Schnitteditor teilen …", lambda: self.clip_schnitteditor(t))]
            aus += [None, ("Aus dem Projekt entfernen", lambda: self.clip_entfernen())]
        else:
            aus.append(("Zum Clip springen", lambda: self._teil_zeigen(t)))
            if kamera:
                aus.append(("Takes suchen (Material analysieren) …", self.material_analysieren))
            schluessel = self._spur_schluessel(t)
            if self.ausrichten:
                aus.append(None)
                if kamera:
                    aus += [("Neu einmessen (nach Ton)", lambda: self.clip_neu_einmessen(t)),
                            ("Im Schnitteditor teilen …", lambda: self.clip_schnitteditor(t))]
                aus += [("Zurück in den Korb", lambda: (self._clip_gewaehlt(t), self.zurueck_in_korb())),
                        ("Aus dem Projekt entfernen", lambda: self.clip_entfernen(t))]
            else:
                aus += [None, "Neu einmessen, teilen, in den Korb, entfernen: im Modus Material ausrichten (A)"]
        return aus + [None, umbenennen]

    def _geister(self):
        p = self.p
        geister = []
        if p:
            fps = float(p.fps)
            for t, liste, i in self.vorschlaege.values():
                if not liste or t.versatz is not None:   # vorläufig abgelegt: liegt als Clip in der Spur
                    continue
                e = liste[i]
                v = round(e.lage(p) * fps)
                n = t.frames if hasattr(t, "frames") else int(round(t.dauer * fps))
                spur = None if isinstance(t, MasterTeil) else next(
                    i for i, k in enumerate(p.kameras) if any(x is t for x in k.teile))
                frei = p.platz_frei(t, v)
                text = f"{self._teil_name(t)}: Vorschlag {i + 1}/{len(liste)} · Güte {e.guete:.1f}" + \
                    ("" if frei else " · überlappt – Rechtsklick: Platz schaffen oder N")
                geister.append((spur, v, v + n, frei, text, t))
        self.zeitleiste.geister = geister
        self.zeitleiste.vorschlag_lage = {id(t): round(liste[i].lage(p) * float(p.fps))
                                          for t, liste, i in self.vorschlaege.values() if liste} if p else {}
        self.zeitleiste.vorlaeufig = {id(t) for t, _, _ in self.vorschlaege.values() if self._ist_vorlaeufig(t)}
        self.zeitleiste.vorschlag_mehr = {id(t) for t, liste, _ in self.vorschlaege.values() if len(liste) > 1}
        self.zeitleiste.update()
        self._aktionen_zustand()

    def _vorschlag_aktion(self, t, was):
        """Klick/Rechtsklick auf einen Vorschlag in der Spur: nur dieser eine ist gemeint."""
        if id(t) not in self.vorschlaege:
            return
        self.korb.auswaehlen([t])                     # Übernehmen/Verwerfen/N wirken auf die Auswahl
        if was == "waehlen":
            self._clip_gewaehlt(t)                    # orange Ton-Welle über dem Pultton
            self.statusBar().showMessage("Vorschlag gewählt – abspielen und ansehen; Rechtsklick: übernehmen, "
                                         "nächster Treffer, verwerfen", 6000)
        elif was == "zeigen":
            self._teil_zeigen(t)
        elif was == "ok":
            self.vorschlag_uebernehmen()
        elif was == "weiter":
            self.vorschlag_weiter()
        elif was == "weg":
            self.vorschlag_verwerfen()
        elif was == "platz":
            self.platz_schaffen(t)

    def platz_schaffen(self, t):
        """Vorschlag überlappt einen Clip derselben Kamera: die Pause davor war
        zu kurz angesetzt. Nach Rückfrage den tragenden Pultton-Teil samt allem,
        was daran hängt, so weit nach hinten schieben, dass der Clip direkt
        hinter der früheren Aufnahme liegt – dann liegt er vorläufig."""
        p = self.p
        if not p or id(t) not in self.vorschlaege:
            return
        _, liste, i = self.vorschlaege[id(t)]
        if not liste:
            return
        fps = float(p.fps)
        v = round(liste[i].lage(p) * fps)
        erg = p.platz_fuer(t, v)
        if erg is None:
            QMessageBox.information(self, "Platz schaffen",
                                    f"Für {self._teil_name(t)} lässt sich so kein Platz schaffen: Das Hindernis "
                                    "liegt dahinter oder hängt am selben Pultton-Teil. Prüfe den Treffer (N) "
                                    "oder lege von Hand ab.")
            return
        traeger, x = erg
        hinten, kams = p.anhang(traeger)
        name = Path(traeger.datei).name
        if QMessageBox.question(
                self, "Platz schaffen – Pause verlängern",
                f"{self._teil_name(t)} überlappt eine frühere Aufnahme derselben Kamera. Eine Kamera kann nicht "
                f"zweimal gleichzeitig aufnehmen – vermutlich ist die Pause vor „{name}“ zu kurz angesetzt.\n\n"
                f"„{name}“ und alles, was daran hängt ({len(hinten)} Pultton-Teil(e), {len(kams)} Kameraclip(s), "
                f"Schnitte und Marker dahinter), um {zeitcode(x, fps)} nach hinten schieben?\n\n"
                f"Das ist die kleinste Verschiebung: {self._teil_name(t)} liegt danach direkt hinter der früheren "
                "Aufnahme (deren ganze Datei zählt, auch ein gekürzter Rest). Die Pause wird ohnehin "
                "ausgelassen – ihre genaue Länge ist für das Video egal.",
                QMessageBox.Yes | QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self._merken(f"Platz geschafft: „{name}“ um {zeitcode(x, fps)} nach hinten")
        p.pultton_nach_hinten(traeger, x)
        e = copy.copy(liste[i])
        e.versatz, e.ton_versatz = e.versatz + x / fps, e.ton_versatz + x / fps
        liste[i] = e
        abgelegt = self._vorlaeufig_ablegen(t, liste, i)
        self.protokoll(f"Pause verlängert: „{name}“ und {len(kams)} Kameraclip(s) um {zeitcode(x, fps)} nach hinten"
                       + (f" – {self._teil_name(t)} liegt jetzt vorläufig" if abgelegt else ""))
        self._material_geaendert()
        self._teil_zeigen(t)

    # ---------- Vorschau für Clips im Korb ----------

    def clip_vorschau(self, t):
        """Kamera-Clip in einem eigenen Fenster ansehen (mit Ton, ohne
        Schnittwerkzeuge) – um zu entscheiden, ob er sich lohnt. ↑/↓ blättert
        durch die Clips im Korb; das Fenster bleibt offen und folgt."""
        if not self.p or isinstance(t, MasterTeil):
            return
        for pl in self._player():
            pl.pause()
        d = getattr(self, "_vorschau_fenster", None)
        if d is not None and d.isVisible():
            d.clip_setzen(t)
        else:
            d = ClipAnsicht(self.p, t, [], self, nur_ansehen=True, blaettern=self._vorschau_blaettern)
            d.setModal(False)
            d.knopf("Passend einfügen", lambda: self._vorschau_aktion("passend"),
                    "Für diesen Clip per Ton Plätze suchen (vorläufig ablegen)")
            d.knopf("Aus dem Projekt entfernen", lambda: self._vorschau_aktion("entfernen"),
                    "Lohnt sich nicht – raus aus dem Korb (die Datei bleibt; Strg+Z holt ihn zurück)")
            d.finished.connect(lambda _: setattr(self, "_vorschau_fenster", None))
            self._vorschau_fenster = d
            d.show()
        d.raise_()
        d.activateWindow()
        self.korb.auswaehlen([t])

    def _vorschau_liste(self):
        """Kamera-Clips im Korb in der Reihenfolge des Korbs."""
        return [t for k in self.p.kameras for t in sorted(k.teile, key=lambda x: (Path(x.quelle or x.datei).name,
                                                                                   x.beginn))
                if t.versatz is None]

    def _vorschau_blaettern(self, richtung):
        d = getattr(self, "_vorschau_fenster", None)
        liste = self._vorschau_liste()
        if d is None or not liste:
            return
        i = next((n for n, t in enumerate(liste) if t is d.teil), -1)
        j = i + richtung if i >= 0 else 0
        if 0 <= j < len(liste):
            d.clip_setzen(liste[j])
            self.korb.auswaehlen([liste[j]])

    def _vorschau_aktion(self, was):
        d = getattr(self, "_vorschau_fenster", None)
        if d is None:
            return
        t = d.teil
        self.korb.auswaehlen([t])
        if was == "passend":
            if t.versatz is None:
                d.player.pause()
                self.passend_einfuegen()
        elif was == "entfernen":
            liste = self._vorschau_liste()
            i = next((n for n, x in enumerate(liste) if x is t), -1)
            naechster = liste[i + 1] if 0 <= i < len(liste) - 1 else (liste[i - 1] if i > 0 else None)
            if t.versatz is None:                     # genau diesen Clip – nicht, was sonst gewählt ist
                self._merken(f"Aus dem Projekt entfernt: {self._teil_name(t)}")
                self.p.entfernen(t)
                self.vorschlaege.pop(id(t), None)
                self._material_geaendert()
            if naechster is not None:
                d.clip_setzen(naechster)
                self.korb.auswaehlen([naechster])
            else:
                d.close()

    def _vorschlag_ziele(self):
        gewaehlt = [self.vorschlaege[id(t)] for t in self.korb.gewaehlte_teile() if id(t) in self.vorschlaege]
        return gewaehlt or list(self.vorschlaege.values())

    def _alle_bestaetigen(self, was):
        """Ohne Auswahl wirken Übernehmen/Verwerfen auf alle – ab zwei nachfragen."""
        ziele = self._vorschlag_ziele()
        gewaehlt = any(id(t) in self.vorschlaege for t in self.korb.gewaehlte_teile())
        if gewaehlt or len(ziele) < 2:
            return ziele
        if QMessageBox.question(self, "Vorschläge", f"Keine Auswahl im Korb – alle {len(ziele)} Vorschläge {was}?",
                                QMessageBox.Yes | QMessageBox.Cancel) != QMessageBox.Yes:
            return []
        return ziele

    def vorschlag_uebernehmen(self):
        if not self.p or not self.vorschlaege:
            self.statusBar().showMessage("Keine Vorschläge – erst „Passend einfügen“", 3000)
            return
        fps = float(self.p.fps)
        gemerkt = False
        entschieden = []
        for t, liste, i in self._alle_bestaetigen("übernehmen"):
            entschieden.append(t)
            del self.vorschlaege[id(t)]
            if not liste:
                continue
            if not gemerkt:
                self._merken("Vorschläge übernehmen")
                gemerkt = True
            if self._ist_vorlaeufig(t):                # liegt schon – nur bestätigen
                self._info(t).pop("vorlaeufig", None)
                self.protokoll(f"Platziert: {self._teil_name(t)} bei {zeitcode(round(t.versatz * fps), fps)} (bestätigt)")
                continue
            e = liste[i]
            lage = e.lage(self.p)
            if not self.p.platz_frei(t, round(lage * fps)):
                self.protokoll(f"Nicht übernommen: {self._teil_name(t)} überlappt – Vorschlag verworfen")
                continue
            vorn = self.p.platzieren(t, lage, self._sync_info(t, e))
            self.protokoll(f"Platziert: {self._teil_name(t)} bei {zeitcode(round(t.versatz * fps), fps)}"
                           + (f" – Projekt rückt {vorn} Bilder nach hinten" if vorn else ""))
        self._material_geaendert()
        self._schritt_entschieden(entschieden, bestaetigt=True)

    # ---------- vorläufig abgelegte Vorschläge ----------

    @staticmethod
    def _info(t):
        return t.messung if isinstance(t, MasterTeil) else t.sync

    def _ist_vorlaeufig(self, t):
        return t.versatz is not None and bool(self._info(t).get("vorlaeufig"))

    @staticmethod
    def _sync_info(t, e, vorlaeufig=False):
        info = ({"methode": "zeitstempel" if getattr(e, "zeitstempel", False) else "kamera",
                 "streuung_ms": round(e.streuung_ms, 3)} if isinstance(t, MasterTeil)
                else dict(e.alt_sync) if getattr(e, "alt_sync", None) is not None   # bisherige Lage (neu einmessen)
                else {**e.als_dict(), "methode": "auto"})
        if vorlaeufig:
            info["vorlaeufig"] = True
        return info

    def _vorlaeufig_ablegen(self, t, liste, i):
        """Treffer i vorläufig in die Spur legen – dann ist der Clip überall zu
        sehen und abzuspielen, bleibt aber Vorschlag, bis er bestätigt wird.
        Überlappt er, bleibt er im Korb und erscheint nur gestrichelt. True = abgelegt."""
        p = self.p
        if self._ist_vorlaeufig(t):
            p.platzieren(t, None)
        e = liste[i]
        v = round(e.lage(p) * float(p.fps))
        if (isinstance(t, MasterTeil) and v < 0) or not p.platz_frei(t, v):
            return False
        p.platzieren(t, e.lage(p), self._sync_info(t, e, vorlaeufig=True))
        return True

    def _vorschlaege_abgleichen(self):
        """Nach Öffnen/Rückgängig: vorläufig abgelegte Clips (stehen in der
        Projektdatei) wieder als Vorschläge führen; Einträge zu verschwundenen
        Clips fallen weg."""
        p = self.p
        if not p:
            self.vorschlaege = {}
            return
        alle = [t for t in p.master.teile] + [t for k in p.kameras for t in k.teile]
        neu = {}
        for t in alle:
            alt = self.vorschlaege.get(id(t))
            if alt and alt[0] is t:
                neu[id(t)] = alt
            elif self._ist_vorlaeufig(t):
                info = self._info(t)
                e = sync.SyncErgebnis(versatz=t.versatz, ton_versatz=t.versatz, guete=info.get("guete", 0.0),
                                      streuung_ms=info.get("streuung_ms", 0.0), drift_ppm=0.0,
                                      fenster=info.get("fenster", 0), bezug=p.verschoben)
                neu[id(t)] = (t, [e], 0)
        self.vorschlaege = neu

    def vorschlag_weiter(self):
        ziele = [v for v in self._vorschlag_ziele() if len(v[1]) > 1]
        if not ziele:
            self.statusBar().showMessage("Kein weiterer Treffer", 3000)
            return
        t, liste, i = ziele[0]
        i = (i + 1) % len(liste)
        self._merken(f"{self._teil_name(t)}: nächster Treffer")
        self.vorschlaege[id(t)] = (t, liste, i)
        abgelegt = self._vorlaeufig_ablegen(t, liste, i)
        if not abgelegt:
            self.statusBar().showMessage(f"Treffer {i + 1}/{len(liste)} überlappt – nur gestrichelt angezeigt", 5000)
        self._material_geaendert()
        self._teil_zeigen(t)

    def vorschlag_verwerfen(self):
        gemerkt = False
        entschieden = []
        for t, _, _ in self._alle_bestaetigen("verwerfen"):
            entschieden.append(t)
            del self.vorschlaege[id(t)]
            if self._ist_vorlaeufig(t):                # vorläufig abgelegt → zurück in den Korb
                if not gemerkt:
                    self._merken("Vorschläge verwerfen")
                    gemerkt = True
                self.p.platzieren(t, None)
                self._info(t).pop("vorlaeufig", None)
            self.protokoll(f"Vorschlag verworfen: {self._teil_name(t)} – liegt im Korb")
        self._material_geaendert()
        self._schritt_entschieden(entschieden, bestaetigt=False)

    # ---------- Schritt für Schritt einfügen ----------

    def schrittweise_einfuegen(self):
        """Kamera-Clips im Korb einzeln einfügen: Immer nur der sicherste Treffer
        kommt vorläufig in die Spur. Nach ✓ oder ✗ wird für den Rest neu
        gesucht – jetzt mit dem engeren Rahmen, den die bestätigten Clips
        derselben Kamera vorgeben. Pultton und Kameraton bleiben dafür
        dekodiert im Speicher, bis die Runde endet."""
        if not self.p:
            return
        teile = [t for t in self.korb.gewaehlte_teile(gruppen=True)
                 if t.versatz is None and not isinstance(t, MasterTeil)]
        teile = teile or [t for k, t in self.p.im_korb() if k is not None]
        if not teile:
            self.statusBar().showMessage("Schritt für Schritt: keine Kamera-Clips im Korb", 4000)
            return
        self._runde = {"offen": teile, "aus": set(), "aktuell": None, "fertig": 0, "cache": {}}
        self.dock.show()
        self.protokoll(f"Schritt für Schritt einfügen: {len(teile)} Clip(s) – der sicherste zuerst")
        self._modus_anzeigen()
        self._schritt_suchen()

    def _schritt_suchen(self):
        st = self._runde
        if not st or not self.p:
            return
        p = self.p
        alle = {id(t) for k in p.kameras for t in k.teile}
        offen = [t for t in st["offen"] if id(t) in alle and t.versatz is None and id(t) not in st["aus"]]
        if not offen:
            self._schritt_ende("alle Clips entschieden")
            return

        def vorbereiten():
            kopie = copy.deepcopy(self.p)
            hin = self._zuordnung(kopie, self.p)
            return kopie, self._zuordnung(self.p, kopie), [hin[id(t)] for t in offen if id(t) in hin]

        def aufgabe(arb):
            kopie, rueck, k_teile = arb.daten
            cache = st["cache"]
            if sync.master_noetig(kopie):
                sync.master_schreiben(kopie, arb.meldung.emit)
            stand = (kopie.master_stand(), kopie.master.datei)
            if cache.get("stand") != stand:
                arb.meldung.emit("Pultton dekodieren (einmal für die ganze Runde) …")
                cache["master"], cache["stand"] = sync.MasterTon(kopie.datei(kopie.master.datei)), stand
            lager = cache.setdefault("lager", sync.TonLager(kopie))
            lager.p = kopie
            erg = sync.vorschlaege(kopie, k_teile, arb.meldung.emit, arb.fortschritt.emit,
                                   master=cache["master"], lager=lager)
            return kopie, rueck, erg

        def danach(daten):
            kopie, rueck, erg = daten
            if self.p is not p or self._runde is not st:
                return
            if kopie.master.geschrieben != p.master.geschrieben and kopie.master_stand() == p.master_stand():
                for feld in ("datei", "dauer", "abtastrate", "dateigroesse", "geschrieben"):
                    setattr(p.master, feld, getattr(kopie.master, feld))
            fps = float(p.fps)
            wahl = []
            for ident, liste in erg.items():
                t = rueck.get(ident)
                if t is None or t.versatz is not None:
                    continue
                frei = [e for e in liste if p.platz_frei(t, round(e.lage(p) * fps))]
                if frei:
                    e = frei[0]
                    wahl.append(((sync.verlaesslich(e, fps), getattr(e, "anschluss", False), e.guete), t, frei))
            if not wahl:
                self._schritt_ende("für die übrigen Clips findet sich kein freier Platz mehr")
                return
            wahl.sort(key=lambda w: w[0], reverse=True)
            _, t, liste = wahl[0]
            self._merken(f"Schritt für Schritt: {self._teil_name(t)} vorläufig abgelegt")
            self.vorschlaege[id(t)] = (t, liste, 0)
            self._vorlaeufig_ablegen(t, liste, 0)
            st["aktuell"] = t
            e = liste[0]
            self.protokoll(f"Schritt für Schritt: {self._teil_name(t)} bei {zeitcode(round(t.versatz * fps), fps)} – "
                           + ("nahtloser Anschluss" if getattr(e, "anschluss", False) else f"Güte {e.guete:.1f}")
                           + (", sicher" if sync.verlaesslich(e, fps) else ", unsicher – bitte genau ansehen")
                           + f" · noch {len(wahl) - 1} weitere mit Treffer")
            self._material_geaendert()
            self.korb.auswaehlen([t])
            self._teil_zeigen(t)
            self._modus_anzeigen()
        self._modus_anzeigen()
        self._hintergrund("Schritt für Schritt", aufgabe, danach, vorbereiten=vorbereiten)

    def _schritt_entschieden(self, teile, bestaetigt):
        """✓/✗ beim gerade vorgeschlagenen Clip → nächster Schritt."""
        st = self._runde
        if not st or st.get("aktuell") is None or not any(t is st["aktuell"] for t in teile):
            return
        if bestaetigt:
            st["fertig"] += 1
        else:
            st["aus"].add(id(st["aktuell"]))
        st["aktuell"] = None
        QTimer.singleShot(0, self._schritt_suchen)

    def _schritt_ende(self, grund):
        st = self._runde
        if not st:
            return
        self._runde = None                          # gibt den dekodierten Ton frei
        rest = sum(1 for t in st["offen"] if t.versatz is None)
        self.protokoll(f"Schritt für Schritt beendet ({grund}): {st['fertig']} bestätigt, {len(st['aus'])} verworfen, "
                       f"{rest} liegen im Korb")
        self._modus_anzeigen()

    def _teil_zeigen(self, t):
        """Doppelklick im Korb: zum Vorschlag bzw. zum platzierten Clip springen."""
        fps = float(self.p.fps)
        v = self.vorschlaege.get(id(t))
        if v and v[1]:
            ziel = round(v[1][v[2]].lage(self.p) * fps)
        elif t.versatz is not None:
            ziel = round(t.versatz * fps)
        elif not isinstance(t, MasterTeil):
            self.clip_vorschau(t)                     # liegt im Korb: ansehen, ob er sich lohnt
            return
        else:
            self.statusBar().showMessage("Liegt im Korb – „Passend einfügen“ oder beim Ausrichten ablegen", 4000)
            return
        self.springen(max(0, ziel))
        self.zeitleiste.zeigen(self.zeitleiste.position)
        self._clip_gewaehlt(t)

    def _material_geaendert(self):
        """Nach Platzieren/Verschieben: Anzeige erneuern. Die Vorschau ist nur
        eine neue Schnittliste – sofort. Muss der Pultton neu geschrieben
        werden, passiert das beim Ausrichten erst am Ende."""
        self._geister()
        self.korb.aktualisieren()
        self._geaendert()
        if self.ausrichten and sync.master_noetig(self.p):
            self._vorschau_veraltet = True
        else:
            self.vorschau_aktualisieren()

    # ================= Material analysieren =================

    def material_analysieren(self):
        """Gewählte Kameradateien untersuchen (liest nur) und die Vorschläge
        im Bericht zum Ankreuzen zeigen."""
        if not self.p:
            return
        teile = [t for t in self.korb.gewaehlte_teile(gruppen=True) if not isinstance(t, MasterTeil)]
        if not teile:
            self.statusBar().showMessage("Material analysieren: erst im Korb Dateien oder eine Kamera auswählen", 5000)
            return
        p = self.p
        self.protokoll(f"Material analysieren: {len(teile)} Datei(en) …")
        self.vorschau_aktualisieren()

        def vorbereiten():
            kopie = copy.deepcopy(self.p)
            hin = self._zuordnung(kopie, self.p)
            paare = [(kopie.spur_von(hin[id(t)]), hin[id(t)]) for t in teile if id(t) in hin]
            paare.sort(key=lambda kt: (kopie.kameras.index(kt[0]), Path(kt[1].quelle or kt[1].datei).name,
                                       kt[1].beginn))
            return kopie, paare, self._zuordnung(self.p, kopie)

        def aufgabe(arb):
            kopie, paare, rueck = arb.daten
            return rueck, analyse.analysieren(kopie, paare, meldung=arb.meldung.emit, fortschritt=arb.fortschritt.emit)

        def danach(erg):
            rueck, berichte = erg
            if self.p is not p:
                return
            berichte = [b for b in berichte if any(t is rueck[id(b.teil)] for k in self.p.kameras for t in k.teile)]
            for b in berichte:                           # zurück auf die Originale
                b.teil = rueck[id(b.teil)]
                b.kamera = self.p.spur_von(b.teil)
                self.protokoll(f"Analyse {b.kamera.name} · {b.teil.name}: {b.zusammenfassung}"
                               + (f"; {b.anschluss}" if b.anschluss else ""))
            d = AnalyseDialog(self.p, berichte, self)
            if d.exec() == QDialog.Accepted:
                self._analyse_anwenden(*d.ergebnis())
        self._hintergrund("Material analysieren", aufgabe, danach, vorbereiten=vorbereiten)

    def _analyse_anwenden(self, zusammen, teilen):
        """Teilen geht sofort (nur Verwaltung), Zusammenfügen kopiert Dateien
        im Hintergrund und wird danach in den aktuellen Stand eingetragen."""
        if not zusammen and not teilen:
            return
        p = self.p
        if not zusammen:
            self._teilen_eintragen(teilen, {})
            return

        def vorbereiten():
            kopie = copy.deepcopy(self.p)
            hin = self._zuordnung(kopie, self.p)
            return kopie, [(k, teile, kopie.kamera(k.name), [hin[id(t)] for t in teile])
                           for k, teile in zusammen if all(id(t) in hin for t in teile)]

        def aufgabe(arb):
            kopie, auftraege = arb.daten
            return [(k, teile, analyse.zusammenfuegen(kopie, kk, k_teile, meldung=arb.meldung.emit))
                    for k, teile, kk, k_teile in auftraege]

        def danach(ergebnisse):
            if self.p is not p:
                return
            self._merken()
            ersetzt = {}
            for k, teile, neu in ergebnisse:
                if not all(any(t is x for x in k.teile) for t in teile):
                    self.protokoll(f"Nicht zusammengefügt ({k.name}): Teile haben sich inzwischen geändert")
                    continue
                neu.versatz = teile[0].versatz
                i = next(i for i, x in enumerate(k.teile) if x is teile[0])
                k.teile = [x for x in k.teile if not any(x is t for t in teile)]
                k.teile.insert(i, neu)
                for t in teile:
                    ersetzt[id(t)] = neu
                self.protokoll(f"Zusammengefügt ({k.name}): {' + '.join(t.name for t in teile)} → {neu.name}")
            self._teilen_eintragen(teilen, ersetzt, gemerkt=True)
        self._hintergrund("Analyse anwenden", aufgabe, danach, vorbereiten=vorbereiten)

    def _teilen_eintragen(self, teilen, ersetzt, gemerkt=False):
        for k, t, frames in teilen.values():
            t = ersetzt.get(id(t), t)          # gerade zusammengefügt – Schnitte gelten ab der ersten Datei
            if not any(t is x for x in k.teile):
                continue
            if not gemerkt:
                self._merken("Analyse anwenden")
                gemerkt = True
            stuecke = analyse.teilen(self.p, k, t, frames)
            self.protokoll(f"Geteilt ({k.name}): {t.name} → {len(stuecke)} Teil-Clips")
        self._material_geaendert()

    # ================= Pultton-Drift =================

    def drift_pruefen(self):
        if not self.p:
            return
        if not any(t.versatz is not None for k in self.p.kameras for t in k.teile):
            self.statusBar().showMessage("Pultton-Drift: erst Kameraclips platzieren", 5000)
            return
        self.protokoll("Pultton-Drift prüfen …")
        self.vorschau_aktualisieren()

        def aufgabe(arb):
            return sync.drift_messen(arb.daten, meldung=arb.meldung.emit, fortschritt=arb.fortschritt.emit)

        def danach(erg):
            zeilen, gemeinsam, spanne = erg
            for z in zeilen:
                self.protokoll(f"Drift {z.kamera} · {z.teil}: " + ("nicht messbar" if z.ppm is None else
                               f"{z.ppm:+.0f} ppm (Rest {z.rest_ms:.1f} ms, {z.fenster} Fenster)"))
            d = DriftDialog(zeilen, gemeinsam, spanne, self)
            if d.exec() == QDialog.Accepted and gemeinsam is not None:
                self._tempo_angleichen(gemeinsam)
        self._hintergrund("Pultton-Drift prüfen", aufgabe, danach, vorbereiten=lambda: copy.deepcopy(self.p))

    def _tempo_angleichen(self, ppm):
        """Skaliert alle Positionen – läuft deshalb allein (Art „aendern“).
        Was währenddessen bearbeitet wird, ginge verloren; das Protokoll warnt."""
        stand = {}

        def vorbereiten():
            stand["vorher"], stand["zaehler"] = self._zustand(), self._aenderungen
            for pl in self._player():
                pl.pause()
            return copy.deepcopy(self.p)

        def aufgabe(arb):
            return arb.daten, sync.tempo_angleichen(arb.daten, ppm * 1e-6, meldung=arb.meldung.emit)

        def danach(erg):
            kopie, zeilen = erg
            if self._aenderungen != stand["zaehler"]:
                self.protokoll("⚠ Während des Angleichens gemachte Änderungen sind überschrieben – "
                               "Strg+Z holt den Stand vor dem Angleichen zurück")
            self._projekt_uebernehmen(kopie, [], stand["vorher"])
            for z in zeilen:
                self.protokoll(z.strip())
        self.protokoll("Pultton angleichen – bitte währenddessen nicht schneiden")
        self._hintergrund("Pultton angleichen", aufgabe, danach, art="aendern", vorbereiten=vorbereiten)

    # ================= Material ausrichten =================

    def ausrichten_setzen(self, an):
        """Werkzeug Schieben (Material ausrichten) an bzw. zurück zur Auswahl."""
        if bool(an) != (self.werkzeug in ("schieben", "lasso")):
            self.werkzeug_setzen("schieben" if an else "auswahl")

    def _ausrichten(self, an):
        an = bool(an and self.p)
        if an == self.ausrichten:
            return
        self.ausrichten = an
        z = self.zeitleiste
        z.ausrichten = an
        z.clips_abwaehlen()
        self.protokoll("Material ausrichten: an – Clips lassen sich jetzt verschieben"
                       if an else "Material ausrichten: aus – alle Spuren gesperrt")
        self._aktionen_zustand()
        if not an and self._vorschau_veraltet:
            self.vorschau_aktualisieren()
        self._modus_anzeigen()

    def _spur_schluessel(self, t):
        k = self.p.spur_von(t)
        return "Master" if k is None else k.name

    def _clip_gewaehlt(self, t):
        z = self.zeitleiste
        z.gewaehlter_clip = t
        z.clip_env = (t, self._env_cache.get(id(t))) if hasattr(self, "_env_cache") and id(t) in self._env_cache \
            else None
        z.update()
        if not hasattr(self, "_env_cache"):
            self._env_cache = {}
        if id(t) not in self._env_cache:
            p = self.p
            def rechnen():
                env = sync.teil_huellkurve(p, t)
                try:
                    self._huellkurveFertig.emit(t, env)
                except RuntimeError:                 # Fenster schon geschlossen
                    pass
            threading.Thread(target=rechnen, daemon=True).start()

    def _pultton_env_anfordern(self, t):
        """Zeitleiste braucht die Wellenform eines Pultton-Clips: einmal je Datei im Hintergrund."""
        if not self.p or t.datei in self._env_laeuft:
            return
        self._env_laeuft.add(t.datei)
        p, datei = self.p, t.datei

        def rechnen():
            try:
                env = sync.teil_huellkurve(p, t)
            except Exception:                          # noqa: BLE001 – Datei fehlt o. ä.: keine Welle
                env = None
            try:
                self._masterEnvFertig.emit(datei, env)
            except RuntimeError:                       # Fenster schon geschlossen
                pass
        threading.Thread(target=rechnen, daemon=True).start()

    def _pultton_env_da(self, datei, env):
        if env is not None:
            self.zeitleiste.teil_envs[datei] = env
        self.zeitleiste.update()

    def _huellkurve_da(self, t, env):
        self._env_cache[id(t)] = env
        if self.zeitleiste.gewaehlter_clip is t:
            self.zeitleiste.clip_env = (t, env)
            self.zeitleiste.update()

    def _clip_verschoben(self, t, v, aus_korb=False):
        """Clip von Hand verschoben bzw. aus dem Korb abgelegt (Start v in Frames).
        Wer ihn vor den Anfang zieht, schiebt das ganze Projekt nach hinten."""
        p = self.p
        fps = float(p.fps)
        alt = None if t.versatz is None else round(t.versatz * fps)
        vorziehen = v < 0 and (alt is None or v < alt)
        if not p.platz_frei(t, v):
            self.statusBar().showMessage("Dort liegt in dieser Spur schon etwas", 4000)
            return
        self._merken()
        info = {"methode": "manuell"}
        vorn = p.platzieren(t, v / fps, info, vorziehen=vorziehen)
        self.vorschlaege.pop(id(t), None)
        name = self._teil_name(t)
        if aus_korb:
            self.protokoll(f"Von Hand abgelegt: {name} bei {zeitcode(max(0, round(t.versatz * fps)), fps)}"
                           + (f" – Projekt rückt {vorn} Bilder nach hinten" if vorn else ""))
        else:
            d = v - alt
            self.protokoll(f"Von Hand verschoben: {name} um {d:+d} Bilder ({d / fps * 1000:+.0f} ms)"
                           + (f" – vor den Anfang, Projekt rückt {vorn} Bilder nach hinten" if vorn else ""))
        self._clip_gewaehlt(t)
        self._material_geaendert()

    def zurueck_in_korb(self):
        if not self.p:
            return
        if not self.ausrichten:
            self.statusBar().showMessage("Nur im Modus „Material ausrichten“", 4000)
            return
        ziele = [t for t in (self.zeitleiste.markierte() + self.korb.gewaehlte_teile())
                 if t is not None and t.versatz is not None]
        ziele = list({id(t): t for t in ziele}.values())
        gesperrt = [t for t in ziele if self._spur_schluessel(t) not in self.zeitleiste.entsperrt]
        ziele = [t for t in ziele if not any(t is g for g in gesperrt)]
        if gesperrt:
            self.statusBar().showMessage("Nur im Modus „Material ausrichten“ (A)", 4000)
        if not ziele:
            return
        self._merken()
        for t in ziele:
            self.p.platzieren(t, None)
            self._info(t).pop("vorlaeufig", None)
            self.vorschlaege.pop(id(t), None)
            self.protokoll(f"Zurück in den Korb: {self._teil_name(t)}")
        self.zeitleiste.clips_abwaehlen()
        self._material_geaendert()

    # ================= Clips bearbeiten (Material ausrichten) =================

    def _clip_pruefen(self, t, was):
        """Clip (sonst der gewählte), nur beim Ausrichten – sonst Hinweis und None."""
        if not self.p:
            return None
        if not self.ausrichten:
            self.statusBar().showMessage(f"{was}: nur im Modus „Material ausrichten“ (A)", 5000)
            return None
        t = t or self.zeitleiste.gewaehlter_clip
        if t is None or t.versatz is None:
            self.statusBar().showMessage(f"{was}: erst einen Clip in der Zeitleiste anklicken", 5000)
            return None
        if self._spur_schluessel(t) not in self.zeitleiste.entsperrt:
            self.statusBar().showMessage(f"{was}: nur im Modus „Material ausrichten“ (A)", 6000)
            return None
        return t

    def _gruppe_verschoben(self, teile, d):
        """Mehrere markierte Clips gemeinsam verschieben (nur beim Ausrichten)."""
        z = self.zeitleiste
        gesperrt = {self._spur_schluessel(t) for t in teile} - z.entsperrt
        if gesperrt:
            self.statusBar().showMessage("Nur im Modus „Material ausrichten“ (A)", 5000)
            return
        self._merken()
        d = self.p.gruppe_verschieben(teile, d)
        if not d:
            self.rueck.pop()
            self.statusBar().showMessage("Weiter geht es nicht – ein Nachbar oder der Anfang liegt im Weg", 4000)
            return
        fps = self._fps()
        self.rueck[-1]["_was"] = f"{len(teile)} Clips gemeinsam verschoben"
        self.protokoll(f"Von Hand verschoben: {len(teile)} Clips gemeinsam um {d:+d} Bilder ({d / fps * 1000:+.0f} ms)")
        self._material_geaendert()

    def _clip_aktion(self, t, was):
        {"teilen": self.clip_teilen, "korb": lambda t: self.zurueck_in_korb(),
         "entfernen": lambda t: self.clip_entfernen(t), "ersetzen": self.clip_ersetzen,
         "schnitteditor": self.clip_schnitteditor, "einmessen": self.clip_neu_einmessen}[was](t)

    def clip_neu_einmessen(self, t=None):
        """Kamera-Clips (gewählt bzw. markiert) per Ton nahe ihrer jetzigen Lage
        neu einmessen. Nur beim Ausrichten. Das Ergebnis ist ein Vorschlag: Der
        Clip liegt vorläufig an der gemessenen Stelle, bis er bestätigt wird
        (✓); → zeigt die bisherige Lage, ✗ legt ihn in den Korb. Strg+Z macht
        alles in einem Schritt rückgängig."""
        if t is not None:
            ziele = [t]
        else:
            ziele = self.zeitleiste.markierte()
        ziele = [x for x in ziele if self._clip_pruefen(x, "Neu einmessen") and not isinstance(x, MasterTeil)]
        if not ziele:
            if t is not None and isinstance(t, MasterTeil):
                self.statusBar().showMessage("Neu einmessen geht nur für Kamera-Clips – der Pultton ist der Bezug", 5000)
            return
        p = self.p
        self.protokoll(f"Neu einmessen: {', '.join(self._teil_name(x) for x in ziele)} …")

        def vorbereiten():
            kopie = copy.deepcopy(self.p)
            hin = self._zuordnung(kopie, self.p)
            return kopie, [(x, hin[id(x)]) for x in ziele if id(x) in hin]

        def aufgabe(arb):
            kopie, paare = arb.daten
            if sync.master_noetig(kopie):
                sync.master_schreiben(kopie, arb.meldung.emit)
            master = sync.MasterTon(kopie.datei(kopie.master.datei))
            lager = sync.TonLager(kopie)
            fps = float(kopie.fps)
            aus = []
            for n, (orig, k) in enumerate(paare):
                arb.meldung.emit(f"Neu einmessen: {self._teil_name(k)} …")
                e = sync.neu_einmessen(master, lager.ton(k), k.versatz, fps, spanne=3.0)
                if e is not None:
                    e.bezug = kopie.verschoben            # Lage gilt für diesen Stand des Projekts
                aus.append((orig, k.versatz, e))
                arb.fortschritt.emit((n + 1) / len(paare))
            return aus

        def danach(ergebnisse):
            if self.p is not p:
                return
            fps = float(p.fps)
            gemerkt = False
            for t, gemessen_bei, e in ergebnisse:
                name = self._teil_name(t)
                if t.versatz is None or abs(t.versatz - gemessen_bei) > 1e-9:
                    self.protokoll(f"Neu einmessen: {name} wurde inzwischen bewegt – nichts geändert")
                    continue
                if e is None:
                    self.protokoll(f"Neu einmessen: {name} – kein verlässlicher Treffer in ±3 s, bleibt liegen")
                    continue
                neu = e.lage(p)
                d = round(neu * fps) - round(t.versatz * fps)
                if d and not p.platz_frei(t, round(neu * fps)):
                    self.protokoll(f"Neu einmessen: {name} – gemessene Lage überlappt einen Nachbarn, bleibt liegen")
                    continue
                if not gemerkt:
                    self._merken("Neu eingemessen")
                    gemerkt = True
                alt = t.versatz
                liste = [e]
                if d:                                 # → zeigt die bisherige Lage
                    bisher = copy.copy(e)
                    bisher.versatz, bisher.ton_versatz = alt, e.ton_versatz + alt - neu
                    bisher.bezug = p.verschoben
                    bisher.bisher = True
                    bisher.alt_sync = {k: v for k, v in t.sync.items() if k != "vorlaeufig"}
                    liste.append(bisher)
                self.vorschlaege[id(t)] = (t, liste, 0)
                self._vorlaeufig_ablegen(t, liste, 0)
                self.protokoll(f"Neu eingemessen: {name} " +
                               (f"um {(neu - alt) * 1000:+.0f} ms ({d:+d} Bilder)" if d else
                                f"liegt schon richtig ({(neu - alt) * 1000:+.0f} ms)") +
                               f", Lage ±{e.unsicher_ms:.0f} ms, {e.fenster} Fenster"
                               + (f", {e.ausreisser} Ausreißer verworfen" if e.ausreisser else "")
                               + " – Vorschlag: ✓ bestätigen" + (", → bisherige Lage" if d else "")
                               + ", ✗ in den Korb")
            self._material_geaendert()
        self._hintergrund("Neu einmessen", aufgabe, danach, vorbereiten=vorbereiten)

    def clip_schnitteditor(self, t=None):
        """Platzierten Kamera-Clip im Schnitteditor (Clip ansehen) teilen – ohne
        Analyse. Die Teil-Clips behalten ihre Lage; danach nur den hinteren
        Teil neu ausrichten."""
        if t is None or t.versatz is not None:        # platziert: nur beim Ausrichten, Spur entsperrt
            t = self._clip_pruefen(t, "Schnitteditor")
        if not t:
            return
        if isinstance(t, MasterTeil):
            self.statusBar().showMessage("Schnitteditor: nur für Kamera-Clips – den Pultton mit S teilen", 5000)
            return
        self.programm.pause()
        d = ClipAnsicht(self.p, t, [], self)
        if d.exec() != QDialog.Accepted or not d.schnitte:
            return
        k = self.p.spur_von(t)
        if k is None or not any(x is t for x in k.teile):
            return
        name = self._teil_name(t)
        self._merken(f"{name} im Schnitteditor geteilt")
        stuecke = analyse.teilen(self.p, k, t, d.schnitte)
        self.protokoll(f"Geteilt ({k.name}): {name} → {len(stuecke)} Teil-Clips, Lage bleibt")
        self._clip_gewaehlt(stuecke[-1])
        self._material_geaendert()

    def _clip_getrimmt(self, t, seite, rand):
        """Clip-Rand gezogen: kürzen/verlängern, das Bild bleibt synchron."""
        if not self._clip_pruefen(t, "Kürzen/Verlängern"):
            return
        fps = self._fps()
        name = self._teil_name(t)
        self._merken()
        d = self.p.trimmen(t, seite, rand)
        if not d:
            self.rueck.pop()
            return
        kuerzer = (d > 0) == (seite == "anfang")
        self.protokoll(f"{name}: {'Anfang' if seite == 'anfang' else 'Ende'} um {abs(d)} Bilder "
                       f"({abs(d) / fps:.2f} s) {'gekürzt' if kuerzer else 'verlängert'}")
        self.rueck[-1]["_was"] = f"{name} {'gekürzt' if kuerzer else 'verlängert'}"
        self._clip_gewaehlt(t)
        self._material_geaendert()

    def clip_teilen(self, t=None):
        t = self._clip_pruefen(t, "Teilen")
        if not t:
            return
        f = self._jetzt()
        v, n = self.p._lage(t)
        if not v < f < v + n:
            self.statusBar().showMessage("Teilen: den Abspielkopf (im Zeitlineal) auf die Stelle im Clip setzen, "
                                         "an der geteilt werden soll", 6000)
            return
        name = self._teil_name(t)
        self._merken(f"{name} geteilt bei {zeitcode(f, self._fps())}")
        self.p.teilen(t, f)
        self._clip_gewaehlt(t)
        self._material_geaendert()

    def clip_entfernen(self, t=None):
        """Clip ganz aus dem Projekt nehmen: der gewählte Clip der Zeitleiste
        (beim Ausrichten) oder die im Korb gewählten Dateien.
        Die Dateien bleiben auf der Platte; Rückgängig holt sie zurück."""
        if not self.p:
            return
        markiert = self.zeitleiste.markierte()
        if t is None and len(markiert) > 1 and self.ausrichten and not self.korb.hat_fokus():
            ziele = [x for x in markiert if self._clip_pruefen(x, "Entfernen")]
            if len(ziele) < len(markiert):
                return                                # eine Spur ist gesperrt – Hinweis steht schon da
        elif t is not None or (self.ausrichten and self.zeitleiste.gewaehlter_clip is not None
                               and not self.korb.hat_fokus()):
            t = self._clip_pruefen(t, "Entfernen")
            ziele = [t] if t else []
        else:
            ziele = [x for x in self.korb.gewaehlte_teile() if x.versatz is None]
            if not ziele:
                self.statusBar().showMessage("Entfernen: einen Clip in der Zeitleiste (beim Ausrichten) "
                                             "oder Dateien im Korb wählen", 6000)
                return
        if not ziele:
            return
        namen = ", ".join(self._teil_name(x) for x in ziele)
        self._merken(f"Aus dem Projekt entfernt: {namen}")
        for x in ziele:
            self.p.entfernen(x)
            self.vorschlaege.pop(id(x), None)
        self.zeitleiste.clips_abwaehlen()
        self._material_geaendert()

    def clip_ersetzen(self, t=None):
        """Gewählten Clip durch eine andere Datei ersetzen (z. B. extern
        reparierter Pultton): die neue Datei beginnt dort, wo die alte begann."""
        alt = self._clip_pruefen(t, "Ersetzen")
        if not alt:
            return
        p = self.p
        spur = p.spur_von(alt)
        ordner = str(p.datei(alt.datei).parent)
        filter_ = "Ton (*.wav *.flac *.mp3 *.m4a *.aif *.aiff);;Alle (*)" if spur is None else \
            "Video (*.mts *.MTS *.m2ts *.ts *.mp4 *.MP4 *.mov *.MOV *.mkv);;Alle (*)"
        datei, _ = QFileDialog.getOpenFileName(self, f"{self._teil_name(alt)} ersetzen durch …", ordner, filter_)
        if not datei:
            return
        pfad = Path(datei).resolve()
        liste = p.master.teile if spur is None else spur.teile
        vorhanden = next((x for x in liste if p.datei(getattr(x, "quelle", "") or x.datei) == pfad), None)
        if vorhanden is not None:
            if vorhanden.versatz is not None:
                QMessageBox.warning(self, "Ersetzen", f"{pfad.name} liegt schon in der Zeitleiste.")
                return
            self._ersetzen_ausfuehren(alt, vorhanden)
            return
        self.protokoll(f"Ersetzen: {pfad.name} wird untersucht …")

        def aufgabe(arb):
            if spur is None:
                return arb.daten.material_hinzufuegen([pfad], meldung=arb.meldung.emit)
            return arb.daten.material_hinzufuegen((), {spur.name: [pfad]}, meldung=arb.meldung.emit)

        def danach(neue):
            if self.p is not p or not neue:
                return
            self._import_eintragen(neue)
            neu = next((x for x in liste if p.datei(getattr(x, "quelle", "") or x.datei) == pfad), None)
            if neu is not None and alt in liste:
                self._ersetzen_ausfuehren(alt, neu)
        self._hintergrund("Ersetzen", aufgabe, danach, vorbereiten=lambda: copy.deepcopy(self.p))

    def _ersetzen_ausfuehren(self, alt, neu):
        name_alt, name_neu = self._teil_name(alt), self._teil_name(neu)
        self._merken()
        try:
            self.p.ersetzen(alt, neu)
        except ValueError as e:
            self.rueck.pop()
            QMessageBox.warning(self, "Ersetzen", f"{name_alt} → {name_neu}:\n{e}\n\n"
                                f"{name_neu} liegt jetzt im Korb.")
            self._material_geaendert()
            return
        self.rueck[-1]["_was"] = f"{name_alt} ersetzt durch {name_neu}"
        self.protokoll(f"Ersetzt: {name_alt} → {name_neu} (gleicher Anfang)")
        self._clip_gewaehlt(neu)
        self._material_geaendert()

    def _clip_ruecken(self, n):
        """←/→ beim Ausrichten: gewählten Clip bzw. alle markierten bildweise verschieben."""
        markiert = self.zeitleiste.markierte()
        if len(markiert) > 1:
            self._gruppe_verschoben(markiert, n)
            return True
        t = self.zeitleiste.gewaehlter_clip
        if t is None or t.versatz is None or self._spur_schluessel(t) not in self.zeitleiste.entsperrt:
            return False
        v = round(t.versatz * float(self.p.fps))
        links, rechts = self.p.spielraum(t)
        ziel = v + n
        if links is not None:
            ziel = max(ziel, links)
        if rechts is not None:
            ziel = min(ziel, rechts)
        if ziel == v:
            self.statusBar().showMessage("Weiter geht es nicht – der Nachbar liegt im Weg", 3000)
        else:
            self._clip_verschoben(t, ziel)
        return True

    def proxy_erzeugen(self, neu=False):
        """Vorschau-Proxies (neu) erzeugen – normalerweise nicht nötig, sie
        entstehen einmal je Datei."""
        if not self.p:
            return
        if neu:
            for d in proxy.dateien(self.p):
                proxy.clip_pfad(self.p, d).unlink(missing_ok=True)
            self.protokoll("Vorschau-Proxies werden neu erzeugt")
        self.vorschau_aktualisieren()

    def kdenlive_export(self, roh=False):
        if not self.p:
            return
        if not self._vor_export_pruefen("Kdenlive-Export"):
            return
        vorschlag = str(self.p.basis / ("Rohspuren.kdenlive" if roh else "Schnitt.kdenlive"))
        pfad, _ = QFileDialog.getSaveFileName(self, "Kdenlive-Export", vorschlag, "Kdenlive (*.kdenlive)")
        if not pfad:
            return
        self._hintergrund("Kdenlive-Export", lambda arb: kdenlive.exportieren(arb.daten, pfad, rohspuren=roh),
                          lambda _: self.protokoll(f"Kdenlive-Export fertig: {pfad}"), art="export",
                          vorbereiten=lambda: copy.deepcopy(self.p))

    def rendern_dialog(self, vorschau=False):
        if not self.p:
            return
        if not self._vor_export_pruefen("Rendern"):
            return
        vorschlag = str(self.p.basis / ("Vorschau.mp4" if vorschau else f"{self.p.pfad.stem}.mp4"))
        pfad, _ = QFileDialog.getSaveFileName(self, "Rendern", vorschlag, "Video (*.mp4)")
        if not pfad:
            return
        self._hintergrund("Rendern", lambda arb: kdenlive.rendern(
            arb.daten, pfad, vorschau=vorschau, meldung=arb.meldung.emit, fortschritt=arb.fortschritt.emit),
            lambda _: self.protokoll(f"Rendern fertig: {pfad}"), art="export", vorbereiten=lambda: copy.deepcopy(self.p))

    def lieder_rendern(self):
        if not self.p:
            return
        lieder = self.p.lieder()
        if not lieder:
            self.statusBar().showMessage("Lieder einzeln rendern: erst Lied-Marker setzen (Taste M)", 5000)
            return
        if not self._vor_export_pruefen("Lieder einzeln rendern"):
            return
        ordner = QFileDialog.getExistingDirectory(self, "Zielordner für die Lieder", str(self.p.basis))
        if not ordner:
            return
        self.protokoll(f"Lieder einzeln rendern: {len(lieder)} Lied(er) nach {ordner}")
        self._hintergrund("Lieder rendern", lambda arb: kdenlive.lieder_rendern(
            arb.daten, ordner, meldung=arb.meldung.emit, fortschritt=arb.fortschritt.emit),
            lambda ziele: self.protokoll(f"Lieder fertig: {len(ziele)} Datei(en) in {ordner}"),
            art="export", vorbereiten=lambda: copy.deepcopy(self.p))

    def _vor_export_pruefen(self, titel):
        """Vor Export/Rendern: Lücken, Clips im Korb, offene Vorschläge – mit Abbrechen."""
        hinweise = []
        l = self.p.luecken()
        if l:
            hinweise.append("Hier hat die gewählte Kamera kein Material (wird schwarz):\n" + "\n".join(
                f"  {k}: {zeitcode(v, self._fps())} – {zeitcode(b, self._fps())}" for v, b, k in l[:15]))
        korb = self.p.im_korb()
        if korb:
            hinweise.append(f"{len(korb)} Clip(s) liegen noch im Korb und fehlen im Video.")
        if self.vorschlaege:
            hinweise.append(f"{len(self.vorschlaege)} Vorschlag/Vorschläge sind noch nicht übernommen.")
        if not hinweise:
            return True
        box = QMessageBox(QMessageBox.Warning, titel, "\n\n".join(hinweise), parent=self)
        box.addButton("Trotzdem fortfahren", QMessageBox.AcceptRole)
        abbrechen = box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(abbrechen)
        box.exec()
        return box.clickedButton() is not abbrechen

    # ================= Wiedergabe =================

    def _fps(self):
        return float(self.p.fps) if self.p else 25.0

    def _player_master(self):
        """Abspielposition des Programm-Players als Master-Frame."""
        f = self.programm.frame()
        return self.p.ausgabe_zu_master(f) if self._edl is not None else f

    def _jetzt(self):
        """Master-Frame, an dem gerade geschnitten wird: beim Abspielen die
        laufende Position, sonst der Abspielkopf."""
        return self._player_master() if self.programm.spielt else self.zeitleiste.position

    def _ziel(self, frame):
        """Master-Frame → Zeit im Player (in der Schnittvorschau: fertiges Video)."""
        if self._edl is None:
            return frame
        z = self.p.master_zu_ausgabe(frame)
        return self.zeitleiste.achse.zu_achse(frame) if z is None else z

    def _aktiver(self):
        """Index des gewählten Schnitts im Bearbeitungsmodus (oder None)."""
        s = self.zeitleiste.aktiver_schnitt
        return s if self.trimmen and s is not None and 0 < s < len(self.p.schnitt) else None

    def _schnitt_bild(self):
        """Gewählter Schnitt beim Bearbeiten (und nicht beim Abspielen): Dann
        zeigt der Monitor diesen Schnitt – Aus | Ein –, egal wo der Abspielkopf
        steht. Sonst None."""
        s = self._aktiver()
        return self.p.schnitt[s].ab if s is not None and not self.programm.spielt else None

    def springen(self, frame):
        if not self.p:
            return
        frame = max(0, min(int(frame), self.p.master_frames - 1))
        if self._edl is not None and self.p.master_zu_ausgabe(frame) is None:
            frame = self.p.ausgabe_zu_master(self.zeitleiste.achse.zu_achse(frame))   # ausgelassen → an die Fuge
        schnitt = self._schnitt_bild()             # gewählter Schnitt: Monitor zeigt ihn, Kopf bleibt
        bild = frame if schnitt is None else schnitt
        self.programm.springen(self._ziel(bild))
        if self.quelle_an:
            self.quelle.springen(self._ziel(bild - 1 if schnitt is not None else bild))
        self.zeitleiste.position_setzen(frame, folgen=False)
        self._ansicht(frame)

    def _klick_position(self, frame):
        """Klick/Ziehen in der Zeitleiste (nicht auf einen Anfasser)."""
        if self.trimmen and self.zeitleiste.aktiver_schnitt is not None:
            self._schnitt_waehlen(None)
        self.springen(frame)

    def _zum_anfang(self):
        if self.p:
            self.springen(self.p.behaltene_bereiche()[0][0] if self.vorschau else 0)

    def _zum_ende(self):
        if self.p:
            self.springen(self.p.ende_frame - 1 if self.vorschau else self.p.master_frames - 1)

    def _schritt(self, n, trim_n=None):
        """←/→: Abspielkopf um n Bilder; im Bearbeitungsmodus den gewählten
        Schnitt um trim_n Bilder; mit Schnittmarke die Marke."""
        if not self.p:
            return
        if self.ausrichten and trim_n and self._clip_ruecken(trim_n):
            return
        if self._aktiver() is not None and trim_n:
            self._schnitt_ruecken(trim_n)
            return
        if self.schnittmarke is not None:
            self._marke_bewegen(self.schnittmarke + (1 if n > 0 else -1))
            return
        self._anhalten()
        if self.vorschau:
            o = self.zeitleiste.achse.zu_achse(self.zeitleiste.position) + n
            self.springen(self.p.ausgabe_zu_master(max(0, o)))
        else:
            self.springen(self.zeitleiste.position + n)

    # J/K/L wie in Schnittprogrammen üblich
    def jkl_j(self):
        """3 s zurück und (weiter) abspielen."""
        if not self.p:
            return
        ziel = max(0, self._jetzt() - 3 * int(self._fps()))
        self._tempo(1.0)
        if self.programm.spielt:
            self._anhalten()
        self.springen(ziel)
        self.player_umschalten()

    def jkl_k(self):
        self._tempo(1.0)
        if self.programm.spielt:
            self._anhalten()

    def jkl_l(self):
        if not self.p:
            return
        if not self.programm.spielt:
            self._tempo(1.0)
            self.player_umschalten()
        else:
            self._tempo(min(8.0, getattr(self, "_geschwindigkeit", 1.0) * 2))
            self.statusBar().showMessage(f"Wiedergabe {self._geschwindigkeit:g}×", 2000)

    def _tempo(self, x):
        self._geschwindigkeit = x
        for pl in self._player():
            pl.tempo(x)

    def _lied_springen(self, richtung):
        if not self.p or not self.p.marker:
            self.statusBar().showMessage("Keine Lied-Marker (Taste M)", 3000)
            return
        pos = self.zeitleiste.position
        bei = sorted(m.bei for m in self.p.marker)
        ziel = [b for b in bei if b > pos] if richtung > 0 else [b for b in bei if b < pos - 2 * int(self._fps())]
        if ziel:
            self.springen(ziel[0] if richtung > 0 else ziel[-1])
            self.zeitleiste.zeigen(self.zeitleiste.position)

    def player_umschalten(self):
        if not self.p:
            return
        if self.programm.spielt:
            self._tempo(1.0)
            self._anhalten()
            return
        if self.schnittmarke is not None:            # Werkzeug Schnitt: der Monitor zeigt die Marke
            self.programm.springen(self._ziel(self.zeitleiste.position))
        s = self._aktiver()
        if s is not None:
            # Schnitt ansehen: 2 s davor bis 2 s danach, dann zurück auf den Schnitt
            schnitt = self.p.schnitt[s].ab
            rand = round(2 * self._fps())
            self._halt_bei = schnitt + rand
            self._kopf_vorher = self.zeitleiste.position   # danach steht der Abspielkopf wieder hier
            self.programm.springen(self._ziel(max(0, schnitt - rand)))
            self.zeitleiste.position_setzen(max(0, schnitt - rand), folgen=False)
        f = self._ziel(self.zeitleiste.position)
        if self.quelle_an:
            self.quelle.springen(f)
            self.quelle.abspielen(True)
        self.programm.abspielen(True)

    def _anhalten(self):
        """Beide Player anhalten und auf dieselbe Stelle setzen."""
        if not self.p:
            return
        spielte = self.programm.spielt
        for pl in self._player():
            pl.pause()
        self._halt_bei = None
        vorher, self._kopf_vorher = getattr(self, "_kopf_vorher", None), None
        if self._aktiver() is not None:
            self.springen(self.zeitleiste.position if vorher is None else vorher)
        elif spielte:
            self.springen(self._player_master())

    def quelle_setzen(self, mosaik):
        self.mosaik = mosaik
        (self.a_mosaik if mosaik else self.a_spur).setChecked(True)
        if self.p:
            self._ansicht(self.zeitleiste.position, erzwingen=True)

    def _aus_monitor(self, an):
        """Zweiter Player (Aus) nur beim Schnitte-Bearbeiten: links das letzte
        Bild vor dem Schnitt, rechts das erste danach."""
        an = bool(an)
        if an == self.quelle_an:
            return
        self.quelle_an = an
        self.quelle.setVisible(an)
        if not an:
            self.quelle.pause()
        elif self.p and getattr(self, "_geladen", None):
            liste, lavfi, namen = self._geladen      # dieselbe Schnittliste wie der Monitor
            self.quelle.laden(liste, self.p.fps, namen, start=self._ziel(self.zeitleiste.position), lavfi=lavfi)
        elif self.p:
            self._proxy_laden()

    def video_vollbild(self, an=None):
        """Nur das Video bildschirmfüllend. Alle Tastenkürzel hängen am
        Fenster und gehen weiter; Doppelklick, Umschalt+F11 oder Esc zurück."""
        an = (self._video_voll is None) if an is None else bool(an)
        if an == (self._video_voll is not None):
            return
        teile = (self.menuBar(), self.statusBar(), self.leiste, self.unten, self.dock)
        if an:
            self._video_voll = (self.isFullScreen(), [w.isVisible() for w in teile])
            for w in teile:
                w.hide()
            self.showFullScreen()
            self.statusBar().showMessage("Video im Vollbild – Doppelklick oder Esc zurück", 3000)
        else:
            war_voll, sichtbar = self._video_voll
            self._video_voll = None
            for w, s in zip(teile, sichtbar):
                w.setVisible(s)
            if not war_voll:
                self.vollbild_setzen(False)

    def vorschau_setzen(self, an):
        an = bool(an)
        self.a_vorschau_modus.setChecked(an)
        if an == self.vorschau:
            return
        self.vorschau = an
        self._modus_anzeigen()
        if not self.p:
            return
        spielte = self.programm.spielt
        for pl in self._player():
            pl.pause()
        self.zeitleiste.vorschau_setzen(an)
        self._proxy_laden()
        if spielte:
            QTimer.singleShot(200, self.player_umschalten)

    def _tick(self):
        self._ticks += 1
        spielt = self.programm.spielt
        self.bedien.spielt(spielt)
        if not self.p:
            return
        if not spielt:
            if self.quelle.spielt:
                self.quelle.pause()
            if self._neu_laden:
                self._proxy_laden()
            if self._ticks % 25 == 0:                                 # Overlay nach Größenänderung
                marke = self.schnittmarke
                self._ansicht(self.zeitleiste.position if marke is None else marke, erzwingen=True)
            return
        f = self._player_master()
        if self._halt_bei is not None and f >= self._halt_bei:
            self._anhalten()
            return
        if self.quelle_an:
            # Quelle folgt dem Programm (zwei Player auf derselben Datei)
            pf = self.programm.frame()
            if not self.quelle.spielt:
                self.quelle.springen(pf)
                self.quelle.abspielen(True)
            elif abs(self.quelle.frame() - pf) > 2:
                self.quelle.springen(pf)
        self.zeitleiste.position_setzen(f)
        self._ansicht(f)

    def _ansicht(self, frame, erzwingen=False):
        p = self.p
        schnitt = self._schnitt_bild()
        if schnitt is not None:
            frame = schnitt                          # gewählter Schnitt: Aus | Ein an seiner Stelle
        namen = [k.name for k in p.kameras]
        kam = p.kamera_bei(frame)
        idx = namen.index(kam) if kam in namen else -1
        ohne = kam is not None and p.teil_bei(kam, frame) is None
        versteckt = idx >= 0 and not p.kameras[idx].sichtbar
        ausgelassen = p.ausgelassen(frame)
        if erzwingen:
            for pl in self._player():
                pl._letzte = None
        s = self._aktiver()

        # Monitor: Wiedergabespur (Schnitt), gewählte Kamera oder Mosaik;
        # beim Schnitte-Bearbeiten Ein (hier) und Aus (zweiter Player)
        z = self.zeitleiste
        if s is not None or (not self.mosaik and z.wiedergabe_gewaehlt) or not p.kameras:
            if self.vorschau and s is None:
                dunkel = 1.0 if (kam is None or ohne or versteckt) else 1.0 - p.helligkeit_bei(frame)
                self.programm.ansicht(idx, True, "", sauber=True, dunkel=dunkel)
            else:
                hinweis = "ausgelassen" if ausgelassen else f"{kam}: kein Material" if ohne else ""
                dunkel = 1.0 if (ohne or versteckt) else 0.5 if ausgelassen else 0.0
                titel = ("Ein · " if s is not None else "Wiedergabe · ") + (kam or "leer")
                self.programm.ansicht(idx, True, hinweis, dunkel=dunkel, titel=titel)
        elif self.mosaik:
            self.programm.ansicht(idx, False, "ausgelassen" if ausgelassen else "")
        else:
            i = min(z.gewaehlt, len(p.kameras) - 1)
            k = p.kameras[i]
            ohne_k = p.teil_bei(k.name, frame) is None
            self.programm.ansicht(i, True, "kein Material" if ohne_k else "",
                                  dunkel=1.0 if ohne_k else 0.0, titel=f"Spur · {i + 1}  {k.name}")

        if self.quelle_an:
            if s is not None:
                links = p.schnitt[s - 1].kamera
                self.quelle.ansicht(namen.index(links) if links in namen else -1, True, "",
                                    titel=f"Aus · {links or 'leer'}")
            else:
                self.quelle.ansicht(idx, False, "Schnitt wählen: Aus | Ein")

        fps = self._fps()
        zeige = self.schnittmarke if self.schnittmarke is not None else frame
        if self.vorschau:
            self.bedien.zeit.setText(self._ausgabe_text(zeige))
            self.bedien.info.setText(f"/ {zeitcode(p.ausgabe_frames(), fps)[:-3]}  ▶ {kam or 'leer'}")
        else:
            self.bedien.zeit.setText(zeitcode(zeige, fps))
            self.bedien.info.setText(f"▶ {kam or 'leer'}")
        self.bedien.zeit.setStyleSheet("color: #ffa000;" if self.schnittmarke is not None
                                       else "color: #ffd200;" if schnitt is not None else "")   # zeigt Marke/Schnitt
        self.status_pos.setText(f"Konzertzeit {zeitcode(frame, fps)}  │  Wiedergabe: {kam or 'leer'}  │  "
                                f"Video {self._ausgabe_text(frame)} von {zeitcode(p.ausgabe_frames(), fps)}")

    def _zeitleiste_ansicht(self):
        z = self.zeitleiste
        self.bedien.zoom_anzeigen(z.ppf, z.ppf_min)
        self.bildlauf.anzeigen()

    def _ausgabe_text(self, frame):
        a = self.p.master_zu_ausgabe(frame)
        return "– (ausgelassen)" if a is None else zeitcode(a, self._fps())

    # ================= Tasten (Strg = Hand) und Schnittmarke (Werkzeug Schnitt) =================

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.KeyPress, QEvent.KeyRelease) and ev.key() in TASTEN_MOD and not ev.isAutoRepeat():
            if t == QEvent.KeyPress:
                self._tasten.add(ev.key())
            else:
                self._tasten.discard(ev.key())
            self._modus_tasten()
        elif t == QEvent.WindowActivate and obj is self:
            m = QApplication.queryKeyboardModifiers()
            self._tasten = {k for k, mod in TASTEN_MOD.items() if m & mod}
            self._modus_tasten()
        elif t == QEvent.WindowDeactivate and obj is self:
            self._tasten.clear()
            self._modus_tasten()
        elif t == QEvent.KeyPress and self._wiedergabe_taste(ev):
            return True
        elif t == QEvent.ShortcutOverride and QApplication.focusWidget() is self.korb.baum and \
                ev.key() in KORB_TASTEN:
            ev.accept()                 # Entf, ↑/↓, Enter, Tab … gehören dann dem Korb, nicht der Zeitleiste
            return True
        return False

    def _wiedergabe_taste(self, ev):
        """Leertaste und ←/→ wirken im Hauptfenster immer auf die Wiedergabe –
        auch wenn gerade z. B. der Korb den Fokus hat und die Taste sonst
        dort landen würde. Ausnahme: Texteingabe."""
        if not self.p or QApplication.activeWindow() is not self or \
                ev.key() not in (Qt.Key_Space, Qt.Key_Left, Qt.Key_Right):
            return False
        fokus = QApplication.focusWidget()
        if isinstance(fokus, (QLineEdit, QAbstractSpinBox)) or \
                (isinstance(fokus, QPlainTextEdit) and not fokus.isReadOnly()):
            return False
        mod = ev.modifiers() & (Qt.ShiftModifier | Qt.AltModifier | Qt.ControlModifier)
        if ev.key() == Qt.Key_Space:
            if mod:
                return False
            self.player_umschalten()
            return True
        r = 1 if ev.key() == Qt.Key_Right else -1
        fps = int(self._fps())
        if mod == Qt.NoModifier:
            self._schritt(r, r)
        elif mod == Qt.ShiftModifier:
            self._schritt(r * 5, r * 5)
        elif mod == Qt.AltModifier:
            self._schritt(r * fps, r * fps)
        elif mod == Qt.ControlModifier:
            self._schnitt_springen(r)
        else:
            return False
        return True

    def _modus_tasten(self):
        """Strg gehalten = Hand (Zeitleiste ziehen); Umschalt/Alt ändern die Lupe."""
        aktiv = self.p is not None and QApplication.activeWindow() is self
        self.zeitleiste.strg_setzen(aktiv and Qt.Key_Control in self._tasten)
        self.zeitleiste.maus_aktualisieren()

    def _marke_bewegen(self, frame):
        if self.schnittmarke is None or not self.p:
            return
        frame = max(0, min(int(frame), self.p.master_frames - 1))
        if frame == self.schnittmarke:
            return
        self.schnittmarke = frame
        self.zeitleiste.schnittmarke = frame
        self.zeitleiste.zeigen(frame)
        self.zeitleiste.update()
        if self.programm.spielt:
            return                                   # beim Abspielen zeigt die Marke nur, wo ein Klick schneidet
        for pl in self._player():
            if pl is self.programm or self.quelle_an:
                pl.springen(self._ziel(frame))
        self._ansicht(frame)

    def schnitt_setzen(self):
        """C: Schnitt durch alle Spuren am Abspielkopf (läuft das Video, an der
        laufenden Stelle); beim Werkzeug Schneiden (Klick) an der Marke."""
        if not self.p:
            return
        f = self.schnittmarke if self.schnittmarke is not None else self._jetzt()
        if f <= 0 or self.p.schnitt_bei(f) is not None:
            self.statusBar().showMessage("Hier liegt schon ein Schnitt", 3000)
            return
        self._merken(f"Schnitt bei {zeitcode(f, self._fps())}")
        self.p.schneiden(f)
        self._geaendert()
        self.statusBar().showMessage(f"Schnitt bei {zeitcode(f, self._fps())}", 3000)

    # ================= Schnitte bearbeiten =================

    def esc(self):
        """Esc geht stufenweise zurück: Ziehen abbrechen → Auswahl/Wahl aufheben → Modus beenden."""
        z = self.zeitleiste
        if self._video_voll is not None:
            self.video_vollbild(False)
        elif z.abbrechen():
            self.statusBar().showMessage("Abgebrochen", 2000)
        elif self._runde:
            self._schritt_ende("mit Esc beendet")
        elif z.auswahl:
            z.auswahl = None
            z.update()
        elif self.trimmen and z.aktiver_schnitt is not None:
            self._schnitt_waehlen(None)
        elif self.ausrichten and z.markierte():
            z.clips_abwaehlen()
        elif self.werkzeug != "auswahl":
            self.werkzeug_setzen("auswahl")
        elif self.vorschau:
            self.vorschau_setzen(False)

    def trimmen_setzen(self, an):
        """Werkzeug Schnitte bearbeiten an bzw. zurück zur Auswahl."""
        if bool(an) != (self.werkzeug == "trimmen"):
            self.werkzeug_setzen("trimmen" if an else "auswahl")

    def werkzeug_setzen(self, werkzeug):
        """Werkzeug der Zeitleiste wählen (Knöpfe über der Zeitleiste, Tasten).
        None = das gerade aktive Werkzeug abwählen → Auswahl."""
        w = werkzeug or "auswahl"
        if not self.p:
            w = "auswahl"
        self.werkzeug = w
        if w != "trimmen":
            self._trimmen(False)
        if w not in ("schieben", "lasso"):
            self._ausrichten(False)
        self._ausrichten(w in ("schieben", "lasso"))
        self._trimmen(w == "trimmen")
        if w == "schnitt" and self.schnittmarke is None:
            for pl in self._player():
                pl.pause()
            self._halt_bei = None
            self.schnittmarke = self.zeitleiste.position
        elif w != "schnitt" and self.schnittmarke is not None:
            self.schnittmarke = None
            self.springen(self.zeitleiste.position)   # Monitor zurück auf den Abspielkopf
        self.zeitleiste.werkzeug_setzen(w, self.schnittmarke)
        for name, akt in (("auswahl", self.a_w_auswahl), ("lasso", self.a_w_lasso), ("schieben", self.a_ausrichten),
                          ("schnitt", self.a_w_schnitt), ("trimmen", self.a_trim), ("lupe", self.a_w_lupe)):
            akt.setChecked(name == w)
        self._modus_anzeigen()

    def _trimmen(self, an):
        an = bool(an and self.p)
        if an == self.trimmen:
            return
        self._anhalten()
        z = self.zeitleiste
        self.trimmen = z.trimmen = an
        z.aktiver_schnitt = None                    # Zoom und Lage bleiben – gewählt wird per Klick
        self._aus_monitor(False)
        if an and len(self.p.schnitt) < 2:
            self.statusBar().showMessage("Noch keine Schnitte – mit C oder dem Werkzeug Schneiden (B) setzen", 4000)
        if not an:
            self.springen(z.position)
        z.maus_aktualisieren()
        z.update()
        self._modus_anzeigen()

    def _naechster_schnitt(self, frame, richtung=0):
        """Nächstgelegener (richtung 0) bzw. vorheriger/nächster sichtbarer Schnitt."""
        kandidaten = [i for i in range(1, len(self.p.schnitt)) if self.zeitleiste._schnitt_sichtbar(i)]
        if richtung > 0:
            kandidaten = [i for i in kandidaten if self.p.schnitt[i].ab > frame]
            return kandidaten[0] if kandidaten else None
        if richtung < 0:
            kandidaten = [i for i in kandidaten if self.p.schnitt[i].ab < frame]
            return kandidaten[-1] if kandidaten else None
        return min(kandidaten, key=lambda i: abs(self.p.schnitt[i].ab - frame), default=None)

    def _schnitt_waehlen(self, i):
        """Schnitt wählen (Klick auf den Anfasser, ↑/↓): Abspielkopf auf den
        Schnitt, Monitor geteilt in Aus | Ein. −1/None = abwählen."""
        if not self.trimmen:
            return
        self._anhalten()
        z = self.zeitleiste
        if i is None or i < 0:
            z.aktiver_schnitt = None
            self._aus_monitor(False)
            self._ansicht(z.position, erzwingen=True)
            z.update()
            self._modus_anzeigen()
            return
        z.aktiver_schnitt = i
        self._aus_monitor(True)
        self.springen(z.position)                     # Abspielkopf bleibt; der Monitor zeigt Aus | Ein
        z.zeigen(self.p.schnitt[i].ab)
        z.update()
        self._modus_anzeigen()

    def _schnitt_bewegt(self, i):
        self.springen(self.zeitleiste.position)

    def _schnitt_ruecken(self, n):
        s = self._aktiver()
        if s is None:
            return
        alt = self.p.schnitt[s].ab
        import time
        jetzt = time.monotonic()
        neu = getattr(self, "_rueck_schritt", None)
        zusammen = neu is not None and neu[0] == s and jetzt - neu[1] < 2.0 and self.rueck
        if not zusammen:           # mehrere Pfeilschritte am selben Schnitt = ein Rückgängig-Schritt
            self._merken()
            self.rueck[-1]["_was"] = f"Schnitt bei {zeitcode(alt, self._fps())} verschoben"
        self.p.schnitt_verschieben(s, alt + n)
        self._rueck_schritt = (s, jetzt)
        if self.p.schnitt[s].ab == alt:
            if not zusammen:
                self.rueck.pop()
            self.statusBar().showMessage("Weiter geht es nicht – der Nachbarschnitt liegt im Weg", 3000)
            return
        self._geaendert()
        self.springen(self.zeitleiste.position)
        self.zeitleiste.zeigen(self.p.schnitt[s].ab)

    # ================= Schnitt =================

    def _merken(self, was=""):
        """Rückgängig-Punkt anlegen. ``was`` beschreibt die folgende Änderung –
        sie steht im Protokoll und wird beim Rückgängigmachen genannt."""
        if not self.p:
            return
        self._aenderungen += 1
        z = self._zustand()
        z["_was"] = was
        self.rueck.append(z)
        self.rueck = self.rueck[-500:]
        self.vor.clear()
        if was:
            self.protokoll(was)

    def _zustand(self):
        return {k: copy.deepcopy(getattr(self.p, k)) for k in ZUSTAND}

    def _lagen(self):
        p = self.p
        return ([(t.datei, t.versatz, t.beginn, t.dauer) for t in p.master.teile] +
                [(k.name, t.datei, t.beginn, t.frames, t.versatz) for k in p.kameras for t in k.teile])

    def _herstellen(self, z):
        if self._runde:                              # Clips sind danach Kopien – Runde neu starten
            self._schritt_ende("durch Rückgängig beendet – bei Bedarf neu starten")
        vorher_lagen, vorher_namen = self._lagen(), [k.name for k in self.p.kameras]
        for k in ZUSTAND:
            setattr(self.p, k, copy.deepcopy(z[k]))
        if [k.name for k in self.p.kameras] != vorher_namen:
            self._kameras_einrichten()
            self.zeitleiste.projekt_setzen(self.p, self.zeitleiste.env)
        self._vorschlaege_abgleichen()           # vorläufig abgelegte bleiben Vorschläge
        self.zeitleiste.clips_abwaehlen()
        self._geister()
        self.korb.aktualisieren()
        self._geaendert()
        if self._lagen() != vorher_lagen:
            self._vorschau_veraltet = True
            if not self.ausrichten:
                self.vorschau_aktualisieren()

    def rueckgaengig(self):
        if self.p and self.rueck:
            alt = self.rueck.pop()
            jetzt = self._zustand()
            jetzt["_was"] = alt.get("_was", "")
            self.vor.append(jetzt)
            self._herstellen(alt)
            self.protokoll("Rückgängig" + (f": {alt['_was']}" if alt.get("_was") else ""))
        elif self.p:
            self.statusBar().showMessage("Nichts mehr rückgängig zu machen", 3000)

    def wiederholen(self):
        if self.p and self.vor:
            alt = self.vor.pop()
            jetzt = self._zustand()
            jetzt["_was"] = alt.get("_was", "")
            self.rueck.append(jetzt)
            self._herstellen(alt)
            self.protokoll("Wiederholt" + (f": {alt['_was']}" if alt.get("_was") else ""))

    def _geaendert(self):
        self.zeitleiste.neu_berechnen()
        if self.p and self._edl is not None and self._edl != self.p.behaltene_bereiche():
            self._proxy_laden()                  # Schnittvorschau: neue Schnittliste
        if self.p:
            self._ansicht(self.zeitleiste.position, erzwingen=True)
        self._speichern_timer.start()
        self.setWindowTitle(f"Konzertschnitt – {self.p.pfad.name} *" if self.p else "Konzertschnitt")

    def kamera_ab_hier(self, name):
        """Multicam (Zahlentaste, Klick ins Mosaik): Schnitt an der laufenden
        Stelle, ab hier liegt die Kamera in der Wiedergabespur (None = schwarz).
        Dieselbe Kamera nochmal drücken schneidet nicht."""
        if not self.p:
            return
        f = self._jetzt()
        if self.p.kamera_bei(f) == name:
            return
        self._merken(f"Ab {zeitcode(f, self._fps())}: {name or 'schwarz'} in der Wiedergabe")
        self.p.umschalten(f, name)
        self._geaendert()

    def _kachel(self, i):
        if self.p and i < len(self.p.kameras):
            self.kamera_ab_hier(self.p.kameras[i].name)

    def _kamera_fuer_abschnitt(self, frame, name):
        """Clip in die Wiedergabespur legen (None: nach Hause schicken)."""
        if not self.p or self.p.kamera_bei(frame) == name:
            return
        self._merken(f"Abschnitt bei {zeitcode(frame, self._fps())}: {name or 'nach Hause (schwarz)'}")
        self.p.kamera_setzen(frame, name)
        self._geaendert()

    def _gewaehlte_hoch(self):
        if self.p and not self.zeitleiste.wiedergabe_gewaehlt:
            self._kamera_fuer_abschnitt(self.zeitleiste.position, self.p.kameras[self.zeitleiste.gewaehlt].name)

    def _spur_waehlen(self, i, kopf=False):
        """Spurkopf anklicken = der Monitor zeigt diese Spur (−1 = Wiedergabe‑
        spur); aus dem Mosaik wird dabei auf Spur umgeschaltet. Nur der
        Spurkopf (und Umschalt+↑/↓) wählt – ein Klick in die Spur nicht."""
        z = self.zeitleiste
        z.wiedergabe_gewaehlt = i < 0
        if i >= 0:
            z.gewaehlt = i
        z.update()
        if self.mosaik:
            self.quelle_setzen(False)
        elif self.p:
            self._ansicht(z.position, erzwingen=True)

    def _spur_wechseln(self, d):
        """Umschalt+↑/↓: Wiedergabe, Kamera 1, 2, … reihum."""
        if self.p:
            z = self.zeitleiste
            jetzt = -1 if z.wiedergabe_gewaehlt else z.gewaehlt
            self._spur_waehlen((jetzt + 1 + d) % (len(self.p.kameras) + 1) - 1)

    def schnitt_entfernen(self):
        if not self.p:
            return
        if self.ausrichten and self.zeitleiste.gewaehlter_clip is not None:
            self.zurueck_in_korb()
            return
        s = self._aktiver()
        if s is not None:
            self._merken(f"Schnitt bei {zeitcode(self.p.schnitt[s].ab, self._fps())} entfernt")
            self.p.schnitt_loeschen(s)
            self._geaendert()
            self._schnitt_waehlen(None)               # danach ist nichts gewählt – kein Rätselraten
            return
        f = self.zeitleiste.position
        i = self.p.schnitt_bei(f)
        if i is None:
            # nicht stillschweigend einen anderen (evtl. unsichtbaren) Schnitt löschen
            self.statusBar().showMessage("Kein Schnitt am Abspielkopf – ↑/↓ springt zum Schnitt, "
                                         "T zum Bearbeiten", 4000)
            return
        self._merken(f"Schnitt bei {zeitcode(f, self._fps())} entfernt")
        self.p.schnitt_loeschen(i)
        self._geaendert()

    def _schnitt_springen(self, richtung):
        if not self.p:
            return
        pos = self.zeitleiste.position
        if self.trimmen:
            s = self._naechster_schnitt(pos, richtung)
            if s:
                self._schnitt_waehlen(s)
            return
        punkte = [a.ab for a in self.p.schnitt[1:]] + [x for a in self.p.auslassungen for x in (a.von, a.bis)]
        punkte = sorted(set(punkte))
        ziel = [x for x in punkte if x > pos] if richtung > 0 else [x for x in punkte if x < pos]
        if ziel:
            self.springen(ziel[0] if richtung > 0 else ziel[-1])

    def _auswahl_setzen(self, seite):
        pos = self.zeitleiste.position
        a = list(self.zeitleiste.auswahl or (pos, pos))
        a[seite] = pos
        self.zeitleiste.auswahl = tuple(a)
        self.zeitleiste.update()

    def auslassen(self, schwarz):
        if not self.p or not self.zeitleiste.auswahl:
            self.statusBar().showMessage("Erst Bereich markieren: I/O oder Umschalt+Ziehen", 4000)
            return
        von, bis = sorted(self.zeitleiste.auswahl)
        if bis - von < 1:
            return
        self._merken(f"Auslassen {zeitcode(von, self._fps())} – {zeitcode(bis, self._fps())}" + (" mit Schwarzblende" if schwarz else ""))
        self.p.auslassen(von, bis, schwarz)
        self.zeitleiste.auswahl = None
        self._geaendert()

    def wiederherstellen(self):
        if self.p and self.p.auslassung_bei(self.zeitleiste.position):
            self._merken(f"Auslassung bei {zeitcode(self.zeitleiste.position, self._fps())} wiederhergestellt")
            self.p.wiederherstellen(self.zeitleiste.position)
            self._geaendert()

    def marker_setzen(self):
        if not self.p:
            return
        nr = len(self.p.marker) + 1
        titel, ok = QInputDialog.getText(self, "Lied-Marker", "Titel (z. B. „01 Strong (London Grammar)“):",
                                         text=f"{nr:02d} ")
        if ok and titel.strip():
            self._merken(f"Lied-Marker „{titel.strip()}“ bei {zeitcode(self.zeitleiste.position, self._fps())}")
            self.p.marker.append(Marker(self.zeitleiste.position, titel.strip()))
            self.p.marker.sort(key=lambda m: m.bei)
            self._geaendert()

    def _grenze(self, art):
        if not self.p:
            return
        self._merken(("Videoanfang" if art == "anfang" else "Videoende") + f" bei {zeitcode(self.zeitleiste.position, self._fps())}")
        setattr(self.p, art, self.zeitleiste.position)
        self._geaendert()

    def _spur_umschalten(self, name, was):
        self._merken(f"Spur {name}: " + ("Ton" if was == "ton" else "sichtbar") + " umgeschaltet")
        if name == "Master":
            self.p.master.stumm = not self.p.master.stumm
        else:
            k = self.p.kamera(name)
            setattr(k, was, not getattr(k, was))
        self._geaendert()

    # ================= Dialoge =================

    def einstellungen_dialog(self):
        if not self.p:
            return
        d = QDialog(self)
        d.setWindowTitle("Projekteinstellungen")
        f = QFormLayout(d)
        ton = QDoubleSpinBox(minimum=0, maximum=10, singleStep=0.25, value=self.p.ton_blende, suffix=" s")
        schw = QDoubleSpinBox(minimum=0.04, maximum=10, singleStep=0.25, value=self.p.schwarz_blende, suffix=" s")
        anf = QCheckBox(checked=self.p.anfang_schwarz)
        end = QCheckBox(checked=self.p.ende_schwarz)
        f.addRow("Ton-Überblendung an Auslassungen", ton)
        f.addRow("Dauer Schwarzblende", schw)
        f.addRow("Aus Schwarz einblenden (Anfang)", anf)
        f.addRow("Nach Schwarz ausblenden (Ende)", end)
        format_ = QComboBox()
        groessen = list(dict.fromkeys([(self.p.breite, self.p.hoehe)] + self.p.aufloesungen() +
                                      [(1920, 1080), (1280, 720)]))
        for b, h in groessen:
            format_.addItem(f"{b} × {h}", (b, h))
        f.addRow("Ausgabeformat (Export/Rendern)", format_)
        lautst = {}
        for k in self.p.kameras:
            s = QDoubleSpinBox(minimum=-60, maximum=20, value=k.lautstaerke_db, suffix=" dB")
            f.addRow(f"Kameraton {k.name}", s)
            lautst[k.name] = s
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        if d.exec() == QDialog.Accepted:
            self._merken("Projekteinstellungen geändert")
            self.p.ton_blende, self.p.schwarz_blende = ton.value(), schw.value()
            self.p.anfang_schwarz, self.p.ende_schwarz = anf.isChecked(), end.isChecked()
            for k in self.p.kameras:
                k.lautstaerke_db = lautst[k.name].value()
            neu = format_.currentData()
            if neu != (self.p.breite, self.p.hoehe):
                self.protokoll(f"Ausgabeformat {self.p.breite}×{self.p.hoehe} → {neu[0]}×{neu[1]}")
                self.p.breite, self.p.hoehe = neu
            self._geaendert()

    def sync_bericht(self):
        if not self.p:
            return
        d = SyncBericht(self.p, self)
        if d.exec() != QDialog.Accepted or not d.aenderungen:
            return
        fps = self._fps()
        self._merken("Sync von Hand korrigiert")
        for t, frames in d.aenderungen:
            if not self.p.platz_frei(t, frames):
                self.protokoll(f"Nicht geändert: {t.name} würde einen anderen Clip überlappen")
                continue
            alt = t.versatz_frames(self.p.fps)
            self.p.platzieren(t, frames / fps, {**(t.sync or {}), "methode": "manuell"})
            self.protokoll(f"Sync von Hand: {t.name} {frames - alt:+d} Bilder")
        self._material_geaendert()

    def dateien_pruefen(self):
        if not self.p:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ergebnis = self.p.dateien_pruefen()
        finally:
            QApplication.restoreOverrideCursor()
        zeilen = [f"{s:10s} {d}  {t}" for d, s, t in ergebnis if s != "ok"]
        if not zeilen:
            QMessageBox.information(self, "Dateien prüfen", "Alle Dateien unverändert.")
            return
        kritisch = any(s in ("fehlt", "laenge") for _, s, _ in ergebnis)
        box = QMessageBox(QMessageBox.Warning if kritisch else QMessageBox.Information, "Dateien prüfen",
                          "\n".join(zeilen), parent=self)
        if not kritisch:
            box.setInformativeText("Geänderte Dateien gleicher Länge übernehmen?")
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        if box.exec() == QMessageBox.Yes:
            self._merken("Extern bearbeitete Dateien übernommen")
            self.p.aenderungen_uebernehmen()
            self.p.speichern()
            self.proxy_erzeugen()

    def hilfe(self):
        """Nicht-modales Hilfefenster; die Tastenliste wird aus den Aktionen
        erzeugt und kann daher nicht von der echten Belegung abweichen."""
        if getattr(self, "_hilfe", None) is None:
            from PySide6.QtWidgets import QTextBrowser
            self._hilfe = QDialog(self)
            self._hilfe.setWindowTitle("Hilfe – Konzertschnitt")
            self._hilfe.resize(760, 820)
            v = QVBoxLayout(self._hilfe)
            self._hilfe_text = QTextBrowser()
            v.addWidget(self._hilfe_text)
        self._hilfe_text.setHtml(self._hilfe_html())
        self._hilfe.show()
        self._hilfe.raise_()

    def _hilfe_html(self):
        from html import escape
        teile = [HILFE_HTML]
        gezeigt = set()

        def kurz(akt):
            return " · ".join(tastenname(k) for k in akt.shortcuts())
        for menue_akt in self.menuBar().actions():
            menue = menue_akt.menu()
            if menue is None:
                continue
            zeilen = []
            for akt in menue.actions():
                if akt.isSeparator() or not akt.text():
                    continue
                gezeigt.add(id(akt))
                zeilen.append(f"<tr><td>{escape(akt.text().replace('&', ''))}</td><td><b>{escape(kurz(akt))}</b></td></tr>")
            if zeilen:
                teile.append(f"<h3>{escape(menue_akt.text().replace('&', ''))}</h3><table cellspacing=4>"
                             + "".join(zeilen) + "</table>")
        weitere = [a for a in self.actions() if id(a) not in gezeigt and a.shortcuts()]
        if weitere:
            teile.append("<h3>Weitere Tasten</h3><table cellspacing=4>" + "".join(
                f"<tr><td>{escape(a.text().replace('&', ''))}</td><td><b>{escape(kurz(a))}</b></td></tr>"
                for a in weitere) + "</table>")
        return "".join(teile)

    def closeEvent(self, e):
        if self._job:
            if QMessageBox.question(self, "Beenden", "Es laufen noch Aufgaben. Trotzdem beenden? "
                                    "(Laufende werden zu Ende gebracht, wartende verworfen.)") != QMessageBox.Yes:
                e.ignore()
                return
            self.aufgaben.alle_beenden()
        self._speichern()
        QApplication.instance().removeEventFilter(self)
        for pl in self._player():
            pl.schliessen()
        super().closeEvent(e)


TASTEN_MOD = {Qt.Key_Control: Qt.ControlModifier, Qt.Key_Shift: Qt.ShiftModifier, Qt.Key_Alt: Qt.AltModifier}


HILFE_HTML = """<h2>Konzertschnitt</h2>
<p><b>Grundsätze:</b> Nichts passiert still automatisch – Vorschläge werden bestätigt, jede Aktion steht im
Protokoll, Strg+Z macht alles rückgängig. Was einmal synchron liegt, verrutscht nur im Modus
„Material ausrichten“.</p>
<h3>Maus</h3>
<table cellspacing=4>
<tr><td>Klick/Ziehen im Zeitlineal</td><td>Abspielkopf (nur dort)</td></tr>
<tr><td>Klick in eine Spur</td><td>Abspielkopf und gezeigte Spur bleiben</td></tr>
<tr><td>Mauslinie (gestrichelt)</td><td>zeigt bildgenau die Stelle unter der Maus, Zeit oben im Lineal</td></tr>
<tr><td>Strg halten + Ziehen</td><td>Hand: Zeitleiste nach links/rechts verschieben (in jedem Werkzeug)</td></tr>
<tr><td>Werkzeuge (Knöpfe über der Zeitleiste)</td><td>↖ Auswahl (Esc) · ⬚ Lasso (R) · ✥ Schieben (A) ·
✂ Schneiden (B) · ⇤⇥ Schnitte bearbeiten (T) · 🔍 Lupe (Z)</td></tr>
<tr><td>Schneiden (B)</td><td>Klick schneidet an der Mauslinie, Mausrad/←/→ = 1 Bild; C schneidet immer am
Abspielkopf (auch beim Abspielen)</td></tr>
<tr><td>Lupe (Z)</td><td>Klick = näher, Rechtsklick/Umschalt+Klick = weiter weg (an der Klickstelle),
Ziehen = genau diesen Bereich zeigen</td></tr>
<tr><td>Lasso (R)</td><td>Rechteck ziehen markiert Clips (Umschalt: dazu), Klick = nur dieser Clip;
markierte ziehen oder ←/→</td></tr>
<tr><td>Clip in die Wiedergabespur ziehen / doppelklicken</td><td>kommt hoch, der alte geht nach Hause</td></tr>
<tr><td>Clip aus der Wiedergabespur ziehen / doppelklicken</td><td>nach Hause (schwarz)</td></tr>
<tr><td>Klick auf einen Spurkopf (auch Wiedergabe)</td><td>der Monitor zeigt diese Spur (schaltet vom Mosaik auf Spur); Tab = Spur ↔ Mosaik</td></tr>
<tr><td>Doppelklick ins Video</td><td>Video im Vollbild (Tastenkürzel gehen weiter); Doppelklick oder Esc zurück</td></tr>
<tr><td>Umschalt+Ziehen</td><td>Bereich markieren (dann X auslassen)</td></tr>
<tr><td>Schnitte bearbeiten (T): Schnitt anklicken</td><td>wählt ihn (gelb, Monitor Aus | Ein); dann ziehen oder ←/→, Entf löscht, Klick daneben wählt ab</td></tr>
<tr><td>Schieben = Material ausrichten (A)</td><td>Clips ziehen, Ränder ziehen, aus dem Korb ablegen; Rechtsklick: neu einmessen, teilen …</td></tr>
<tr><td>Rechtsklick</td><td>Kontextmenü (Auslassung, Schwarzblende, Lied-Marker umbenennen/verschieben/löschen)</td></tr>
<tr><td>Doppelklick auf Lied-Marker</td><td>umbenennen</td></tr>
<tr><td>Mausrad / Strg+Mausrad / Strg+Ziehen, mittlere Taste</td><td>verschieben / Zoom / verschieben</td></tr>
<tr><td>Korb: Doppelklick oder Enter</td><td>zum Clip bzw. Vorschlag springen; F2 umbenennen</td></tr>
<tr><td>Vorschlag in der Spur: ✓ → ✗</td><td>bestätigen, nächster Treffer, zurück in den Korb</td></tr>
</table>
<p><b>Esc</b> geht stufenweise zurück: Ziehen abbrechen → Auswahl/Wahl aufheben → Modus beenden.
Das farbige Band über der Zeitleiste zeigt den aktiven Modus.</p>"""


UEBERGANG = {"kamera": "über Kameras gemessen", "zeitstempel": "aus dem Zeitstempel",
             "geschätzt": "geschätzt – keine Kamera überbrückt die Stelle", "bezug": "Bezug", "einzig": ""}

VIDEO_FILTER = "Video (*.mts *.MTS *.m2ts *.M2TS *.ts *.mp4 *.MP4 *.mov *.MOV *.mkv *.avi);;Alle (*)"
TON_FILTER = "Ton (*.wav *.WAV *.flac *.mp3 *.m4a *.aif *.aiff);;Alle (*)"


class ImportDialog(QDialog):
    """Material importieren – für ein neues Projekt (mit Projektdatei) oder
    nachträglich in ein bestehendes. Was schon im Projekt ist, steht grau da."""

    def __init__(self, parent=None, projekt=None):
        super().__init__(parent)
        self.p = projekt
        self.setWindowTitle("Material hinzufügen" if projekt else "Neues Projekt")
        self.resize(780, 620)
        self.einst = QSettings("konzertschnitt", "konzertschnitt")
        self.master_neu = []          # Pfade
        self.kameras_neu = {}         # Name → [Pfade]
        v = QVBoxLayout(self)
        self.ziel = QLineEdit()
        if not projekt:
            f = QFormLayout()
            b = QPushButton("…")
            b.clicked.connect(self._ziel)
            h = QHBoxLayout()
            h.addWidget(self.ziel)
            h.addWidget(b)
            f.addRow("Projektdatei", h)
            v.addLayout(f)

        v.addWidget(self._text("<b>Pultton</b> – eine oder mehrere Dateien. Mehrere Teile ordnet das Programm "
                               "über die Kameras an (Lücken werden gemessen) und verschmilzt sie zu einer Datei."))
        self.master_liste = QListWidget()
        v.addWidget(self.master_liste, 1)
        h = QHBoxLayout()
        for text, slot in (("Pultton-Dateien …", self._master), ("Entfernen", self._master_weg)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            h.addWidget(b)
        h.addStretch()
        v.addLayout(h)

        v.addWidget(self._text("<b>Kameras</b> – jede Datei ist ein Teil und wird einzeln synchronisiert. "
                               "Von der Kamera gesplittete Aufnahmen (AVCHD 00000.MTS, 00001.MTS …) einfach "
                               "alle auswählen – sie werden bündig aneinandergesetzt."))
        self.baum = QTreeWidget()
        self.baum.setHeaderHidden(True)
        v.addWidget(self.baum, 2)
        h = QHBoxLayout()
        for text, slot in (("Neue Kamera …", self._kamera), ("Dateien zur gewählten Kamera …", self._dateien),
                           ("Entfernen", self._kamera_weg)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            h.addWidget(b)
        h.addStretch()
        v.addLayout(h)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Importieren" if projekt else "Anlegen")
        bb.accepted.connect(self._pruefen)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self._zeigen()

    @staticmethod
    def _text(html):
        l = QLabel(html)
        l.setWordWrap(True)
        return l

    def _ordner(self):
        return self.einst.value("import_ordner", str(Path.home() / "Videos"))

    def _dateien_waehlen(self, titel, filter_):
        dateien, _ = QFileDialog.getOpenFileNames(self, titel, self._ordner(), filter_)
        if dateien:
            self.einst.setValue("import_ordner", str(Path(dateien[0]).parent))
        return [str(Path(d)) for d in dateien]

    def _ziel(self):
        p, _ = QFileDialog.getSaveFileName(self, "Projektdatei", str(Path(self._ordner()) / "projekt.json"),
                                           "Projekt (*.json)")
        if p:
            self.ziel.setText(p if p.endswith(".json") else p + ".json")

    def _master(self):
        for d in self._dateien_waehlen("Pultton-Dateien", TON_FILTER):
            if d not in self.master_neu:
                self.master_neu.append(d)
        self._zeigen()

    def _master_weg(self):
        item = self.master_liste.currentItem()
        if item and item.data(Qt.UserRole):
            self.master_neu.remove(item.data(Qt.UserRole))
            self._zeigen()

    def _namen(self):
        return ([k.name for k in self.p.kameras] if self.p else []) + \
            [n for n in self.kameras_neu if not self.p or n not in [k.name for k in self.p.kameras]]

    def _kamera(self):
        name, ok = QInputDialog.getText(self, "Kamera", "Name (z. B. Hand, Seite, Totale):")
        name = name.strip()
        if not ok or not name:
            return
        dateien = self._dateien_waehlen(f"Dateien von {name}", VIDEO_FILTER)
        if dateien:
            self.kameras_neu.setdefault(name, [])
            self.kameras_neu[name] += [d for d in dateien if d not in self.kameras_neu[name]]
            self._zeigen()

    def _gewaehlte_kamera(self):
        item = self.baum.currentItem()
        if item is None:
            namen = self._namen()
            return namen[0] if len(namen) == 1 else None
        while item.parent():
            item = item.parent()
        return item.data(0, Qt.UserRole)

    def _dateien(self):
        name = self._gewaehlte_kamera()
        if not name:
            QMessageBox.information(self, "Kamera", "Erst eine Kamera in der Liste auswählen.")
            return
        dateien = self._dateien_waehlen(f"Weitere Dateien von {name}", VIDEO_FILTER)
        if dateien:
            self.kameras_neu.setdefault(name, [])
            self.kameras_neu[name] += [d for d in dateien if d not in self.kameras_neu[name]]
            self._zeigen()

    def _kamera_weg(self):
        item = self.baum.currentItem()
        if not item:
            return
        datei = item.data(1, Qt.UserRole)
        name = self._gewaehlte_kamera()
        if datei:
            self.kameras_neu[name].remove(datei)
            if not self.kameras_neu[name]:
                del self.kameras_neu[name]
        elif name in self.kameras_neu:
            del self.kameras_neu[name]
        self._zeigen()

    def _zeigen(self):
        grau = QColor("#888")
        self.master_liste.clear()
        if self.p:
            for t in self.p.master.teile:
                it = QListWidgetItem(f"{Path(t.datei).name}   (im Projekt)")
                it.setForeground(grau)
                self.master_liste.addItem(it)
        for d in self.master_neu:
            it = QListWidgetItem(f"＋ {Path(d).name}   – {Path(d).parent}")
            it.setData(Qt.UserRole, d)
            self.master_liste.addItem(it)
        self.baum.clear()
        for name in self._namen():
            oben = QTreeWidgetItem([name])
            oben.setData(0, Qt.UserRole, name)
            if self.p and name in [k.name for k in self.p.kameras]:
                for t in self.p.kamera(name).teile:
                    it = QTreeWidgetItem([f"{Path(t.quelle or t.datei).name}   (im Projekt)"])
                    it.setForeground(0, grau)
                    oben.addChild(it)
            else:
                oben.setText(0, f"＋ {name}  (neue Kamera)")
            for d in self.kameras_neu.get(name, []):
                it = QTreeWidgetItem([f"＋ {Path(d).name}   – {Path(d).parent}"])
                it.setData(1, Qt.UserRole, d)
                oben.addChild(it)
            self.baum.addTopLevelItem(oben)
            oben.setExpanded(True)

    def _pruefen(self):
        if not self.p:
            if not self.ziel.text() or not self.master_neu or not self.kameras_neu:
                QMessageBox.warning(self, "Neues Projekt", "Projektdatei, Pultton und mindestens eine Kamera angeben.")
                return
            if Path(self.ziel.text()).exists():
                QMessageBox.warning(self, "Neues Projekt", "Projektdatei existiert schon.")
                return
        elif not self.master_neu and not self.kameras_neu:
            QMessageBox.information(self, "Material hinzufügen", "Noch nichts ausgewählt.")
            return
        self.accept()

    def werte(self):
        return self.ziel.text(), list(self.master_neu), {n: list(d) for n, d in self.kameras_neu.items()}


class DriftDialog(QDialog):
    """Messergebnis der Drift; OK = Pultton angleichen."""

    def __init__(self, zeilen, gemeinsam, spanne, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pultton-Drift")
        self.resize(820, 420)
        v = QVBoxLayout(self)
        tab = QTableWidget(len(zeilen), 6)
        tab.setHorizontalHeaderLabels(["Kamera", "Clip", "Minuten", "Drift ppm", "Rest ms", "Fenster"])
        tab.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for r, z in enumerate(zeilen):
            for c, w in enumerate([z.kamera, z.teil, f"{z.minuten:.1f}",
                                   "–" if z.ppm is None else f"{z.ppm:+.0f}",
                                   "–" if z.rest_ms is None else f"{z.rest_ms:.1f}", str(z.fenster)]):
                tab.setItem(r, c, QTableWidgetItem(w))
        v.addWidget(tab, 1)
        einig = gemeinsam is not None and spanne <= max(60.0, 0.3 * abs(gemeinsam))
        if gemeinsam is None:
            text = "Keine Kamera lang genug messbar – kein Angleich möglich."
        elif abs(gemeinsam) < 20:
            text = f"Keine nennenswerte Drift ({gemeinsam:+.0f} ppm). Nichts zu tun."
        elif einig:
            sek = abs(gemeinsam) * 1e-6 * 3600
            text = (f"Die Kameras wandern gemeinsam um {gemeinsam:+.0f} ppm (Spannweite {spanne:.0f} ppm) – "
                    f"das spricht für die Uhr des Pultrekorders, etwa {sek:.2f} s pro Stunde. Angleichen spielt den "
                    f"Pultton minimal schneller bzw. langsamer ab; alle Lagen, Schnitte und Marker werden "
                    f"mitskaliert, automatisch platzierte Clips neu eingemessen.")
        else:
            text = (f"Die Kameras sind sich uneinig (Spannweite {spanne:.0f} ppm um {gemeinsam:+.0f} ppm). "
                    f"Ein gemeinsamer Angleich hilft dann nicht sicher – einzelne Kameras prüfen.")
        l = QLabel(text)
        l.setWordWrap(True)
        v.addWidget(l)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        if gemeinsam is not None and abs(gemeinsam) >= 20:
            ok = bb.addButton(f"Pultton um {gemeinsam:+.0f} ppm angleichen", QDialogButtonBox.AcceptRole)
            ok.setEnabled(True)
            ok.setAutoDefault(False)           # Standard ist Schließen – Angleichen nur bewusst
        bb.button(QDialogButtonBox.Cancel).setText("Schließen")
        bb.button(QDialogButtonBox.Cancel).setDefault(True)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)


def tastenname(folge):
    """Tastenkürzel deutsch, unabhängig von der Qt-Übersetzung."""
    text = folge.toString(QKeySequence.PortableText)
    for en, de in (("Ctrl", "Strg"), ("Shift", "Umschalt"), ("Del", "Entf"), ("Backspace", "Rücktaste"),
                   ("PgUp", "Bild↑"), ("PgDown", "Bild↓"), ("Home", "Pos1"), ("End", "Ende"), ("Space", "Leertaste"),
                   ("Left", "←"), ("Right", "→"), ("Up", "↑"), ("Down", "↓"), ("Return", "Enter"), ("Esc", "Esc"),
                   ("Ins", "Einfg")):
        text = text.replace(en, de)
    return text


KORB_TASTEN = {Qt.Key_Delete, Qt.Key_Backspace, Qt.Key_Up, Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter,
               Qt.Key_Tab, Qt.Key_Home, Qt.Key_End, Qt.Key_PageUp, Qt.Key_PageDown}


class _Zahlfeld(QSpinBox):
    """Ändert sich nicht beim Scrollen über die Tabelle – nur gezielt per Tastatur/Pfeil."""

    def wheelEvent(self, e):
        e.ignore()


class SyncBericht(QDialog):
    """Sync-Ergebnisse ansehen und Versätze bildweise korrigieren. Ändert
    nichts selbst: ``aenderungen`` = [(Teil, neuer Start in Frames)]."""

    def __init__(self, projekt, parent=None):
        super().__init__(parent)
        self.p = projekt
        self.aenderungen = []
        self.setWindowTitle("Sync-Bericht")
        self.resize(900, 360)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Versatz = Bild der Konzertzeit, auf dem das erste Bild des Clips liegt. "
                           "Güte > 3 und Streuung < ½ Bild sind gut. Korrektur bildweise möglich "
                           "(Rückgängig mit Strg+Z)."))
        zeilen = [(k, t) for k in projekt.kameras for t in k.teile]
        pult = sorted(projekt.master.teile, key=lambda t: t.versatz or 0) if len(projekt.master.teile) > 1 else []
        self.tab = QTableWidget(len(pult) + len(zeilen), 7)
        self.tab.setHorizontalHeaderLabels(["Kamera", "Datei", "Versatz (Bild)", "Zeit", "Güte",
                                            "Streuung ms", "Drift ppm"])
        self.tab.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.felder = []
        fps = float(projekt.fps)
        for z, t in enumerate(pult):
            werte = ["Pultton", Path(t.datei).name, "–" if t.versatz is None else f"{t.versatz * fps:.2f}",
                     "–" if t.versatz is None else zeitcode(round(t.versatz * fps), fps),
                     UEBERGANG.get(t.messung.get("methode"), t.messung.get("methode", "")),
                     str(t.messung.get("streuung_ms", "–")), ""]
            for sp, w in enumerate(werte):
                it = QTableWidgetItem(w)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.tab.setItem(z, sp, it)
        for z, (k, t) in enumerate(zeilen, len(pult)):
            s = t.sync or {}
            self.tab.setItem(z, 0, QTableWidgetItem(k.name))
            self.tab.setItem(z, 1, QTableWidgetItem(t.name))
            if t.versatz is None:
                self.tab.setItem(z, 2, QTableWidgetItem("im Korb"))
            else:
                feld = _Zahlfeld(minimum=-10_000_000, maximum=10_000_000)
                feld.setFocusPolicy(Qt.StrongFocus)
                feld.setValue(t.versatz_frames(projekt.fps))
                self.tab.setCellWidget(z, 2, feld)
                self.felder.append((t, feld, feld.value()))
            self.tab.setItem(z, 3, QTableWidgetItem("–" if t.versatz is None else zeitcode(
                t.versatz_frames(projekt.fps), fps)))
            for sp, key, fmt in ((4, "guete", "{:.1f}"), (5, "streuung_ms", "{:.2f}"), (6, "drift_ppm", "{:+.0f}")):
                wert = s.get(key)
                self.tab.setItem(z, sp, QTableWidgetItem("–" if wert is None else fmt.format(wert)))
            if s.get("methode") == "manuell":
                self.tab.item(z, 4).setText("manuell")
        v.addWidget(self.tab)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Korrekturen übernehmen")
        bb.button(QDialogButtonBox.Cancel).setText("Schließen")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def _ok(self):
        self.aenderungen = [(t, feld.value()) for t, feld, alt in self.felder if feld.value() != alt]
        self.accept()


def starten(projekt=None):
    import ctypes.util
    import os
    if os.environ.get("XDG_SESSION_TYPE", "x11") == "x11" and not ctypes.util.find_library("xcb-cursor") \
            and "LD_LIBRARY_PATH" not in os.environ:
        sys.exit("Qt braucht die Bibliothek libxcb-cursor0:\n  sudo apt install libxcb-cursor0")
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")      # libmpv bettet sich nur unter X11 ein
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Konzertschnitt")
    app.setStyle("Fusion")
    from PySide6.QtGui import QPalette, QColor
    pal = QPalette()
    for rolle, f in ((QPalette.Window, "#2b2b2b"), (QPalette.WindowText, "#e6e6e6"), (QPalette.Base, "#1f1f1f"),
                     (QPalette.AlternateBase, "#2b2b2b"), (QPalette.Text, "#e6e6e6"), (QPalette.Button, "#3a3a3a"),
                     (QPalette.ButtonText, "#e6e6e6"), (QPalette.Highlight, "#3d7bd9"),
                     (QPalette.HighlightedText, "#ffffff"), (QPalette.ToolTipBase, "#3a3a3a"),
                     (QPalette.ToolTipText, "#e6e6e6")):
        pal.setColor(rolle, QColor(f))
    app.setPalette(pal)
    from PySide6.QtCore import QLibraryInfo, QTranslator
    uebersetzer = QTranslator(app)
    if uebersetzer.load("qtbase_de", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(uebersetzer)          # Standardknöpfe deutsch (Abbrechen, Ja, Nein …)
    fenster = Hauptfenster()
    if QSettings("konzertschnitt", "konzertschnitt").value("vollbild", True, type=bool):
        fenster.vollbild_setzen(True)             # startet im Vollbild (F11 schaltet um)
    else:
        fenster.showMaximized()
    if projekt:
        QTimer.singleShot(0, lambda: fenster.oeffnen(projekt))
    sys.exit(app.exec())
