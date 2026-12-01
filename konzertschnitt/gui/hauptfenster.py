"""Hauptfenster: Video oben, darunter Bedienleiste, Zeitleiste und Bildlauf.

Drei Ansichten: Mosaik (alle Kameras), Programm (aktive Kamera groß,
Auslassungen werden übersprungen) und Schnittvorschau (nur das fertige
Video – Zeitleiste und Wiedergabe in der Zeit des fertigen Videos).

Speichern passiert automatisch (kurz nach jeder Änderung); Rückgängig hält
die Schnittentscheidungen der Sitzung vor.
"""

import copy
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox, QProgressBar,
                               QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
                               QToolButton, QVBoxLayout, QWidget)

from .. import kdenlive, proxy, sync
from ..projekt import Marker, Projekt
from .bedienleiste import Bedienleiste, Bildlauf
from .player import Player
from .zeitleiste import Zeitleiste, farbe, zeitcode

ZUSTAND = ("schnitt", "auslassungen", "marker", "anfang", "ende")


class _Arbeiter(QObject):
    """Führt eine lange Aufgabe im Hintergrund aus."""
    meldung = Signal(str)
    fortschritt = Signal(float)
    fertig = Signal(object)
    fehler = Signal(str)

    def __init__(self, aufgabe):
        super().__init__()
        self.aufgabe = aufgabe

    def los(self):
        try:
            self.fertig.emit(self.aufgabe(self))
        except Exception as e:                      # noqa: BLE001 – Fehler gehen an die GUI
            traceback.print_exc()
            self.fehler.emit(str(e))


