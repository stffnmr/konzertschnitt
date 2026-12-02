"""Hauptfenster: oben zwei Monitore, darunter Bedienleiste, Zeitleiste und Bildlauf.

* Programmmonitor (rechts): Inhalt der Wiedergabespur – das fertige Video.
* Quellmonitor (links): Mosaik aller Kameras (Klick auf eine Kachel = Kamera
  ab hier) oder die gewählte Spur; beim Schnitte-Bearbeiten das letzte Bild
  vor dem Schnitt („Aus“), das Programm zeigt das erste danach („Ein“).
* Schnittvorschau (V): Zeitleiste und Wiedergabe in der Zeit des fertigen
  Videos, Auslassungen zusammengeschoben.
* Schnittmodus solange Strg gedrückt ist; mit Alt dazu eine eigene
  Schnittmarke, die der Maus bildgenau folgt.

Speichern passiert automatisch (kurz nach jeder Änderung); Rückgängig hält
die Schnittentscheidungen der Sitzung vor.
"""

import copy
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QKeySequence
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar,
                               QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import kdenlive, proxy, sync
from ..projekt import Marker, Projekt
from .bedienleiste import Bedienleiste, Bildlauf
from .player import Player
from .zeitleiste import PPF_TRIM, Zeitleiste, farbe, zeitcode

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
        self.vorschau = False          # Schnittvorschau: Zeitleiste/Wiedergabe in der Zeit des fertigen Videos
        self.mosaik = True             # Quellmonitor: Mosaik (alle Kameras) oder gewählte Spur
        self.quelle_an = True          # Quellmonitor überhaupt zeigen (spart Rechenzeit)
        self.trimmen = False           # Schnitte bearbeiten
        self.schneidemodus = False     # Strg gedrückt
        self.schnittmarke = None       # Strg+Alt: Master-Frame der Schnittmarke
        self._tasten = set()           # gerade gedrückte Strg/Alt
        self._halt_bei = None          # „Schnitt ansehen“: hier anhalten (Master-Frame)
        self._zoom_vorher = None
        self._edl = None               # behaltene Bereiche, die die Player gerade als EDL spielen
        self._job = None
        self._ticks = 0
        self.einstellungen = QSettings("konzertschnitt", "konzertschnitt")

        self.quelle = Player(ton=False)
        self.programm = Player()
        for pl in (self.quelle, self.programm):
            pl.setFocusPolicy(Qt.NoFocus)
        self.quelle.kachelGeklickt.connect(self._kachel)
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
        self.monitore = QSplitter(Qt.Horizontal)
        self.monitore.addWidget(self.quelle)
        self.monitore.addWidget(self.programm)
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

        self.status_pos = QLabel()
        self.status_fortschritt = QProgressBar()
        self.status_fortschritt.setMaximumWidth(220)
        self.status_fortschritt.hide()
        self.statusBar().addPermanentWidget(self.status_fortschritt)
        self.statusBar().addPermanentWidget(self.status_pos)

        self._speichern_timer = QTimer(self, singleShot=True, interval=1500, timeout=self._speichern)
        self._takt = QTimer(self, interval=40, timeout=self._tick)
        self._takt.start()
        QApplication.instance().installEventFilter(self)

        self.resize(1400, 900)
        self._titel()

    def _player(self):
        return (self.programm, self.quelle)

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
        self.a_vorschau = a("Vorschau rendern (klein) …", lambda: self.rendern_dialog(vorschau=True))
        self.a_ende = a("&Beenden", self.close, "Ctrl+Q")

        self.a_rueck = a("&Rückgängig", self.rueckgaengig, "Ctrl+Z")
        self.a_vor = a("&Wiederholen", self.wiederholen, ["Ctrl+Shift+Z", "Ctrl+Y"])
        self.a_schnitt = a("&Schnitt hier", self.schnitt_setzen, ["C", "Ctrl+C", "Ctrl+Alt+C"],
                           "Schnitt durch alle Spuren am Abspielkopf (mit Strg+Alt: an der Schnittmarke)")
        self.a_schnitt_weg = a("Schnitt &entfernen", self.schnitt_entfernen, ["Del", "Backspace"],
                               "Gewählten Schnitt bzw. Schnitt am Beginn des aktuellen Abschnitts entfernen")
        self.a_hoch = a("Gewählte Spur in die &Wiedergabe", self._gewaehlte_hoch, ["Return", "Enter"],
                        "Clip der gewählten Spur unter dem Abspielkopf in die Wiedergabespur")
        self.a_leer = a("Ab hier &schwarz (Wiedergabe leer)", lambda: self.kamera_ab_hier(None), "0",
                        "Schnitt am Abspielkopf, die Kamera geht nach Hause")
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
        self.a_trim = a("Schnitte &bearbeiten", lambda an: self.trimmen_setzen(an), "T",
                        "Schnitte bildgenau verschieben: Anfasser ziehen oder ←/→")
        self.a_trim.setCheckable(True)
        a("Schnitte bearbeiten beenden", lambda: self.trimmen and self.trimmen_setzen(False), "Esc")

        fps = lambda: int(self._fps())                                  # noqa: E731
        self.a_play = a("Abspielen/Pause", self.player_umschalten, "Space")
        self.a_bild_zurueck = a("Bild zurück", lambda: self._schritt(-1, -1), "Left")
        self.a_bild_vor = a("Bild vor", lambda: self._schritt(1, 1), "Right")
        a("1 s zurück", lambda: self._schritt(-fps(), -5), "Shift+Left")
        a("1 s vor", lambda: self._schritt(fps(), 5), "Shift+Right")
        a("10 s zurück", lambda: self._schritt(-10 * fps(), -fps()), "Alt+Left")
        a("10 s vor", lambda: self._schritt(10 * fps(), fps()), "Alt+Right")
        self.a_schnitt_zurueck = a("Vorheriger Schnitt", lambda: self._schnitt_springen(-1), "Ctrl+Left")
        self.a_schnitt_vor = a("Nächster Schnitt", lambda: self._schnitt_springen(1), "Ctrl+Right")
        self.a_anfang_springen = a("Zum Anfang", self._zum_anfang, "Home")
        self.a_ende_springen = a("Zum Ende", self._zum_ende, "End")
        a("Spur darüber wählen", lambda: self._spur_wechseln(-1), "Up")
        a("Spur darunter wählen", lambda: self._spur_wechseln(1), "Down")

        gruppe = QActionGroup(self)
        self.a_mosaik = a("Quelle: &Mosaik (alle Kameras)", lambda: self.quelle_setzen(True), "F2")
        self.a_spur = a("Quelle: &gewählte Spur", lambda: self.quelle_setzen(False), "F3")
        for x in (self.a_mosaik, self.a_spur):
            x.setCheckable(True)
            gruppe.addAction(x)
        self.a_mosaik.setChecked(True)
        self.a_tab = a("Quelle: Mosaik ↔ Spur", lambda: self.quelle_setzen(not self.mosaik), "Tab")
        self.a_vorschau_modus = a("&Schnittvorschau (Zeit des fertigen Videos)",
                                  lambda an: self.vorschau_setzen(an), ["V", "F4"])
        self.a_vorschau_modus.setCheckable(True)
        self.a_quelle_an = a("&Quellmonitor zeigen", lambda an: self.quellmonitor_zeigen(an))
        self.a_quelle_an.setCheckable(True)
        self.a_quelle_an.setChecked(True)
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
        for x in (self.a_neu, self.a_oeffnen, self.a_import, self.a_speichern, None, self.a_kdenlive, self.a_roh, None,
                  self.a_render, self.a_vorschau, None, self.a_ende):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("&Bearbeiten")
        for x in (self.a_rueck, self.a_vor, None, self.a_schnitt, self.a_schnitt_weg, self.a_trim, None,
                  self.a_hoch, self.a_leer, None, self.a_rein, self.a_raus, self.a_auslassen, self.a_auslassen_s,
                  self.a_wieder, None, self.a_marker, self.a_anfang, self.a_endeh, None, self.a_einst):
            m.addSeparator() if x is None else m.addAction(x)
        self.m_kamera = mb.addMenu("&Kamera")
        m = mb.addMenu("&Sync")
        for x in (self.a_sync, self.a_sync_alle, self.a_sync_bericht, None, self.a_pruefen, self.a_proxy):
            m.addSeparator() if x is None else m.addAction(x)
        m = mb.addMenu("&Ansicht")
        for x in (self.a_mosaik, self.a_spur, self.a_tab, self.a_quelle_an, None, self.a_vorschau_modus, None,
                  self.a_zoom_rein, self.a_zoom_raus, self.a_zoom_alles):
            m.addSeparator() if x is None else m.addAction(x)
        mb.addMenu("&Hilfe").addAction(self.a_hilfe)

        for akt in list(self.actions()):
            if akt.shortcut().toString():
                akt.setToolTip(f"{akt.text().replace('&', '')}  ({akt.shortcut().toString()})")
        for akt, kurz in ((self.a_oeffnen, "Öffnen …"), (self.a_import, "Material …"),
                          (self.a_kdenlive, "Kdenlive …"), (self.a_render, "Rendern …"),
                          (self.a_rueck, "↶"), (self.a_vor, "↷")):
            akt.setIconText(kurz)
        self.leiste = self.addToolBar("Projekt")
        self.leiste.setObjectName("projekt")
        for x in (self.a_oeffnen, self.a_import, None, self.a_rueck, self.a_vor, None, self.a_kdenlive, self.a_render):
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
        offen = [t for k in p.kameras for t in k.teile if t.versatz is None]
        if offen or sync.master_noetig(p):
            self.statusBar().showMessage(f"{len(offen)} Teile noch nicht synchron – Sync › Fehlende synchronisieren")
            self.synchronisieren(False)
        else:
            self._proxy_laden()

    def _proxy_laden(self):
        if not proxy.aktuell(self.p):
            self.proxy_erzeugen()
            return
        pos = self.zeitleiste.position
        self._edl = self.p.behaltene_bereiche() if self.vorschau else None
        namen = [k.name for k in self.p.kameras]
        for pl in self._player():
            if pl is self.quelle and not self.quelle_an:
                continue
            pl.laden(proxy.mosaik_pfad(self.p), self.p.fps, namen, bereiche=self._edl, start=self._ziel(pos))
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
        self._hintergrund("Projekt anlegen", aufgabe, lambda pfad: self.oeffnen(pfad))

    def material_dialog(self):
        """Material nachträglich hinzufügen: Pultton-Teile, neue Kameras oder
        weitere Teile vorhandener Kameras. Schnitte bleiben erhalten."""
        if not self.p:
            self.neu_dialog()
            return
        d = ImportDialog(self, self.p)
        if d.exec() != QDialog.Accepted:
            return
        _, master, kameras = d.werte()
        self._speichern()
        for pl in self._player():
            pl.pause()
        kopie = copy.deepcopy(self.p)              # die GUI arbeitet derweil am Original weiter

        def aufgabe(arb):
            kopie.material_hinzufuegen(master, kameras, meldung=arb.meldung.emit)
            ergebnisse = sync.projekt_synchronisieren(kopie, meldung=arb.meldung.emit)
            sync.huellkurve_laden(kopie)           # Wellenform vorab, sonst stockt die GUI
            return kopie, ergebnisse
        self._hintergrund("Material hinzufügen", aufgabe, lambda erg: self._projekt_uebernehmen(*erg))

    def _projekt_uebernehmen(self, p, ergebnisse):
        """Ergebnis eines Imports übernehmen (Positionen können sich verschoben
        haben → Rückgängig-Verlauf beginnt neu)."""
        if self.trimmen:
            self.trimmen_setzen(False)
        self.p = p
        p.speichern()
        self.rueck, self.vor = [], []
        self._kameras_einrichten()
        self.zeitleiste.projekt_setzen(p, sync.huellkurve_laden(p))
        self._titel()
        self._sync_melden(ergebnisse)
        self._proxy_laden()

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
            self.rueck, self.vor = [], []           # Pultton davor → Positionen verschoben
            self.zeitleiste.projekt_setzen(p, sync.huellkurve_laden(p))
            self._sync_melden(ergebnisse)
            self._proxy_laden()
        self._hintergrund("Synchronisieren", aufgabe, danach)

    def proxy_erzeugen(self, neu=False):
        if not self.p:
            return
        p = self.p
        for pl in self._player():
            pl.pause()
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

    def _trimansicht(self, frame):
        """Steht der Abspielkopf auf dem gewählten Schnitt? Dann zeigt die
        Quelle das letzte Bild davor (Aus), das Programm das erste danach (Ein)."""
        s = self._aktiver()
        return s is not None and self.p.schnitt[s].ab == frame and not self.programm.spielt

    def springen(self, frame):
        if not self.p:
            return
        frame = max(0, min(int(frame), self.p.master_frames - 1))
        if self._edl is not None and self.p.master_zu_ausgabe(frame) is None:
            frame = self.p.ausgabe_zu_master(self.zeitleiste.achse.zu_achse(frame))   # ausgelassen → an die Fuge
        self.programm.springen(self._ziel(frame))
        if self.quelle_an:
            self.quelle.springen(self._ziel(frame - 1 if self._trimansicht(frame) else frame))
        self.zeitleiste.position_setzen(frame, folgen=False)
        self._ansicht(frame)

    def _klick_position(self, frame):
        """Klick/Ziehen in der Zeitleiste (nicht auf einen Anfasser)."""
        if self.trimmen and self.zeitleiste.aktiver_schnitt is not None:
            self.zeitleiste.aktiver_schnitt = None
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

    def player_umschalten(self):
        if not self.p:
            return
        if self.programm.spielt:
            self._anhalten()
            return
        if self.schnittmarke is not None:
            return
        s = self._aktiver()
        if s is not None:
            # Schnitt ansehen: 2 s davor bis 2 s danach, dann zurück auf den Schnitt
            schnitt = self.p.schnitt[s].ab
            rand = round(2 * self._fps())
            self._halt_bei = schnitt + rand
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
        s = self._aktiver()
        if s is not None:
            self.springen(self.p.schnitt[s].ab)
        elif spielte:
            self.springen(self._player_master())

    def quelle_setzen(self, mosaik):
        self.mosaik = mosaik
        (self.a_mosaik if mosaik else self.a_spur).setChecked(True)
        if self.p:
            self._ansicht(self.zeitleiste.position, erzwingen=True)

    def quellmonitor_zeigen(self, an):
        self.quelle_an = an
        self.a_quelle_an.setChecked(an)
        self.quelle.setVisible(an)
        if not an:
            self.quelle.pause()
        elif self.p:
            self._proxy_laden()

    def vorschau_setzen(self, an):
        an = bool(an)
        self.a_vorschau_modus.setChecked(an)
        if an == self.vorschau:
            return
        self.vorschau = an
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

        # Programm = Wiedergabespur
        if self.vorschau:
            dunkel = 1.0 if (kam is None or ohne or versteckt) else 1.0 - p.helligkeit_bei(frame)
            self.programm.ansicht(idx, True, "", sauber=True, dunkel=dunkel)
        else:
            hinweis = "ausgelassen" if ausgelassen else f"{kam}: kein Material" if ohne else ""
            dunkel = 1.0 if (ohne or versteckt) else 0.5 if ausgelassen else 0.0
            titel = ("Ein · " if s is not None else "Programm · ") + (kam or "leer")
            self.programm.ansicht(idx, True, hinweis, dunkel=dunkel, titel=titel)

        # Quelle: auslaufender Clip am Schnitt, Mosaik oder gewählte Spur
        if not self.quelle_an:
            pass
        elif s is not None:
            links = p.schnitt[s - 1].kamera
            self.quelle.ansicht(namen.index(links) if links in namen else -1, True, "",
                                titel=f"Aus · {links or 'leer'}")
        elif self.mosaik:
            self.quelle.ansicht(idx, False, "ausgelassen" if ausgelassen else "")
        else:
            k = p.kameras[self.zeitleiste.gewaehlt]
            ohne_q = p.teil_bei(k.name, frame) is None
            self.quelle.ansicht(self.zeitleiste.gewaehlt, True, "kein Material" if ohne_q else "",
                                dunkel=1.0 if ohne_q else 0.0, titel=f"Quelle · {self.zeitleiste.gewaehlt + 1}  {k.name}")

        fps = self._fps()
        zeige = self.schnittmarke if self.schnittmarke is not None else frame
        if self.vorschau:
            self.bedien.zeit.setText(self._ausgabe_text(zeige))
            self.bedien.info.setText(f"/ {zeitcode(p.ausgabe_frames(), fps)[:-3]}  ▶ {kam or 'leer'}")
        else:
            self.bedien.zeit.setText(zeitcode(zeige, fps))
            self.bedien.info.setText(f"▶ {kam or 'leer'}")
        self.bedien.zeit.setStyleSheet("color: #ffa000;" if self.schnittmarke is not None else "")
        self.status_pos.setText(f"Master {zeitcode(frame, fps)}  │  Wiedergabe: {kam or 'leer'}  │  "
                                f"Video {self._ausgabe_text(frame)} von {zeitcode(p.ausgabe_frames(), fps)}")

    def _zeitleiste_ansicht(self):
        z = self.zeitleiste
        self.bedien.zoom_anzeigen(z.ppf, z.ppf_min)
        self.bildlauf.anzeigen()

    def _ausgabe_text(self, frame):
        a = self.p.master_zu_ausgabe(frame)
        return "– (ausgelassen)" if a is None else zeitcode(a, self._fps())

    # ================= Schnittmodus (Strg) und Schnittmarke (Strg+Alt) =================

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.KeyPress, QEvent.KeyRelease) and ev.key() in (Qt.Key_Control, Qt.Key_Alt) \
                and not ev.isAutoRepeat():
            if t == QEvent.KeyPress:
                self._tasten.add(ev.key())
            else:
                self._tasten.discard(ev.key())
            self._modus_tasten()
        elif t == QEvent.WindowActivate and obj is self:
            m = QApplication.queryKeyboardModifiers()
            self._tasten = {k for k, mod in ((Qt.Key_Control, Qt.ControlModifier), (Qt.Key_Alt, Qt.AltModifier))
                            if m & mod}
            self._modus_tasten()
        elif t == QEvent.WindowDeactivate and obj is self:
            self._tasten.clear()
            self._modus_tasten()
        return False

    def _modus_tasten(self):
        aktiv = self.p is not None and QApplication.activeWindow() is self
        strg = aktiv and Qt.Key_Control in self._tasten
        alt = strg and Qt.Key_Alt in self._tasten
        self.schneidemodus_setzen(strg, alt)

    def schneidemodus_setzen(self, an, marke=False):
        marke = bool(an and marke)
        if an == self.schneidemodus and marke == (self.schnittmarke is not None):
            return
        self.schneidemodus = an
        if marke and self.schnittmarke is None:
            for pl in self._player():
                pl.pause()
            self._halt_bei = None
            self.schnittmarke = self.zeitleiste.position
        elif not marke and self.schnittmarke is not None:
            self.schnittmarke = None
            self.springen(self.zeitleiste.position)          # Monitore zurück auf den Abspielkopf
        self.zeitleiste.schneidemodus_setzen(an, self.schnittmarke)
        if marke:
            self.statusBar().showMessage("Schnittmarke: Maus/Mausrad bewegt die Marke bildgenau – "
                                         "Klick oder C setzt den Schnitt dort")
        elif an:
            self.statusBar().showMessage("Schnittmodus: Klick in die Zeitleiste oder C = Schnitt am Abspielkopf – "
                                         "zusätzlich Alt: eigene Schnittmarke")
        else:
            self.statusBar().clearMessage()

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
        for pl in self._player():
            if pl is self.programm or self.quelle_an:
                pl.springen(self._ziel(frame))
        self._ansicht(frame)

    def schnitt_setzen(self):
        """C / Klick im Schnittmodus: Schnitt durch alle Spuren am Abspielkopf
        (läuft das Video, an der laufenden Stelle) oder an der Schnittmarke."""
        if not self.p:
            return
        f = self.schnittmarke if self.schnittmarke is not None else self._jetzt()
        if f <= 0 or self.p.schnitt_bei(f) is not None:
            self.statusBar().showMessage("Hier liegt schon ein Schnitt", 3000)
            return
        self._merken()
        self.p.schneiden(f)
        self._geaendert()
        self.statusBar().showMessage(f"Schnitt bei {zeitcode(f, self._fps())}", 3000)

    # ================= Schnitte bearbeiten =================

    def trimmen_setzen(self, an):
        an = bool(an and self.p)
        self.a_trim.setChecked(an)
        if an == self.trimmen:
            return
        self._anhalten()
        z = self.zeitleiste
        self.trimmen = z.trimmen = an
        if an:
            self._zoom_vorher = z.ppf
            s = self._naechster_schnitt(z.position)
            ziel = self.p.schnitt[s].ab if s else z.position
            z.zentrieren(ziel, max(z.ppf, PPF_TRIM))
            if s:
                self._schnitt_waehlen(s)
            else:
                self.statusBar().showMessage("Noch keine Schnitte – mit C oder Strg+Klick setzen", 4000)
        else:
            z.aktiver_schnitt = None
            if self._zoom_vorher:
                z.zoom_setzen(self._zoom_vorher, z.position)
            self.springen(z.position)
        z.update()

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
        if not self.trimmen:
            return
        self._anhalten()
        self.zeitleiste.aktiver_schnitt = i
        ab = self.p.schnitt[i].ab
        self.springen(ab)
        self.zeitleiste.zeigen(ab)

    def _schnitt_bewegt(self, i):
        self.springen(self.p.schnitt[i].ab)

    def _schnitt_ruecken(self, n):
        s = self._aktiver()
        if s is None:
            return
        alt = self.p.schnitt[s].ab
        self._merken()
        self.p.schnitt_verschieben(s, alt + n)
        if self.p.schnitt[s].ab == alt:
            self.rueck.pop()
            self.statusBar().showMessage("Weiter geht es nicht – der Nachbarschnitt liegt im Weg", 3000)
            return
        self._geaendert()
        self.springen(self.p.schnitt[s].ab)
        self.zeitleiste.zeigen(self.p.schnitt[s].ab)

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
        """Multicam (Zahlentaste, Klick ins Mosaik): Schnitt an der laufenden
        Stelle, ab hier liegt die Kamera in der Wiedergabespur (None = schwarz).
        Dieselbe Kamera nochmal drücken schneidet nicht."""
        if not self.p:
            return
        f = self._jetzt()
        if self.p.kamera_bei(f) == name:
            return
        self._merken()
        self.p.umschalten(f, name)
        self._geaendert()

    def _kachel(self, i):
        if self.p and i < len(self.p.kameras):
            self.kamera_ab_hier(self.p.kameras[i].name)

    def _kamera_fuer_abschnitt(self, frame, name):
        """Clip in die Wiedergabespur legen (None: nach Hause schicken)."""
        if not self.p or self.p.kamera_bei(frame) == name:
            return
        self._merken()
        self.p.kamera_setzen(frame, name)
        self._geaendert()

    def _gewaehlte_hoch(self):
        if self.p:
            self._kamera_fuer_abschnitt(self.zeitleiste.position, self.p.kameras[self.zeitleiste.gewaehlt].name)

    def _spur_waehlen(self, i, kopf=False):
        self.zeitleiste.gewaehlt = i
        self.zeitleiste.update()
        if kopf and self.mosaik:
            self.quelle_setzen(False)
        elif self.p:
            self._ansicht(self.zeitleiste.position)

    def _spur_wechseln(self, d):
        if self.p:
            self._spur_waehlen((self.zeitleiste.gewaehlt + d) % len(self.p.kameras))

    def schnitt_entfernen(self):
        if not self.p:
            return
        s = self._aktiver()
        if s is not None:
            self._merken()
            self.p.schnitt_loeschen(s)
            self.zeitleiste.aktiver_schnitt = None
            self._geaendert()
            nachbar = self._naechster_schnitt(self.zeitleiste.position)
            if nachbar:
                self._schnitt_waehlen(nachbar)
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
        QApplication.instance().removeEventFilter(self)
        for pl in self._player():
            pl.schliessen()
        super().closeEvent(e)