class Hauptfenster(QMainWindow):
    def __init__(self):
        super().__init__()
        self.p: Projekt | None = None
        self.rueck, self.vor = [], []
        self.modus = "mosaik"          # "mosaik" | "programm" | "vorschau"
        self._edl = None               # behaltene Bereiche, die der Player gerade als EDL spielt
        self._job = None
        self.einstellungen = QSettings("konzertschnitt", "konzertschnitt")

        self.player = Player()
        self.player.setFocusPolicy(Qt.NoFocus)
        self.zeitleiste = Zeitleiste()
        self.bildlauf = Bildlauf(self.zeitleiste)
        self._aktionen()
        self.bedien = Bedienleiste(self)
        unten = QWidget()
        v = QVBoxLayout(unten)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.bedien)
        v.addWidget(self.zeitleiste, 1)
        v.addWidget(self.bildlauf)
        teiler = QSplitter(Qt.Vertical)
        teiler.addWidget(self.player)
        teiler.addWidget(unten)
        teiler.setStretchFactor(0, 3)
        teiler.setStretchFactor(1, 1)
        self.setCentralWidget(teiler)
        self.zeitleiste.ansichtGeaendert.connect(self._zeitleiste_ansicht)
        self.bedien.zoomGewaehlt.connect(lambda ppf: self.zeitleiste.zoom_setzen(ppf))

        self.zeitleiste.positionGewaehlt.connect(self.springen)
        self.zeitleiste.vorAenderung.connect(self._merken)
        self.zeitleiste.geaendert.connect(self._geaendert)
        self.zeitleiste.spurUmschalten.connect(self._spur_umschalten)
        self.zeitleiste.kameraGewaehlt.connect(self._kamera_fuer_abschnitt)

        self.status_pos = QLabel()
        self.status_fortschritt = QProgressBar()
        self.status_fortschritt.setMaximumWidth(220)
        self.status_fortschritt.hide()
        self.statusBar().addPermanentWidget(self.status_fortschritt)
        self.statusBar().addPermanentWidget(self.status_pos)

        self._speichern_timer = QTimer(self, singleShot=True, interval=1500, timeout=self._speichern)
        self._takt = QTimer(self, interval=40, timeout=self._tick)
        self._takt.start()

        self.resize(1400, 900)
        self._titel()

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
        self.a_speichern = a("&Speichern", self._speichern, "Ctrl+S")
        self.a_kdenlive = a("Als &Kdenlive exportieren …", self.kdenlive_export, "Ctrl+E",
                            "Schnitt als .kdenlive – zum Feinschliff in Kdenlive")
        self.a_roh = a("Rohspuren als Kdenlive …", lambda: self.kdenlive_export(roh=True),
                       tip="Alle Kameras synchron und ungeschnitten – zum Arbeiten wie bisher")
        self.a_render = a("&Rendern …", self.rendern_dialog, "Ctrl+R")
        self.a_vorschau = a("Vorschau rendern (klein) …", lambda: self.rendern_dialog(vorschau=True))
        self.a_ende = a("&Beenden", self.close, "Ctrl+Q")

        self.a_rueck = a("&Rückgängig", self.rueckgaengig, "Ctrl+Z")
        self.a_vor = a("&Wiederholen", self.wiederholen, ["Ctrl+Shift+Z", "Ctrl+Y"])
        self.a_schnitt = a("&Schnitt hier", self.schneiden, "C", "Schnitt durch alle Spuren am Abspielkopf")
        self.a_schnitt_weg = a("Schnitt &entfernen", self.schnitt_entfernen, ["Del", "Backspace"],
                               "Schnitt am Beginn des aktuellen Abschnitts entfernen")
        self.a_rein = a("Bereich-Anfang (In)", lambda: self._auswahl_setzen(0), "I")
        self.a_raus = a("Bereich-Ende (Out)", lambda: self._auswahl_setzen(1), "O")
        self.a_auslassen = a("Bereich &auslassen", lambda: self.auslassen(False), "X",
                             "Markierten Bereich herausschneiden – Ton wird übergeblendet")
        self.a_auslassen_s = a("Bereich auslassen mit &Schwarzblende", lambda: self.auslassen(True), "Shift+X",
                               "z. B. Halbzeit")
        self.a_wieder = a("Auslassung &wiederherstellen", self.wiederherstellen, "U")
        self.a_marker = a("Lied-&Marker …", self.marker_setzen, "M")
        self.a_anfang = a("Video&anfang hier", lambda: self._grenze("anfang"), "[")
        self.a_endeh = a("Video&ende hier", lambda: self._grenze("ende"), "]")
        self.a_einst = a("Projekt&einstellungen …", self.einstellungen_dialog)

        self.a_play = a("Abspielen/Pause", self.player_umschalten, "Space")
        self.a_bild_zurueck = a("Bild zurück", lambda: self._schritt(-1), "Left")
        self.a_bild_vor = a("Bild vor", lambda: self._schritt(1), "Right")
        a("1 s zurück", lambda: self._schritt(-int(self._fps())), "Shift+Left")
        a("1 s vor", lambda: self._schritt(int(self._fps())), "Shift+Right")
        a("10 s zurück", lambda: self._schritt(-10 * int(self._fps())), "Alt+Left")
        a("10 s vor", lambda: self._schritt(10 * int(self._fps())), "Alt+Right")
        self.a_schnitt_zurueck = a("Vorheriger Schnitt", lambda: self._schnitt_springen(-1), "Ctrl+Left")
        self.a_schnitt_vor = a("Nächster Schnitt", lambda: self._schnitt_springen(1), "Ctrl+Right")
        self.a_anfang_springen = a("Zum Anfang", self._zum_anfang, "Home")
        self.a_ende_springen = a("Zum Ende", self._zum_ende, "End")
        gruppe = QActionGroup(self)
        self.a_mosaik = a("&Mosaik (alle Kameras)", lambda: self.modus_setzen("mosaik"), "F2")
        self.a_programm = a("&Programm (aktive Kamera)", lambda: self.modus_setzen("programm"), "F3")
        self.a_vorschau_modus = a("&Schnittvorschau (nur das fertige Video)", lambda: self.modus_setzen("vorschau"),
                                  ["V", "F4"])
        for x in (self.a_mosaik, self.a_programm, self.a_vorschau_modus):
            x.setCheckable(True)
            gruppe.addAction(x)
        self.a_mosaik.setChecked(True)
        self.a_tab = a("Mosaik ↔ Programm", lambda: self.modus_setzen(
            "programm" if self.modus == "mosaik" else "mosaik"), "Tab")
        self.a_zoom_rein = a("Hineinzoomen", lambda: self.zeitleiste.zoomen(1.5), ["+", "="])
        self.a_zoom_raus = a("Herauszoomen", lambda: self.zeitleiste.zoomen(1 / 1.5), "-")
        self.a_zoom_alles = a("Ganzes Konzert zeigen", self.zeitleiste.alles_zeigen, "Ctrl+0")

        self.a_sync = a("Fehlende Teile &synchronisieren", lambda: self.synchronisieren(False))
        self.a_sync_alle = a("Alle Teile neu synchronisieren", lambda: self.synchronisieren(True))
        self.a_sync_bericht = a("Sync-&Bericht / manuell korrigieren …", self.sync_bericht)
        self.a_pruefen = a("&Dateien prüfen (externe Bearbeitung) …", self.dateien_pruefen)
        self.a_proxy = a("Mosaik-Proxy neu erzeugen", lambda: self.proxy_erzeugen(neu=True))
        self.a_hilfe = a("&Tastenkürzel", self.hilfe, "F1")

        mb = self.menuBar()
        m = mb.addMenu("&Datei")
        for x in (self.a_neu, self.a_oeffnen, self.a_speichern, None, self.a_kdenlive, self.a_roh, None,
                  self.a_render, self.a_vorschau, None, self.a_ende):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("&Bearbeiten")
        for x in (self.a_rueck, self.a_vor, None, self.a_schnitt, self.a_schnitt_weg, None, self.a_rein,
                  self.a_raus, self.a_auslassen, self.a_auslassen_s, self.a_wieder, None, self.a_marker,
                  self.a_anfang, self.a_endeh, None, self.a_einst):
            m.addSeparator() if x is None else m.addAction(x)
        self.m_kamera = mb.addMenu("&Kamera")
        m = mb.addMenu("&Sync")
        for x in (self.a_sync, self.a_sync_alle, self.a_sync_bericht, None, self.a_pruefen, self.a_proxy):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("&Ansicht")
        for x in (self.a_mosaik, self.a_programm, self.a_vorschau_modus, self.a_tab, None,
                  self.a_zoom_rein, self.a_zoom_raus, self.a_zoom_alles):
            m.addSeparator() if x is None else m.addAction(x)
        mb.addMenu("&Hilfe").addAction(self.a_hilfe)

        for akt in list(self.actions()):
            if akt.shortcut().toString():
                akt.setToolTip(f"{akt.text().replace('&', '')}  ({akt.shortcut().toString()})")
        for akt, kurz in ((self.a_oeffnen, "Öffnen …"), (self.a_kdenlive, "Kdenlive …"), (self.a_render, "Rendern …"),
                          (self.a_rueck, "↶"), (self.a_vor, "↷")):
            akt.setIconText(kurz)
        self.leiste = self.addToolBar("Projekt")
        self.leiste.setObjectName("projekt")
        for x in (self.a_oeffnen, None, self.a_rueck, self.a_vor, None, self.a_kdenlive, self.a_render):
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
                          f"Schnitt am Abspielkopf, ab hier {k.name}")
            akt.setToolTip(f"Ab hier {k.name} oben (Taste {i + 1}; Strg+{i + 1}: ganzer Abschnitt)")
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
        for b in self.leiste.findChildren(QToolButton):
            b.setFocusPolicy(Qt.NoFocus)

    # ================= Projekt laden/speichern =================

    def oeffnen(self, pfad):
        try:
            p = Projekt.laden(pfad)
        except Exception as e:                      # noqa: BLE001
            QMessageBox.critical(self, "Öffnen", f"{pfad}:\n{e}")
            return
        self.player.pause()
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
        offen = [t for k in p.kameras for t in k.teile if t.versatz is None]
        if offen:
            self.statusBar().showMessage(f"{len(offen)} Teile noch nicht synchron – Sync › Fehlende synchronisieren")
            self.synchronisieren(False)
        else:
            self._proxy_laden()

    def _proxy_laden(self):
        if not proxy.aktuell(self.p):
            self.proxy_erzeugen()
            return
        pos = self.zeitleiste.position
        if self.modus == "vorschau":
            self._edl = self.p.behaltene_bereiche()
            start = self.p.master_zu_ausgabe(pos)
            start = self.zeitleiste.achse.zu_achse(pos) if start is None else start
        else:
            self._edl, start = None, pos
        self.player.laden(proxy.mosaik_pfad(self.p), self.p.fps, [k.name for k in self.p.kameras],
                          bereiche=self._edl, start=start)
        self._ansicht(pos, erzwingen=True)

    def _speichern(self):
        if self.p:
            self.p.speichern()
            self._titel()

    def _titel(self):
        name = self.p.pfad.name if self.p else "kein Projekt"
        self.setWindowTitle(f"Konzertschnitt – {name}")

    def neu_dialog(self):
        d = NeuDialog(self)
        if d.exec() != QDialog.Accepted:
            return
        ziel, master, kameras = d.werte()

        def aufgabe(arb):
            p = Projekt.neu(master, kameras, basis=Path(ziel).parent, meldung=arb.meldung.emit)
            p.pfad = Path(ziel)
            p.speichern()
            return p.pfad
        self._hintergrund("Projekt anlegen", aufgabe, lambda pfad: self.oeffnen(pfad))

    def oeffnen_dialog(self):
        pfad, _ = QFileDialog.getOpenFileName(self, "Projekt öffnen", self.einstellungen.value("zuletzt", ""),
                                              "Konzertschnitt-Projekt (*.json)")
        if pfad:
            self.oeffnen(pfad)

    # ================= Hintergrundjobs =================

    def _hintergrund(self, titel, aufgabe, danach=None):
        if self._job:
            QMessageBox.information(self, titel, "Es läuft noch eine andere Aufgabe.")
            return
        thread = QThread(self)
        arb = _Arbeiter(aufgabe)
        arb.moveToThread(thread)
        thread.started.connect(arb.los)
        # Ziele sind Methoden dieses Fensters → Qt stellt sie im GUI-Thread zu
        arb.meldung.connect(self._job_meldung)
        arb.fortschritt.connect(self._job_fortschritt)
        arb.fertig.connect(self._job_fertig)
        arb.fehler.connect(self._job_fehler)
        self.status_fortschritt.setRange(0, 1000)
        self.status_fortschritt.setValue(0)
        self.status_fortschritt.setFormat(f"{titel} %p%")
        self.status_fortschritt.show()
        self._job = (thread, arb, titel, danach)
        thread.start()

    def _job_meldung(self, text):
        self.statusBar().showMessage(text)

    def _job_fortschritt(self, anteil):
        self.status_fortschritt.setValue(int(anteil * 1000))

    def _job_ende(self):
        thread, arb, titel, danach = self._job
        thread.quit()
        thread.wait()
        self._job = None
        self.status_fortschritt.hide()
        return titel, danach

    def _job_fertig(self, ergebnis):
        titel, danach = self._job_ende()
        self.statusBar().showMessage(f"{titel}: fertig", 5000)
        if danach:
            danach(ergebnis)

    def _job_fehler(self, fehler):
        titel, _ = self._job_ende()
        QMessageBox.critical(self, titel, fehler)

    def synchronisieren(self, alle):
        if not self.p:
            return
        p = self.p

        def aufgabe(arb):
            return sync.projekt_synchronisieren(p, nur_fehlende=not alle, meldung=arb.meldung.emit)

        def danach(ergebnisse):
            p.speichern()
            self.zeitleiste.projekt_setzen(p, sync.huellkurve_laden(p))
            warn = [f"{k.name} {t.datei}: {w}" for k, t, e in ergebnisse for w in e.warnungen(float(p.fps))]
            if warn:
                QMessageBox.warning(self, "Sync", "Bitte prüfen (Sync › Bericht):\n\n" + "\n".join(warn))
            self._proxy_laden()
        self._hintergrund("Synchronisieren", aufgabe, danach)

    def proxy_erzeugen(self, neu=False):
        if not self.p:
            return
        p = self.p
        self.player.pause()
        self._hintergrund("Mosaik-Proxy", lambda arb: proxy.mosaik_erzeugen(
            p, neu=neu, fortschritt=arb.fortschritt.emit, meldung=arb.meldung.emit),
            lambda _: self._proxy_laden())

    def kdenlive_export(self, roh=False):
        if not self.p:
            return
        vorschlag = str(self.p.basis / ("Rohspuren.kdenlive" if roh else "Schnitt.kdenlive"))
        pfad, _ = QFileDialog.getSaveFileName(self, "Kdenlive-Export", vorschlag, "Kdenlive (*.kdenlive)")
        if not pfad:
            return
        self._luecken_warnen()
        p = self.p
        self._hintergrund("Kdenlive-Export", lambda arb: kdenlive.exportieren(p, pfad, rohspuren=roh))

    def rendern_dialog(self, vorschau=False):
        if not self.p:
            return
        vorschlag = str(self.p.basis / ("Vorschau.mp4" if vorschau else f"{self.p.pfad.stem}.mp4"))
        pfad, _ = QFileDialog.getSaveFileName(self, "Rendern", vorschlag, "Video (*.mp4)")
        if not pfad:
            return
        self._luecken_warnen()
        p = self.p
        self._hintergrund("Rendern", lambda arb: kdenlive.rendern(
            p, pfad, vorschau=vorschau, meldung=arb.meldung.emit, fortschritt=arb.fortschritt.emit))

    def _luecken_warnen(self):
        l = self.p.luecken()
        if l:
            text = "\n".join(f"{k}: {zeitcode(v, self._fps())} – {zeitcode(b, self._fps())}" for v, b, k in l[:15])
            QMessageBox.warning(self, "Lücken", "Hier hat die gewählte Kamera kein Material (wird schwarz):\n\n" + text)

    # ================= Wiedergabe =================

    def _fps(self):
        return float(self.p.fps) if self.p else 25.0

    def _player_master(self):
        """Abspielposition des Players als Master-Frame."""
        f = self.player.frame()
        return self.p.ausgabe_zu_master(f) if self._edl is not None else f

    def springen(self, frame):
        if not self.p:
            return
        frame = max(0, min(int(frame), self.p.master_frames - 1))
        if self._edl is not None:
            ziel = self.p.master_zu_ausgabe(frame)
            if ziel is None:                    # ausgelassen → an die Fuge
                ziel = self.zeitleiste.achse.zu_achse(frame)
                frame = self.p.ausgabe_zu_master(ziel)
            self.player.springen(ziel)
        else:
            self.player.springen(frame)
        self.zeitleiste.position_setzen(frame, folgen=False)
        self._ansicht(frame)

    def _zum_anfang(self):
        if self.p:
            self.springen(self.p.behaltene_bereiche()[0][0] if self.modus == "vorschau" else 0)

    def _zum_ende(self):
        if self.p:
            self.springen(self.p.ende_frame - 1 if self.modus == "vorschau" else self.p.master_frames - 1)

    def _schritt(self, n):
        if not self.p:
            return
        self.player.pause()
        if self.modus == "vorschau":
            o = self.zeitleiste.achse.zu_achse(self.zeitleiste.position) + n
            self.springen(self.p.ausgabe_zu_master(max(0, o)))
        else:
            self.springen(self.zeitleiste.position + n)

    def player_umschalten(self):
        if self.p and self.modus == "programm" and not self.player.spielt:
            a = self.p.auslassung_bei(self.zeitleiste.position)
            if a:
                self.springen(a.bis)
        self.player.abspielen_umschalten()

    def modus_setzen(self, modus):
        alt = self.modus
        self.modus = modus
        {"mosaik": self.a_mosaik, "programm": self.a_programm, "vorschau": self.a_vorschau_modus}[modus].setChecked(True)
        if not self.p:
            return
        if (alt == "vorschau") != (modus == "vorschau"):
            spielte = self.player.spielt
            self.zeitleiste.vorschau_setzen(modus == "vorschau")
            self._proxy_laden()
            if spielte:
                QTimer.singleShot(200, self.player.abspielen_umschalten)
        self._ansicht(self.zeitleiste.position, erzwingen=True)

    def _tick(self):
        self._ticks = getattr(self, "_ticks", 0) + 1
        self.bedien.spielt(self.player.spielt)
        if self.p and not self.player.spielt and self._ticks % 25 == 0:
            self._ansicht(self.zeitleiste.position, erzwingen=True)   # Overlay nach Größenänderung
        if not self.p or not self.player.spielt:
            return
        f = self._player_master()
        if self.modus == "programm":
            a = self.p.auslassung_bei(f)
            if a:                                   # Programm: Ausgelassenes überspringen
                self.springen(a.bis)
                return
            if f >= self.p.ende_frame:
                self.player.pause()
        self.zeitleiste.position_setzen(f)
        self._ansicht(f)

    def _ansicht(self, frame, erzwingen=False):
        namen = [k.name for k in self.p.kameras]
        kam = self.p.kamera_bei(frame)
        idx = namen.index(kam) if kam in namen else -1
        ohne = self.p.teil_bei(kam, frame) is None
        if erzwingen:
            self.player._letzte = None
        if self.modus == "vorschau":
            versteckt = idx >= 0 and not self.p.kameras[idx].sichtbar
            dunkel = 1.0 if (ohne or versteckt) else 1.0 - self.p.helligkeit_bei(frame)
            self.player.ansicht(idx, True, "", sauber=True, dunkel=dunkel)
        else:
            hinweis = ""
            if self.p.ausgelassen(frame):
                hinweis = "ausgelassen"
            elif ohne:
                hinweis = f"{kam}: kein Material"
            self.player.ansicht(idx, self.modus == "programm", hinweis)
        fps = self._fps()
        if self.modus == "vorschau":
            self.bedien.zeit.setText(self._ausgabe_text(frame))
            self.bedien.info.setText(f"/ {zeitcode(self.p.ausgabe_frames(), fps)[:-3]}  {kam}")
        else:
            self.bedien.zeit.setText(zeitcode(frame, fps))
            self.bedien.info.setText(kam)
        self.status_pos.setText(f"Master {zeitcode(frame, fps)}  │  oben: {kam}  │  "
                                f"Video {self._ausgabe_text(frame)} von {zeitcode(self.p.ausgabe_frames(), fps)}")

    def _zeitleiste_ansicht(self):
        z = self.zeitleiste
        self.bedien.zoom_anzeigen(z.ppf, z.ppf_min)
        self.bildlauf.anzeigen()

    def _ausgabe_text(self, frame):
        a = self.p.master_zu_ausgabe(frame)
        return "– (ausgelassen)" if a is None else zeitcode(a, self._fps())

    # ================= Schnitt =================

    def _merken(self):
        if not self.p:
            return
        self.rueck.append(self._zustand())
        self.rueck = self.rueck[-500:]
        self.vor.clear()

    def _zustand(self):
        z = {k: copy.deepcopy(getattr(self.p, k)) for k in ZUSTAND}
        z["spuren"] = [(k.sichtbar, k.ton) for k in self.p.kameras] + [self.p.master.stumm]
        return z

    def _herstellen(self, z):
        for k in ZUSTAND:
            setattr(self.p, k, copy.deepcopy(z[k]))
        *kams, stumm = z["spuren"]
        for k, (s, t) in zip(self.p.kameras, kams):
            k.sichtbar, k.ton = s, t
        self.p.master.stumm = stumm
        self._geaendert()

    def rueckgaengig(self):
        if self.p and self.rueck:
            self.vor.append(self._zustand())
            self._herstellen(self.rueck.pop())

    def wiederholen(self):
        if self.p and self.vor:
            self.rueck.append(self._zustand())
            self._herstellen(self.vor.pop())

    def _geaendert(self):
        self.zeitleiste.neu_berechnen()
        if self.p and self._edl is not None and self._edl != self.p.behaltene_bereiche():
            self._proxy_laden()                  # Schnittvorschau: neue Schnittliste
        if self.p:
            self._ansicht(self.zeitleiste.position, erzwingen=True)
        self._speichern_timer.start()
        self.setWindowTitle(f"Konzertschnitt – {self.p.pfad.name} *" if self.p else "Konzertschnitt")

    def kamera_ab_hier(self, name):
        """Zahlentaste: Schnitt am Abspielkopf, ab hier liegt die Kamera oben.
        Geht auch während der Wiedergabe (Live-Umschnitt)."""
        if not self.p:
            return
        self._merken()
        f = self._player_master() if self.player.spielt else self.zeitleiste.position
        self.p.schneiden(f, name)
        self._geaendert()

    def _kamera_fuer_abschnitt(self, frame, name):
        if not self.p:
            return
        self._merken()
        self.p.kamera_setzen(frame, name)
        self._geaendert()

    def schneiden(self):
        if self.p:
            self._merken()
            self.p.schneiden(self.zeitleiste.position)
            self._geaendert()

    def schnitt_entfernen(self):
        if not self.p:
            return
        i = self.p.abschnitt_index(self.zeitleiste.position)
        # Schnitt genau am Abspielkopf oder am Beginn des aktuellen Abschnitts
        if i > 0:
            self._merken()
            self.p.schnitt_loeschen(i)
            self._geaendert()

    def _schnitt_springen(self, richtung):
        if not self.p:
            return
        pos = self.zeitleiste.position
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
        self._merken()
        self.p.auslassen(von, bis, schwarz)
        self.zeitleiste.auswahl = None
        self._geaendert()

    def wiederherstellen(self):
        if self.p and self.p.auslassung_bei(self.zeitleiste.position):
            self._merken()
            self.p.wiederherstellen(self.zeitleiste.position)
            self._geaendert()

    def marker_setzen(self):
        if not self.p:
            return
        nr = len(self.p.marker) + 1
        titel, ok = QInputDialog.getText(self, "Lied-Marker", "Titel (z. B. „01 Strong (London Grammar)“):",
                                         text=f"{nr:02d} ")
        if ok and titel.strip():
            self._merken()
            self.p.marker.append(Marker(self.zeitleiste.position, titel.strip()))
            self.p.marker.sort(key=lambda m: m.bei)
            self._geaendert()

    def _grenze(self, art):
        if not self.p:
            return
        self._merken()
        setattr(self.p, art, self.zeitleiste.position)
        self._geaendert()

    def _spur_umschalten(self, name, was):
        self._merken()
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
            self.p.ton_blende, self.p.schwarz_blende = ton.value(), schw.value()
            self.p.anfang_schwarz, self.p.ende_schwarz = anf.isChecked(), end.isChecked()
            for k in self.p.kameras:
                k.lautstaerke_db = lautst[k.name].value()
            self._geaendert()

    def sync_bericht(self):
        if not self.p:
            return
        d = SyncBericht(self.p, self)
        if d.exec() == QDialog.Accepted and d.geaendert:
            self.p.speichern()
            self.zeitleiste.update()
            self.proxy_erzeugen()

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
            self.p.aenderungen_uebernehmen()
            self.p.speichern()
            self.proxy_erzeugen()

    def hilfe(self):
        QMessageBox.information(self, "Tastenkürzel", HILFE)

    def closeEvent(self, e):
        if self._job:
            if QMessageBox.question(self, "Beenden", "Eine Aufgabe läuft noch. Trotzdem beenden?") != QMessageBox.Yes:
                e.ignore()
                return
        self._speichern()
        self.player.schliessen()
        super().closeEvent(e)


HILFE = """Leertaste – Abspielen/Pause
1 … 9 – ab hier Kamera n (Schnitt am Abspielkopf, auch beim Abspielen)
Strg+1 … 9 – Kamera n für den ganzen aktuellen Abschnitt
Doppelklick auf Kamerazeile – diese Kamera hier nach oben
C – Schnitt hier (gleiche Kamera)
Entf – Schnitt am Beginn des Abschnitts entfernen
Schnittlinie ziehen – Clip verlängern/kürzen (bleibt synchron)

I / O oder Umschalt+Ziehen – Bereich markieren
X – Bereich auslassen (Ton wird übergeblendet)
Umschalt+X – auslassen mit Schwarzblende (Halbzeit)
U – Auslassung unter dem Abspielkopf wiederherstellen
[ / ] – Videoanfang/-ende setzen
M – Lied-Marker

← / → – ein Bild, Umschalt: 1 s, Alt: 10 s
Strg+← / → – vorheriger/nächster Schnitt
F2 / F3 / V – Mosaik / Programm / Schnittvorschau (nur das fertige Video),
Tab – Mosaik ↔ Programm
Mausrad oder mittlere Maustaste ziehen – Zeitleiste verschieben
Strg+Mausrad, + / − oder Zoomregler – Zoom, Strg+0 – ganzes Konzert
Strg+Z / Strg+Umschalt+Z – Rückgängig / Wiederholen

Gespeichert wird automatisch."""


class NeuDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Neues Projekt")
        self.resize(700, 480)
        v = QVBoxLayout(self)
        f = QFormLayout()
        self.ziel = QLineEdit()
        b = QPushButton("…")
        b.clicked.connect(self._ziel)
        h = QHBoxLayout()
        h.addWidget(self.ziel)
        h.addWidget(b)
        f.addRow("Projektdatei", h)
        self.master = QLineEdit()
        b2 = QPushButton("…")
        b2.clicked.connect(self._master)
        h2 = QHBoxLayout()
        h2.addWidget(self.master)
        h2.addWidget(b2)
        f.addRow("Master-Ton (Mischpult)", h2)
        v.addLayout(f)
        v.addWidget(QLabel("Kameras (jede Datei = ein Teil, wird einzeln synchronisiert; "
                           "AVCHD-Folgedateien vorher mit „ks mux“ zusammenfügen):"))
        self.liste = QListWidget()
        v.addWidget(self.liste)
        h3 = QHBoxLayout()
        plus = QPushButton("Kamera hinzufügen …")
        plus.clicked.connect(self._kamera)
        minus = QPushButton("Entfernen")
        minus.clicked.connect(lambda: self._entfernen())
        h3.addWidget(plus)
        h3.addWidget(minus)
        h3.addStretch()
        v.addLayout(h3)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._pruefen)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.kameras = {}

    def _ziel(self):
        p, _ = QFileDialog.getSaveFileName(self, "Projektdatei", "projekt.json", "Projekt (*.json)")
        if p:
            self.ziel.setText(p if p.endswith(".json") else p + ".json")

    def _master(self):
        p, _ = QFileDialog.getOpenFileName(self, "Master-Ton", "", "Ton (*.wav *.flac *.mp3 *.m4a *.aif *.aiff);;Alle (*)")
        if p:
            self.master.setText(p)

    def _kamera(self):
        name, ok = QInputDialog.getText(self, "Kamera", "Name (z. B. Hand, Seite, Totale):")
        if not ok or not name.strip():
            return
        dateien, _ = QFileDialog.getOpenFileNames(self, f"Dateien von {name}", "",
                                                  "Video (*.mts *.MTS *.m2ts *.ts *.mp4 *.MP4 *.mov *.MOV *.mkv);;Alle (*)")
        if dateien:
            self.kameras[name.strip()] = dateien
            self._zeigen()

    def _entfernen(self):
        z = self.liste.currentRow()
        if z >= 0:
            del self.kameras[list(self.kameras)[z]]
            self._zeigen()

    def _zeigen(self):
        self.liste.clear()
        for n, d in self.kameras.items():
            self.liste.addItem(f"{n}: " + ", ".join(Path(x).name for x in d))

    def _pruefen(self):
        if not self.ziel.text() or not self.master.text() or not self.kameras:
            QMessageBox.warning(self, "Neues Projekt", "Projektdatei, Master-Ton und mindestens eine Kamera angeben.")
            return
        if Path(self.ziel.text()).exists():
            QMessageBox.warning(self, "Neues Projekt", "Projektdatei existiert schon.")
            return
        self.accept()

    def werte(self):
        return self.ziel.text(), self.master.text(), self.kameras