HILFE = """Wiedergabespur (oben): nur was dort liegt, kommt ins Video – leer = schwarz.
Jede Kamera bleibt in ihrer eigenen Spur, außer sie liegt gerade oben.

Leertaste – Abspielen/Pause
1 … 9 / Klick ins Mosaik – ab hier Kamera n in die Wiedergabe (Schnitt, auch beim Abspielen)
0 – ab hier schwarz (Kamera geht nach Hause)
Strg+1 … 9 – Kamera n für den ganzen aktuellen Abschnitt
Clip in die Wiedergabespur ziehen oder doppelklicken – kommt hoch, der alte geht nach Hause
Clip aus der Wiedergabespur ziehen oder doppelklicken – nach Hause
Klick auf Spurkopf/Clip, ↑/↓ – Spur wählen (Quellmonitor), Enter – gewählte Spur hoch

Strg halten – Schnittmodus (Zeiger „|“): Klick oder C = Schnitt am Abspielkopf
Strg+Alt halten – Schnittmarke folgt der Maus bildgenau (Mausrad: 1 Bild),
    Klick oder C = Schnitt an der Schnittmarke
C – Schnitt hier, Entf – Schnitt entfernen

T – Schnitte bearbeiten (Esc beendet): Anfasser ziehen oder anklicken,
    ← / → 1 Bild, Umschalt 5 Bilder, Alt 1 s, Strg+← / → anderer Schnitt,
    Leertaste – Schnitt ansehen (2 s davor bis 2 s danach), Entf – Schnitt löschen
    Quelle = letztes Bild davor (Aus), Programm = erstes Bild danach (Ein)

I / O oder Umschalt+Ziehen – Bereich markieren
X – Bereich auslassen (Ton wird übergeblendet), Umschalt+X – mit Schwarzblende
U – Auslassung unter dem Abspielkopf wiederherstellen
[ / ] – Videoanfang/-ende setzen, M – Lied-Marker

← / → – ein Bild, Umschalt: 1 s, Alt: 10 s, Strg+← / → – vorheriger/nächster Schnitt
F2 / F3 / Tab – Quelle: Mosaik / gewählte Spur / umschalten
V – Schnittvorschau (Zeit des fertigen Videos)
Mausrad oder mittlere Maustaste ziehen – Zeitleiste verschieben
Strg+Mausrad, + / − oder Zoomregler – Zoom, Strg+0 – ganzes Konzert
Strg+Z / Strg+Umschalt+Z – Rückgängig / Wiederholen

Gespeichert wird automatisch."""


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
        pult = sorted(projekt.master.teile, key=lambda t: t.versatz or 0) if len(projekt.master.teile) > 1 else []
        self.tab = QTableWidget(len(pult) + len(zeilen), 7)
        self.tab.setHorizontalHeaderLabels(["Kamera", "Datei", "Versatz (Bild)", "Zeit", "Güte",
                                            "Streuung ms", "Drift ppm"])
        self.tab.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.spins = []
        for z, t in enumerate(pult):
            werte = ["Pultton", Path(t.datei).name, "–" if t.versatz is None else f"{t.versatz * float(projekt.fps):.2f}",
                     "–" if t.versatz is None else zeitcode(round(t.versatz * float(projekt.fps)), float(projekt.fps)),
                     UEBERGANG.get(t.messung.get("methode"), t.messung.get("methode", "")),
                     str(t.messung.get("streuung_ms", "–")), ""]
            for sp, w in enumerate(werte):
                it = QTableWidgetItem(w)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.tab.setItem(z, sp, it)
        for z, (k, t) in enumerate(zeilen, len(pult)):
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