class SyncBericht(QDialog):
    """Sync-Ergebnisse ansehen und Versätze bildweise korrigieren."""

    def __init__(self, projekt, parent=None):
        super().__init__(parent)
        self.p = projekt
        self.geaendert = False
        self.setWindowTitle("Sync-Bericht")
        self.resize(900, 360)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Versatz = Master-Bild, auf dem das erste Bild des Teils liegt. "
                           "Güte > 3 und Streuung < ½ Bild sind gut. Korrektur bildweise möglich."))
        zeilen = [(k, t) for k in projekt.kameras for t in k.teile]
        self.tab = QTableWidget(len(zeilen), 7)
        self.tab.setHorizontalHeaderLabels(["Kamera", "Datei", "Versatz (Bild)", "Zeit", "Güte",
                                            "Streuung ms", "Drift ppm"])
        self.tab.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.spins = []
        for z, (k, t) in enumerate(zeilen):
            s = t.sync or {}
            self.tab.setItem(z, 0, QTableWidgetItem(k.name))
            self.tab.setItem(z, 1, QTableWidgetItem(Path(t.datei).name))
            spin = QSpinBox(minimum=-10_000_000, maximum=10_000_000)
            spin.setValue(t.versatz_frames(projekt.fps) or 0)
            self.tab.setCellWidget(z, 2, spin)
            self.spins.append((t, spin, spin.value()))
            self.tab.setItem(z, 3, QTableWidgetItem("–" if t.versatz is None else zeitcode(
                t.versatz_frames(projekt.fps), float(projekt.fps))))
            for sp, key, fmt in ((4, "guete", "{:.1f}"), (5, "streuung_ms", "{:.2f}"), (6, "drift_ppm", "{:+.0f}")):
                wert = s.get(key)
                self.tab.setItem(z, sp, QTableWidgetItem("–" if wert is None else fmt.format(wert)))
            if s.get("methode") == "manuell":
                self.tab.item(z, 4).setText("manuell")
        v.addWidget(self.tab)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def _ok(self):
        for t, spin, alt in self.spins:
            if spin.value() != alt:
                t.versatz = spin.value() / float(self.p.fps)
                t.sync = {**(t.sync or {}), "methode": "manuell"}
                self.geaendert = True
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
    fenster = Hauptfenster()
    fenster.show()
    if projekt:
        QTimer.singleShot(0, lambda: fenster.oeffnen(projekt))
    sys.exit(app.exec())
