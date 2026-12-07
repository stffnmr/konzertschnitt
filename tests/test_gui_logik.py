"""Hauptfenster-Logik ohne Bildschirm und ohne mpv (Player wird ersetzt)."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


class FakePlayer:
    def __init__(self):
        self.pos, self.bereiche, self.spielt, self.ansichten = 0, None, False, []
        self._letzte = None

    def laden(self, quelle, fps, namen, start=0, lavfi=None):
        self.quelle, self.pos = quelle, start

    def springen(self, f):
        self.pos = f

    def frame(self):
        return self.pos

    def ansicht(self, *a, **k):
        self.ansichten.append((a, k))

    def pause(self):
        self.spielt = False

    def abspielen_umschalten(self):
        self.spielt = not self.spielt

    def abspielen(self, an):
        self.spielt = an

    def tempo(self, x):
        self.geschwindigkeit = x

    def schliessen(self):
        pass

    def setVisible(self, an):
        self.sichtbar = an


@pytest.fixture(autouse=True)
def keine_dialoge(monkeypatch):
    """Modale Meldungen würden den Test blockieren – Fehler sofort sichtbar machen."""
    from konzertschnitt.gui import hauptfenster

    def fehler(*a, **k):
        raise AssertionError(f"Dialog: {a[-1] if a else k}")
    monkeypatch.setattr(hauptfenster.QMessageBox, "critical", staticmethod(fehler))
    monkeypatch.setattr(hauptfenster.QMessageBox, "warning", staticmethod(fehler))
    monkeypatch.setattr(hauptfenster.QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(hauptfenster.QMessageBox, "question",
                        staticmethod(lambda *a, **k: hauptfenster.QMessageBox.Yes))


@pytest.fixture
def fenster(synchron, monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from konzertschnitt import proxy
    from konzertschnitt.gui import hauptfenster
    monkeypatch.setattr(proxy, "aktuell", lambda p: True)
    monkeypatch.setattr(proxy, "fehlende", lambda p: [])
    geladen = []

    def schnittliste(p, bereiche=None, probe=None):
        geladen.append(probe or {})
        return ("vorschau.edl" if bereiche else "mosaik.edl", "lavfi")
    monkeypatch.setattr(proxy, "schnittliste", schnittliste)
    f = hauptfenster.Hauptfenster()
    for alt in (f.programm, f.quelle):
        alt.deleteLater()
    f.programm, f.quelle = FakePlayer(), FakePlayer()
    f._test_proben = geladen
    # eigene Kopie, damit kein Test das gemeinsame Testprojekt überschreibt
    import shutil
    kopie = tmp_path / "projekt.json"
    shutil.copy(synchron, kopie)
    (tmp_path / "Arbeitsdateien").symlink_to(synchron.parent / "Arbeitsdateien")
    f.oeffnen(kopie)
    from konzertschnitt.projekt import Abschnitt
    f.p.schnitt = [Abschnitt(0, "Seite"), Abschnitt(1000, "Hand")]
    f.p.auslassungen = []
    f.p.auslassen(1500, 1800)
    f.p.auslassen(2500, 2600, schwarz=True)
    f._speichern_timer.stop()
    yield f
    f._speichern_timer.stop()
    app.removeEventFilter(f)
    app.processEvents()


def test_vorschau_zeitbasis(fenster):
    f = fenster
    f.springen(2000)
    f.vorschau_setzen(True)
    assert f._edl == f.p.behaltene_bereiche() and f.programm.quelle == "vorschau.edl"
    assert f.programm.pos == 1700                     # 2000 − 300 ausgelassen
    assert not hasattr(f.quelle, "quelle")            # zweiter Player nur beim Schnitte-Bearbeiten
    f.springen(1600)                                  # ausgelassen → an die Fuge
    assert f.zeitleiste.position == 1800 and f.programm.pos == 1500
    f._schritt(-1)                                    # über die Fuge zurück
    assert f.zeitleiste.position == 1499


def test_vorschau_live_umschnitt(fenster):
    f = fenster
    f.vorschau_setzen(True)
    f.programm.spielt = True
    f.programm.pos = 1700                             # Ausgabe 1700 = Master 2000
    f.kamera_ab_hier("Stativ")
    assert f.p.kamera_bei(2000) == "Stativ" and f.p.kamera_bei(1999) == "Hand"


def test_vorschau_neue_auslassung_laedt_neu(fenster):
    f = fenster
    f.vorschau_setzen(True)
    f.zeitleiste.auswahl = (100, 200)
    f.auslassen(False)
    assert f._edl == f.p.behaltene_bereiche() and f._edl[0] == (0, 100)


def test_vorschau_schwarzblende(fenster):
    f = fenster
    f.vorschau_setzen(True)
    f.springen(2490)                                  # 10 Bilder vor der Halbzeit-Fuge
    _, k = f.programm.ansichten[-1]
    assert k["sauber"] and k["dunkel"] == pytest.approx(1 - 10 / 25)


def test_zurueck_aus_der_vorschau(fenster):
    f = fenster
    f.vorschau_setzen(True)
    f.springen(2000)
    f.vorschau_setzen(False)
    assert f._edl is None and f.programm.quelle == "mosaik.edl" and f.programm.pos == 2000
    assert not f.zeitleiste.achse.vorschau


def test_multicam_gleiche_kamera_schneidet_nicht(fenster):
    f = fenster
    f.springen(1200)
    f.kamera_ab_hier("Hand")                          # liegt schon oben
    assert [a.ab for a in f.p.schnitt] == [0, 1000] and not f.rueck
    f._kachel(2)                                      # Klick auf Kachel 3 = Stativ
    assert [(a.ab, a.kamera) for a in f.p.schnitt] == [(0, "Seite"), (1000, "Hand"), (1200, "Stativ")]
    f.springen(1300)
    f.kamera_ab_hier(None)                            # Taste 0: ab hier schwarz
    assert f.p.kamera_bei(1300) is None
    a, k = f.programm.ansichten[-1]
    assert a[0] == -1 and "leer" in k["titel"]


def test_wiedergabespur_nach_hause(fenster):
    f = fenster
    f._kamera_fuer_abschnitt(1100, "Stativ")          # Doppelklick/Ziehen auf Stativ-Clip
    assert f.p.kamera_bei(1100) == "Stativ" and f.p.kamera_bei(500) == "Seite"
    f.zeitleiste.nachHause.emit(1100)                 # aus der Wiedergabespur ziehen
    assert f.p.kamera_bei(1100) is None
    f.rueckgaengig()
    assert f.p.kamera_bei(1100) == "Stativ"


def test_werkzeug_schneiden(fenster):
    """Werkzeug Schnitt: Marke folgt der Maus, Klick/C schneidet dort; abgespielt wird vom Abspielkopf."""
    f = fenster
    f.springen(400)
    f.werkzeug_setzen("schnitt")
    assert f.schnittmarke == 400 and f.a_w_schnitt.isChecked() and not f.a_w_auswahl.isChecked()
    assert "SCHNEIDEN" in f.modusband.text()
    f._marke_bewegen(620)
    assert f.programm.pos == 620 and f.zeitleiste.position == 400      # Monitor zeigt die Marke
    f.zeitleiste.schnittmarkeBewegt.emit(621)                          # Mausrad: bildweise
    f.schnitt_setzen()
    assert f.p.schnitt_bei(621) is not None and f.p.kamera_bei(620) == f.p.kamera_bei(621)
    f.player_umschalten()
    assert f.programm.spielt and f.programm.pos == 400                 # abspielen ab Abspielkopf
    f._marke_bewegen(700)
    assert f.programm.pos == 400                                       # beim Abspielen: Marke springt nicht
    f.player_umschalten()
    f.esc()
    assert f.werkzeug == "auswahl" and f.schnittmarke is None and f.a_w_auswahl.isChecked()
    assert not f.zeitleiste.schnittmarke




def test_schnitte_bearbeiten(fenster):
    f = fenster
    f.springen(980)
    ppf = f.zeitleiste.ppf
    f.trimmen_setzen(True)                            # kein Zoom, nichts automatisch gewählt
    assert f.zeitleiste.aktiver_schnitt is None and f.zeitleiste.ppf == ppf and f.zeitleiste.position == 980
    assert not f.quelle_an and "Schnitt anklicken" in f.modusband.text()
    f._schritt(1, 1)                                  # ohne Wahl: → bewegt nur den Abspielkopf
    assert f.p.schnitt[1].ab == 1000 and f.zeitleiste.position == 981
    f.zeitleiste.schnittGewaehlt.emit(1)              # Klick auf den Anfasser: Abspielkopf bleibt
    assert f.zeitleiste.aktiver_schnitt == 1 and f.zeitleiste.position == 981 and f.quelle_an
    assert "SCHNITT GEWÄHLT" in f.modusband.text()
    assert f.programm.pos == 1000 and f.quelle.pos == 999          # Ein / Aus
    a, k = f.quelle.ansichten[-1]
    assert k["titel"] == "Aus · Seite" and f.programm.ansichten[-1][1]["titel"] == "Ein · Hand"
    f._schritt(1, 1)                                  # → verschiebt den Schnitt
    f._schritt(5, 5)
    assert f.p.schnitt[1].ab == 1006 and f.programm.pos == 1006 and f.zeitleiste.position == 981
    f.rueckgaengig()                                  # Pfeilschritte am selben Schnitt = ein Schritt
    assert f.p.schnitt[1].ab == 1000
    f.player_umschalten()                             # Schnitt ansehen
    assert f._halt_bei == 1000 + 50 and f.programm.pos == 1000 - 50 and f.programm.spielt
    f.programm.pos = 1060
    f._tick()                                         # über das Ende → anhalten, Monitor wieder auf dem Schnitt
    assert not f.programm.spielt and f.zeitleiste.position == 981 and f.programm.pos == 1000
    f.schnitt_entfernen()                             # Entf löscht den gewählten Schnitt, danach ist keiner gewählt
    assert f.p.schnitt_bei(1000) is None and f.zeitleiste.aktiver_schnitt is None and not f.quelle_an
    f.rueckgaengig()
    f.zeitleiste.schnittGewaehlt.emit(1)
    f.trimmen_setzen(False)
    assert f.zeitleiste.aktiver_schnitt is None and not f.zeitleiste.trimmen and not f.quelle_an


def _maus(widget, art, x, y, knopf=None, mods=None):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    typ = {"druck": QEvent.MouseButtonPress, "zug": QEvent.MouseMove, "los": QEvent.MouseButtonRelease,
           "doppel": QEvent.MouseButtonDblClick}[art]
    knopf = Qt.LeftButton if knopf is None else knopf
    gedrueckt = Qt.NoButton if art == "los" else knopf
    pos = QPointF(x, y)
    ev = QMouseEvent(typ, pos, widget.mapToGlobal(pos), Qt.NoButton if art == "zug" else knopf,
                     gedrueckt, mods or Qt.NoModifier)
    QtWidgets.QApplication.sendEvent(widget, ev)


@pytest.fixture
def sichtbar(fenster, monkeypatch):
    from PySide6.QtCore import Qt
    from konzertschnitt.gui import hauptfenster
    # offscreen merkt sich Modifier aus früheren Tests – echte Tastatur ist hier „los“
    monkeypatch.setattr(hauptfenster.QApplication, "queryKeyboardModifiers", staticmethod(lambda: Qt.NoModifier))
    fenster.resize(1400, 900)
    fenster.show()
    QtWidgets.QApplication.processEvents()
    fenster.zeitleiste.alles_zeigen()
    return fenster


def test_maus_clip_hoch_und_nach_hause(sichtbar):
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    f.p.schneiden(1200)
    x = z._x(1100)
    y_stativ = zl.SPUREN_Y + 2 * zl.SPUR + zl.SPUR / 2
    y_wieder = zl.WIEDER_Y + zl.WIEDER / 2
    _maus(z, "druck", x, y_stativ)
    _maus(z, "zug", x + 1, y_stativ - 20)
    _maus(z, "zug", x + 1, y_wieder)
    _maus(z, "los", x + 1, y_wieder)
    assert f.p.kamera_bei(1100) == "Stativ" and f.p.kamera_bei(1200) == "Hand"
    assert z.gewaehlt == 0 and z.wiedergabe_gewaehlt              # Klick in die Spur wählt nicht
    _maus(z, "druck", x, y_wieder)                   # wieder herausziehen → nach Hause
    _maus(z, "zug", x, y_wieder + 30)
    _maus(z, "los", x, y_stativ)
    assert f.p.kamera_bei(1100) is None
    _maus(z, "doppel", x, zl.SPUREN_Y + zl.SPUR / 2)  # Doppelklick auf Hand-Clip
    assert f.p.kamera_bei(1100) == "Hand"
    _maus(z, "doppel", x, y_wieder)
    assert f.p.kamera_bei(1100) is None


def test_spurklick_bewegt_abspielkopf_nicht(sichtbar):
    """Wie in Premiere/Resolve/Kdenlive: Spuren wählen nur; der Abspielkopf
    kommt nur aus dem Zeitlineal."""
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    f.springen(300)
    y = zl.SPUREN_Y + 2 * zl.SPUR + zl.SPUR / 2          # Stativ
    _maus(z, "druck", z._x(1100), y)
    _maus(z, "zug", z._x(1400), y + 2)
    _maus(z, "los", z._x(1400), y + 2)
    assert z.position == 300 and z.gewaehlt == 0 and z.wiedergabe_gewaehlt   # nur der Spurkopf wählt
    _maus(z, "druck", 20, zl.SPUREN_Y + 2 * zl.SPUR + zl.SPUR / 2)            # Klick auf den Kopf „Stativ“
    _maus(z, "los", 20, zl.SPUREN_Y + 2 * zl.SPUR + zl.SPUR / 2)
    assert z.gewaehlt == 2 and not z.wiedergabe_gewaehlt and z.position == 300
    _maus(z, "druck", 20, zl.WIEDER_Y + zl.WIEDER / 2)                         # Kopf „Wiedergabe“
    _maus(z, "los", 20, zl.WIEDER_Y + zl.WIEDER / 2)
    assert z.wiedergabe_gewaehlt
    _maus(z, "doppel", z._x(1100), y)                   # Stativ hoch – Abspielkopf bleibt
    assert f.p.kamera_bei(1100) == "Stativ" and z.position == 300
    _maus(z, "druck", z._x(800), zl.LINEAL / 2)         # Lineal setzt
    _maus(z, "zug", z._x(900), zl.LINEAL / 2)
    _maus(z, "los", z._x(900), zl.LINEAL / 2)
    assert abs(z.position - 900) <= 2
    for zeile in (zl.SPUREN_Y + 3 * zl.SPUR + 10, zl.SPUREN_Y + 3 * zl.SPUR + zl.MASTER + 5):   # Pultton, Lieder
        _maus(z, "druck", z._x(1500), zeile)
        _maus(z, "los", z._x(1500), zeile)
    _maus(z, "druck", z._x(z.position) + 1, y)          # auch die Linie in einer Spur greift nicht
    _maus(z, "zug", z._x(1500), y)
    _maus(z, "los", z._x(1500), y)
    assert abs(z.position - 900) <= 2                   # nur das Lineal setzt den Abspielkopf

def test_werkzeuge_mit_der_maus(sichtbar, monkeypatch):
    """Strg = Hand (ziehen verschiebt), Schnitt an der Mauslinie, Lupe, Lasso."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from konzertschnitt.gui import hauptfenster, zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    monkeypatch.setattr(hauptfenster.QApplication, "activeWindow", staticmethod(lambda: f))

    def taste(art, key, mods):
        QtWidgets.QApplication.sendEvent(f, QKeyEvent(QEvent.KeyPress if art == "d" else QEvent.KeyRelease,
                                                      key, mods))
    f.springen(400)
    z.zoom_setzen(z.ppf * 4, 2000)
    links = z.links
    # Strg gehalten: Hand, Ziehen verschiebt die Zeitleiste – kein Schnitt, Abspielkopf bleibt
    taste("d", Qt.Key_Control, Qt.ControlModifier)
    assert z.strg and z.cursor().shape() == Qt.OpenHandCursor and f.werkzeug == "auswahl"
    y = zl.SPUREN_Y + zl.SPUR / 2
    _maus(z, "druck", z._x(2000), y, mods=Qt.ControlModifier)
    _maus(z, "zug", z._x(2000) + 100, y, mods=Qt.ControlModifier)
    _maus(z, "los", z._x(2000), y, mods=Qt.ControlModifier)
    assert z.links < links and z.position == 400 and f.p.schnitt_bei(400) is None
    taste("u", Qt.Key_Control, Qt.NoModifier)
    assert not z.strg
    # Schneiden: Klick schneidet an der Mauslinie
    f.werkzeug_setzen("schnitt")
    x = z._x(1500)
    _maus(z, "zug", x, y, knopf=Qt.NoButton)
    _maus(z, "druck", x, y)
    _maus(z, "los", x, y)
    assert f.p.schnitt_bei(z._frame(x)) is not None and z.position == 400
    # Lupe: Klick = doppelt so nah, die Stelle bleibt unter der Maus; Rechtsklick = weiter weg
    f.werkzeug_setzen("lupe")
    ppf, frame = z.ppf, z._frame(x)
    _maus(z, "druck", x, y)
    _maus(z, "los", x, y)
    assert z.ppf == pytest.approx(2 * ppf) and abs(z._frame(x) - frame) <= 1
    _maus(z, "druck", x, y, knopf=Qt.RightButton)
    assert z.ppf == pytest.approx(ppf)
    _maus(z, "druck", x, y, mods=Qt.ShiftModifier)
    _maus(z, "los", x, y, mods=Qt.ShiftModifier)
    assert z.ppf == pytest.approx(ppf / 2)
    z.alles_zeigen()
    a, b = z._x(1000), z._x(1400)                                      # Bereich ziehen = genau den zeigen
    _maus(z, "druck", a, y)
    _maus(z, "zug", b, y)
    _maus(z, "los", b, y)
    assert abs(z._frame(zl.KOPF) - 1000) <= 3 and abs(z._frame(z.width() - 1) - 1400) <= 3
    _maus(z, "druck", z._x(1200), zl.LINEAL / 2)                       # im Lineal: Abspielkopf wie immer
    _maus(z, "los", z._x(1200), zl.LINEAL / 2)
    assert abs(z.position - 1200) <= 1
    # Lasso: Rechteck über Hand und Seite markiert deren Clips, Klick = nur dieser Clip
    f.werkzeug_setzen("lasso")
    assert f.ausrichten and "LASSO" in f.modusband.text()
    z.alles_zeigen()
    _maus(z, "druck", zl.KOPF + 2, zl.SPUREN_Y + 2)
    _maus(z, "zug", z.width() - 2, zl.SPUREN_Y + 2 * zl.SPUR - 2)
    _maus(z, "los", z.width() - 2, zl.SPUREN_Y + 2 * zl.SPUR - 2)
    hand, seite = f.p.kamera("Hand").teile, f.p.kamera("Seite").teile
    assert {id(t) for t in z.markierte()} == {id(t) for t in hand + seite}
    h1 = hand[0]
    xm = z._x(round(h1.versatz * 25) + 50)
    _maus(z, "druck", xm, y)
    _maus(z, "los", xm, y)
    assert z.markierte() == [h1]
    f.werkzeug_setzen("schieben")                                       # Lasso → Schieben: Markierung bleibt
    assert z.markierte() == [h1] and f.a_ausrichten.isChecked()
    f.esc()
    f.esc()
    assert f.werkzeug == "auswahl" and not f.ausrichten




def test_anfasser_ziehen(sichtbar):
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    f.springen(990)
    z = f.zeitleiste
    z.zoom_setzen(4.0, 1000)
    f.trimmen_setzen(True)
    x = z._x(1000)
    y = zl.LINEAL + zl.GRIFF / 2
    _maus(z, "druck", x + 3, y)                       # erster Klick wählt nur – nichts verrutscht
    _maus(z, "zug", x + 3 + 3 * z.ppf, y)
    _maus(z, "los", x + 3 + 3 * z.ppf, y)
    assert z.aktiver_schnitt == 1 and f.p.schnitt[1].ab == 1000 and f.zeitleiste.position == 990
    _maus(z, "druck", x + 3, y)                       # gewählter Schnitt: ziehen (bei jedem Zoom)
    _maus(z, "zug", x + 3 + 3 * z.ppf, y)            # drei Bilder nach rechts
    _maus(z, "los", x + 3 + 3 * z.ppf, y)
    assert f.p.schnitt[1].ab == 1003 and f.programm.pos == 1003 and f.quelle.pos == 1002
    assert f.zeitleiste.position == 990                # Abspielkopf bleibt, wo er war
    f.rueckgaengig()                                  # ein Ziehen = ein Rückgängig-Schritt
    assert f.p.schnitt[1].ab == 1000


def test_anfasser_abwaehlen_und_eng(sichtbar):
    """Klick daneben wählt ab (Modus bleibt); eng liegende Schnitte greifen nur bis zur Mitte."""
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    f.trimmen_setzen(True)
    f.zeitleiste.schnittGewaehlt.emit(1)
    _maus(z, "druck", z._x(1300), zl.SPUREN_Y + 5)
    _maus(z, "los", z._x(1300), zl.SPUREN_Y + 5)
    assert z.aktiver_schnitt is None and f.trimmen and not f.quelle_an
    z.alles_zeigen()
    abstand = max(1, round(6 / z.ppf))                # ≈ 6 Pixel
    f.p.schneiden(1000 + abstand)
    z.update()
    xa, xb = z._x(1000), z._x(1000 + abstand)
    assert z._schnitt_bei(xa - 1) == 1 and z._schnitt_bei(xb + 1) == 2
    assert z._schnitt_bei(xa + (xb - xa) * 0.3) == 1 and z._schnitt_bei(xa + (xb - xa) * 0.7) == 2
    assert z._schnitt_bei(xb + zl.GRIFF_B) is None


def test_import_dialog_und_uebernahme(fenster, material, tmp_path):
    import copy
    from konzertschnitt.gui.hauptfenster import ImportDialog
    f = fenster
    ordner, _ = material
    d = ImportDialog(f, f.p)
    assert d.master_liste.count() == 1 and d.baum.topLevelItemCount() == 3      # vorhandenes grau
    d.kameras_neu = {"Hand": [str(ordner / "Hand_H1.ts")], "Neu": [str(ordner / "Seite_H1.mp4")]}
    d._zeigen()
    assert d.baum.topLevelItemCount() == 4
    _, master, kameras = d.werte()
    assert master == [] and set(kameras) == {"Hand", "Neu"}
    f.springen(1200)
    f.kamera_ab_hier("Stativ")
    kopie = copy.deepcopy(f.p)
    kopie.pfad = tmp_path / "kopie.json"              # nicht das gemeinsame Testprojekt überschreiben
    neu = copy.deepcopy(kopie.kameras[0].teile[0])
    neu.versatz = None                                # liegt im Korb
    kopie.kameras[0].teile.append(neu)
    f._projekt_uebernehmen(kopie, [])
    assert f.p is kopie and not f.rueck and f.p.kamera_bei(1200) == "Stativ"
    assert f.zeitleiste.p is kopie


def _warten(f):
    app = QtWidgets.QApplication.instance()
    import time
    ende = time.time() + 120
    while f._job and time.time() < ende:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert not f._job


def test_passend_einfuegen_vorschlag_uebernehmen(fenster):
    f = fenster
    stativ = f.p.kamera("Stativ").teile[0]
    soll = stativ.versatz
    f.p.platzieren(stativ, None)                       # zurück in den Korb
    f.korb.aktualisieren()
    f.passend_einfuegen()
    _warten(f)
    t, liste, i = f.vorschlaege[id(stativ)]
    assert liste and abs(liste[0].lage(f.p) - soll) < 0.002
    # vorläufig abgelegt: liegt (sichtbar, abspielbar), ist aber noch Vorschlag
    assert abs(stativ.versatz - soll) < 0.002 and stativ.sync.get("vorlaeufig")
    assert id(stativ) in f.zeitleiste.vorlaeufig and not f.zeitleiste.geister
    f.vorschlag_uebernehmen()
    assert abs(stativ.versatz - soll) < 0.002 and not f.vorschlaege and "vorlaeufig" not in stativ.sync
    assert "Platziert: Stativ" in f.korb.protokoll.toPlainText()
    f.rueckgaengig()                                   # zurück zu „vorläufig“ …
    st = f.p.kamera("Stativ").teile[0]
    assert st.versatz is not None and st.sync.get("vorlaeufig") and id(st) in f.vorschlaege
    f.rueckgaengig()                                   # … und in den Korb
    assert f.p.kamera("Stativ").teile[0].versatz is None


def test_ausrichten_ziehen_nur_im_modus_und_grenzen(sichtbar):
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    h1, h2 = f.p.kamera("Hand").teile
    v1, v2 = round(h1.versatz * 25), round(h2.versatz * 25)
    z.zentrieren(v1 + 100, 2.0)                        # 2 Pixel je Bild (Totzone ist 4 Pixel)
    y = zl.SPUREN_Y + zl.SPUR / 2                      # Spur 1 = Hand
    x = z._x(v1 + 100)
    _maus(z, "druck", x, y)                            # ohne Modus: nichts verschiebt sich
    _maus(z, "zug", x + 200, y)
    _maus(z, "los", x + 200, y)
    assert round(h1.versatz * 25) == v1
    f.ausrichten_setzen(True)                          # im Modus: verschieben erlaubt (keine Schlösser mehr)
    _maus(z, "druck", x, y)
    _maus(z, "zug", x + 10 * z.ppf, y)                # 10 Bilder nach rechts
    _maus(z, "los", x + 10 * z.ppf, y)
    assert round(h1.versatz * 25) == v1 + 10
    _maus(z, "druck", z._x(v1 + 100), y)               # weit nach rechts → stoppt an H2
    _maus(z, "zug", z._x(v2 + 500), y)
    _maus(z, "los", z._x(v2 + 500), y)
    assert round(h1.versatz * 25) + h1.frames == v2
    f._schritt(1, 1)                                   # → geht nicht weiter
    assert round(h1.versatz * 25) + h1.frames == v2
    f._schritt(-1, -5)
    assert round(h1.versatz * 25) + h1.frames == v2 - 5
    assert "Von Hand verschoben" in f.korb.protokoll.toPlainText()


def test_ausrichten_vor_den_anfang_und_ablegen(fenster):
    f = fenster
    f.ausrichten_setzen(True)
    stativ = f.p.kamera("Stativ").teile[0]
    schnitt = f.p.schnitt[1].ab
    f._clip_verschoben(stativ, -100)                   # vor den Anfang gezogen
    assert stativ.versatz == 0.0 and f.p.schnitt[1].ab == schnitt + 100
    assert f.p.master.teile[0].versatz == 4.0 and f.p.master_veraltet
    f.rueckgaengig()
    assert f.p.schnitt[1].ab == schnitt and not f.p.master_veraltet
    hand = f.p.kamera("Hand").teile
    h2 = hand[1]
    f.zeitleiste.gewaehlter_clip = h2
    f.zurueck_in_korb()
    assert h2.versatz is None
    f._clip_verschoben(h2, round(hand[0].versatz * 25) + 10, aus_korb=True)   # auf H1 → abgelehnt
    assert h2.versatz is None
    f._clip_verschoben(h2, 3000, aus_korb=True)
    assert round(h2.versatz * 25) == 3000
    f.ausrichten_setzen(False)
    assert not f.zeitleiste.entsperrt


def test_analyse_anwenden_teilen_rueckgaengig(fenster):
    f = fenster
    k = f.p.kamera("Stativ")
    t = k.teile[0]
    v = t.versatz
    f._analyse_anwenden([], {id(t): (k, t, [1000, 2000])})
    _warten(f)
    teile = f.p.kamera("Stativ").teile
    assert [(x.beginn, x.frames) for x in teile] == [(0, 1000), (1000, 1000), (2000, t.frames - 2000)]
    assert teile[1].versatz == pytest.approx(v + 40.0)            # Lage bleibt erhalten
    assert "Geteilt (Stativ)" in f.korb.protokoll.toPlainText()
    f.rueckgaengig()
    assert len(f.p.kamera("Stativ").teile) == 1


def test_drift_dialog_ohne_drift(fenster, monkeypatch):
    from konzertschnitt.gui import hauptfenster
    f = fenster
    gezeigt = []

    class Attrappe:
        def __init__(self, zeilen, gemeinsam, spanne, parent=None):
            gezeigt.append((zeilen, gemeinsam, spanne))

        def exec(self):
            return 0
    monkeypatch.setattr(hauptfenster, "DriftDialog", Attrappe)
    f.drift_pruefen()
    _warten(f)
    (zeilen, gemeinsam, spanne), = gezeigt
    assert len(zeilen) == 4 and abs(gemeinsam) < 30
    assert "Drift Hand" in f.korb.protokoll.toPlainText()




def test_leertaste_und_pfeile_trotz_fokus_im_korb(sichtbar, monkeypatch):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from konzertschnitt.gui import hauptfenster
    f = sichtbar
    monkeypatch.setattr(hauptfenster.QApplication, "activeWindow", staticmethod(lambda: f))
    f.korb.baum.setFocus()
    monkeypatch.setattr(hauptfenster.QApplication, "focusWidget", staticmethod(lambda: f.korb.baum))
    f.springen(500)

    def taste(key, mods=Qt.NoModifier):
        QtWidgets.QApplication.sendEvent(f.korb.baum, QKeyEvent(QEvent.KeyPress, key, mods))
    taste(Qt.Key_Right)
    taste(Qt.Key_Right)
    taste(Qt.Key_Left)
    assert f.zeitleiste.position == 501
    taste(Qt.Key_Right, Qt.ShiftModifier)            # Umschalt = 5 Bilder (überall gleich)
    assert f.zeitleiste.position == 506
    taste(Qt.Key_Right, Qt.AltModifier)              # Alt = 1 s
    assert f.zeitleiste.position == 531
    taste(Qt.Key_Space)
    assert f.programm.spielt
    taste(Qt.Key_Space)
    assert not f.programm.spielt


def test_import_laeuft_neben_dem_schneiden(fenster, material):
    """Import rechnet an einer Kopie; was währenddessen geschnitten wird, bleibt."""
    f = fenster
    ordner, _ = material
    from konzertschnitt.gui import hauptfenster

    class Dialog:
        def __init__(self, *a):
            pass

        def exec(self):
            return hauptfenster.QDialog.Accepted

        def werte(self):
            return "", [], {"Neu": [str(ordner / "Stativ_00001.MTS")]}
    hauptfenster.ImportDialog, alt = Dialog, hauptfenster.ImportDialog
    try:
        f.material_dialog()
        f.springen(1234)
        f.schnitt_setzen()                              # während der Import läuft
        _warten(f)
    finally:
        hauptfenster.ImportDialog = alt
    assert f.p.schnitt_bei(1234) is not None
    assert [k.name for k in f.p.kameras][-1] == "Neu" and f.p.kamera("Neu").teile[0].versatz is None
    assert "Import: 1 neue Datei" in f.korb.protokoll.toPlainText()


def test_review_sicherheit(sichtbar, monkeypatch):
    """Entf löscht nur den Schnitt am Kopf; Rückgängig nennt die Änderung;
    Clip-Ziehen hat eine Totzone; Entf im Korb trifft nicht die Zeitleiste."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from konzertschnitt.gui import hauptfenster, zeitleiste as zl
    f = sichtbar
    f.springen(1200)                                 # mitten in einem Abschnitt, kein Schnitt hier
    f.schnitt_entfernen()
    assert f.p.schnitt_bei(1000) is not None         # Abschnittsbeginn bleibt
    f.springen(1000)
    f.schnitt_entfernen()
    assert f.p.schnitt_bei(1000) is None
    f.rueckgaengig()
    assert f.p.schnitt_bei(1000) is not None
    assert "Rückgängig: Schnitt bei 0:00:40:00 entfernt" in f.korb.protokoll.toPlainText()
    # Totzone
    f.ausrichten_setzen(True)
    z = f.zeitleiste
    h1 = f.p.kamera("Hand").teile[0]
    v = h1.versatz
    y = zl.SPUREN_Y + zl.SPUR / 2
    _maus(z, "druck", z._x(800), y)
    _maus(z, "zug", z._x(800) + 2, y)
    _maus(z, "los", z._x(800) + 2, y)
    assert h1.versatz == v
    # Entf im Korb: ShortcutOverride wird vom Korb beansprucht
    monkeypatch.setattr(hauptfenster.QApplication, "activeWindow", staticmethod(lambda: f))
    monkeypatch.setattr(hauptfenster.QApplication, "focusWidget", staticmethod(lambda: f.korb.baum))
    ev = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_Delete, Qt.NoModifier)
    assert f.eventFilter(f.korb.baum, ev) and ev.isAccepted()


def test_modi_esc_und_band(fenster):
    f = fenster
    f.trimmen_setzen(True)
    f.ausrichten_setzen(True)                         # A beendet T
    assert f.ausrichten and not f.trimmen
    f.trimmen_setzen(True)                            # T beendet A
    assert f.trimmen and not f.ausrichten and "SCHNITTE BEARBEITEN" in f.modusband.text()
    f.zeitleiste.schnittGewaehlt.emit(1)
    assert f.zeitleiste.aktiver_schnitt is not None
    f.esc()                                           # 1. Schnittwahl aufheben
    assert f.trimmen and f.zeitleiste.aktiver_schnitt is None
    f.esc()                                           # 2. Modus beenden
    assert not f.trimmen and f.modusband.isHidden()
    f.vorschau_setzen(True)
    f.zeitleiste.auswahl = (10, 20)
    f.esc()
    assert f.zeitleiste.auswahl is None and f.vorschau
    f.esc()
    assert not f.vorschau


def test_tastatur_review(fenster):
    from konzertschnitt.projekt import Marker
    f = fenster
    f.springen(1200)
    f._schnitt_springen(-1)                           # ↑ = vorheriger Schnitt
    assert f.zeitleiste.position == 1000
    f.p.marker = [Marker(300, "A"), Marker(2000, "B")]
    f._lied_springen(1)
    assert f.zeitleiste.position == 2000
    f._lied_springen(-1)
    assert f.zeitleiste.position == 300
    f.jkl_l()
    assert f.programm.spielt
    f.jkl_l()
    assert f.programm.geschwindigkeit == 2.0
    f.jkl_k()
    assert not f.programm.spielt and f.programm.geschwindigkeit == 1.0
    f.springen(1000)
    f.jkl_j()
    assert f.programm.spielt and f.zeitleiste.position == 1000 - 75


def test_hilfe_und_knopfzustand(fenster):
    f = fenster
    html = f._hilfe_html()
    for text in ("Passend einfügen", "Schnitte bearbeiten", "Material ausrichten", "Vorheriges Lied", "Esc"):
        assert text in html, text
    assert not f.a_vorschlag_ok.isEnabled() and not f.a_passend.isEnabled()   # nichts im Korb, keine Vorschläge
    f.p.platzieren(f.p.kamera("Stativ").teile[0], None)
    f.korb.aktualisieren()
    assert f.a_passend.isEnabled() and not f.a_zurueck_korb.isEnabled()
    f.ausrichten_setzen(True)
    assert f.a_zurueck_korb.isEnabled()


def test_ausrichten_clip_rand_ziehen(sichtbar):
    """Doppelpfeil am Clip-Rand: kürzen/verlängern, Bild bleibt synchron."""
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    h1 = f.p.kamera("Hand").teile[0]
    v1, n1 = round(h1.versatz * 25), h1.frames
    f.ausrichten_setzen(True)
    z.zentrieren(v1 + 20, 4.0)
    y = zl.SPUREN_Y + zl.SPUR / 2
    assert z._rand_bei("kamera", 0, z._x(v1) + 2) == (h1, "anfang")
    _maus(z, "druck", z._x(v1) + 2, y)
    _maus(z, "zug", z._x(v1 + 20), y)
    _maus(z, "los", z._x(v1 + 20), y)
    assert (h1.beginn, h1.frames, round(h1.versatz * 25)) == (20, n1 - 20, v1 + 20)
    assert "gekürzt" in f.korb.protokoll.toPlainText()
    _maus(z, "druck", z._x(v1 + 20) + 1, y)            # zurück und darüber hinaus → Dateianfang
    _maus(z, "zug", z._x(v1 - 30), y)
    _maus(z, "los", z._x(v1 - 30), y)
    assert (h1.beginn, h1.frames, round(h1.versatz * 25)) == (0, n1, v1)
    f.rueckgaengig()                                   # Rückgängig stellt eine Kopie her
    assert f.p.kamera("Hand").teile[0].beginn == 20


def test_ausrichten_pultton_teilen_entfernen_ersetzen(fenster, material, tmp_path, monkeypatch):
    import shutil

    from konzertschnitt.gui import hauptfenster
    f = fenster
    m = f.p.master.teile[0]
    f.zeitleiste.gewaehlter_clip = m
    f.clip_teilen()                                    # ohne Modus: nur Hinweis
    assert len(f.p.master.teile) == 1
    f.ausrichten_setzen(True)
    f.zeitleiste.gewaehlter_clip = m
    f.zeitleiste.position = 1000
    f.clip_teilen(m)
    a, b = f.p.master.teile
    assert a is m and b.versatz == pytest.approx(40.0)
    f.clip_entfernen(b)
    assert f.p.master.teile == [m] and m.dauer == pytest.approx(40.0)
    neu = tmp_path / "Pultton repariert.wav"
    shutil.copy(material[0] / "Mischpult.wav", neu)
    monkeypatch.setattr(hauptfenster.QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(neu), "")))
    f.clip_ersetzen(m)
    _warten(f)
    assert len(f.p.master.teile) == 1
    t = f.p.master.teile[0]
    assert f.p.datei(t.datei) == neu.resolve() and t.versatz == 0.0 and t.messung["methode"] == "bezug"
    assert f.p.master_einfach() and f.p.datei(f.p.master.datei) == neu.resolve()
    f.rueckgaengig()
    f.rueckgaengig()                                   # Ersetzen und Import zurück
    assert [x.datei for x in f.p.master.teile] == [m.datei]


def test_ausrichten_pultton_welle_wandert_mit(sichtbar):
    """Kein Geist: Wellenform und Lücke folgen dem verschobenen Pultton-Clip sofort."""
    from PySide6.QtGui import QColor

    from konzertschnitt import sync
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    m = f.p.master.teile[0]
    z.teil_envs[m.datei] = sync.teil_huellkurve(f.p, m)
    f.ausrichten_setzen(True)
    z.zentrieren(150, 2.0)
    f._clip_verschoben(m, 200)                          # Pultton 8 s nach hinten
    assert z._pultton_uebergaenge()[0][:2] == (0, 200)  # Lücke vorn, sofort
    assert f.p.master_veraltet
    QtWidgets.QApplication.processEvents()
    bild = z.grab().toImage()
    ym = zl.SPUREN_Y + len(f.p.kameras) * zl.SPUR          # Oberkante der Pultton-Spur

    def welle(x0, x1):
        return sum(1 for x in range(int(x0), int(x1)) for y in range(ym, ym + zl.MASTER)
                   if QColor(bild.pixel(x, y)).name() == "#5fb0b0")
    assert welle(max(zl.KOPF, z._x(5)), z._x(195)) == 0     # alte Lage: keine Welle mehr
    assert welle(z._x(205), z._x(295)) > 50                 # neue Lage: Welle da
    # beim Ziehen (noch nicht losgelassen) folgen Lücke und Welle schon der Maus
    ymitte = ym + zl.MASTER / 2
    _maus(z, "druck", z._x(400), ymitte)
    _maus(z, "zug", z._x(400) + 50 * z.ppf, ymitte)
    assert z._pultton_uebergaenge()[0][:2] == (0, 250)
    _maus(z, "los", z._x(400) + 50 * z.ppf, ymitte)
    assert round(m.versatz * 25) == 250


class _Video:
    """Ersatz für den mpv-Player in der Clip-Ansicht."""

    @staticmethod
    def klasse():
        from PySide6.QtWidgets import QWidget

        class Video(QWidget):
            def __init__(self, *a, **k):
                super().__init__()
                self.pos, self._spielt = 0, False

            def laden(self, quelle, fps, namen, start=0, lavfi=None):
                self.pos = start

            def ansicht(self, *a, **k):
                pass

            def springen(self, f):
                self.pos = f

            def frame(self):
                return self.pos

            def abspielen_umschalten(self):
                self._spielt = not self._spielt

            def pause(self):
                self._spielt = False

            @property
            def spielt(self):
                return self._spielt

            def schliessen(self):
                pass
        return Video


@pytest.fixture
def clipansicht(fenster, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from konzertschnitt.gui import analyse
    monkeypatch.setattr(analyse, "Player", _Video.klasse())
    monkeypatch.setattr(analyse.sync, "teil_huellkurve", lambda p, t: None)
    t = fenster.p.kamera("Hand").teile[0]

    def oeffnen(eintraege):
        d = analyse.ClipAnsicht(fenster.p, t, eintraege)
        d.resize(1200, 800)
        d.show()
        for _ in range(5):
            QApplication.processEvents()
        return d
    return oeffnen


def _taste(d, k, m=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    QTest.keyClick(QApplication.focusWidget() or d, k, m or Qt.NoModifier)   # wie echte Tastatur


def test_clip_ansicht_abspielen_mit_tasten_und_knopf(clipansicht):
    """Leertaste/Pfeile landen beim Dialog (nicht auf „Schnitte übernehmen“), Play-Knopf spielt."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    d = clipansicht([500])
    assert QApplication.focusWidget() is d
    _taste(d, Qt.Key_Space)
    assert d.player.spielt and d.isVisible() and d.knoepfe["play"].text() == "⏸"
    _taste(d, Qt.Key_Space)
    assert not d.player.spielt
    _taste(d, Qt.Key_Right)
    _taste(d, Qt.Key_Right, Qt.ShiftModifier)
    assert d.leiste.position == 6
    _taste(d, Qt.Key_Left)
    assert d.leiste.position == 5
    d.knoepfe["play"].click()
    assert d.player.spielt and d.isVisible()
    d.reject()


def test_clip_ansicht_schnitte_nur_am_anfasser(clipansicht):
    """Klick in Welle/Lineal bewegt nur den Abspielkopf; Anfasser erst nach der Totzone."""
    d = clipansicht([[500, "Ton springt", True, True], [900, "harter Bildwechsel", True, False]])
    l = d.leiste
    l.zoom_setzen(2.0, 500)
    welle_y = l.LINEAL + l.GRIFF + 30
    griff_y = l.LINEAL + l.GRIFF / 2
    _maus(l, "druck", l._x(500), welle_y)            # direkt auf der Schnittlinie in der Welle
    _maus(l, "zug", l._x(520), welle_y)
    _maus(l, "los", l._x(520), welle_y)
    assert d.schnitte == [500, 900] and l.position == 520 and l.aktiv is None
    _maus(l, "druck", l._x(500), griff_y)            # Anfasser: wählt und springt
    _maus(l, "zug", l._x(500) + 3, griff_y)          # Zittern
    _maus(l, "los", l._x(500) + 3, griff_y)
    assert d.schnitte == [500, 900] and l.aktiv == 0 and l.position == 500
    _maus(l, "druck", l._x(500), griff_y)
    _maus(l, "zug", l._x(510), griff_y)
    _maus(l, "los", l._x(510), griff_y)
    assert d.schnitte == [510, 900]
    d.reject()


def test_clip_ansicht_vorschlaege_springen_holen_abwaehlen(clipansicht):
    from PySide6.QtCore import Qt
    d = clipansicht([[500, "Ton springt", True, True], [900, "harter Bildwechsel", True, False]])
    l = d.leiste
    _taste(d, Qt.Key_Down)                            # → 500
    assert l.position == 500 and l.aktiv == 0
    _taste(d, Qt.Key_Down)                            # → 900 (unsicher)
    assert l.position == 900 and l.aktiv == 1 and "unsicher" in d.info.text()
    _taste(d, Qt.Key_Delete)                          # abwählen: bleibt gestrichelt sichtbar
    assert d.schnitte == [500] and len(d.eintraege) == 2
    _taste(d, Qt.Key_Right)
    _taste(d, Qt.Key_Right)                           # Pfeile: nur Abspielkopf
    assert l.position == 902 and d.eintraege[1][0] == 900
    _taste(d, Qt.Key_C)                               # gewählten Vorschlag bildgenau hierher holen
    assert d.schnitte == [500, 902]
    _taste(d, Qt.Key_Escape)                          # Auswahl weg
    assert l.aktiv is None and d.isVisible()
    _taste(d, Qt.Key_Home)
    for _ in range(3):
        _taste(d, Qt.Key_Right, Qt.AltModifier)       # 3 s = 75 Bilder
    _taste(d, Qt.Key_C)                               # ohne Auswahl: neuer Schnitt
    assert d.schnitte == [75, 500, 902]
    _taste(d, Qt.Key_Delete)                          # eigener Schnitt: verschwindet ganz
    assert d.schnitte == [500, 902] and len(d.eintraege) == 2
    d.reject()


def test_clip_ansicht_zoom(clipansicht):
    from PySide6.QtCore import Qt
    d = clipansicht([500])
    l = d.leiste
    ganz = l._ppf()
    d.springen(1000)
    _taste(d, Qt.Key_Z)                               # bildgenau um den Abspielkopf
    assert l._ppf() == l.PPF_BILD and l.RAND <= l._x(1000) <= l.width() - l.RAND
    assert d.bildlauf.maximum() > 0 and abs(d.bildlauf.value() - int(l.links)) <= 1
    _taste(d, Qt.Key_Minus)
    assert l._ppf() == l.PPF_BILD / 2
    d.bildlauf.setValue(0)                            # Bildlaufleiste verschiebt
    assert l.links == 0
    _taste(d, Qt.Key_0, Qt.ControlModifier)
    assert l._ppf() == ganz
    d.reject()


def test_analyse_unsichere_stellen_angekreuzt(fenster):
    from konzertschnitt.analyse import Bericht, Fund
    from konzertschnitt.gui.analyse import AnalyseDialog
    k = fenster.p.kamera("Hand")
    b = Bericht(kamera=k, teil=k.teile[0], funde=[Fund(300, "Ton springt", True), Fund(800, "Bildwechsel", False)])
    d = AnalyseDialog(fenster.p, [b])
    _, teilen = d.ergebnis()
    assert teilen[id(k.teile[0])][2] == [300, 800]
    d.reject()


def test_platzierten_clip_im_schnitteditor_teilen(fenster, monkeypatch):
    """Clip liegt schon (ausgerichtet) – im Schnitteditor geteilt behalten die Teile ihre Lage."""
    from konzertschnitt.gui import hauptfenster

    class Editor:
        def __init__(self, projekt, teil, eintraege, parent=None):
            self.schnitte = [400, 900]

        def exec(self):
            return hauptfenster.QDialog.Accepted
    monkeypatch.setattr(hauptfenster, "ClipAnsicht", Editor)
    f = fenster
    t = f.p.kamera("Hand").teile[0]
    v = round(t.versatz * 25)
    f.ausrichten_setzen(True)
    f.clip_schnitteditor(t)
    teile = f.p.kamera("Hand").teile
    assert [(x.beginn, x.frames, round(x.versatz * 25)) for x in teile[:3]] == \
        [(0, 400, v), (400, 500, v + 400), (900, t.frames - 900, v + 900)]
    assert "im Schnitteditor geteilt" in f.korb.protokoll.toPlainText()
    f.rueckgaengig()
    assert len(f.p.kamera("Hand").teile) == 2


def test_clip_ansicht_nur_gewaehlter_schnitt(clipansicht):
    """Entf/„Nicht schneiden“ nur mit Auswahl; erster Klick wählt, erst der gewählte lässt sich ziehen."""
    from PySide6.QtCore import Qt
    d = clipansicht([[500, "Ton springt", True, True], [900, "Bildwechsel", True, False]])
    l = d.leiste
    assert not d.knoepfe["weg"].isEnabled() and d.knoepfe["schnitt"].text() == "✂ Neuer Schnitt hier"
    d.springen(500)                                   # Abspielkopf genau auf einem Schnitt – aber nicht gewählt
    _taste(d, Qt.Key_Delete)
    assert d.schnitte == [500, 900]
    l.zoom_setzen(2.0, 700)
    griff_y = l.LINEAL + l.GRIFF / 2
    _maus(l, "druck", l._x(900), griff_y)            # nicht gewählt: Ziehen wählt nur
    _maus(l, "zug", l._x(950), griff_y)
    _maus(l, "los", l._x(950), griff_y)
    assert d.schnitte == [500, 900] and l.aktiv == 1
    assert d.knoepfe["weg"].isEnabled() and d.knoepfe["schnitt"].text() == "✂ Gewählten hierher"
    _maus(l, "druck", l._x(900), griff_y)            # jetzt gewählt: zieht
    _maus(l, "zug", l._x(950), griff_y)
    _maus(l, "los", l._x(950), griff_y)
    assert d.schnitte == [500, 950]
    d.knoepfe["weg"].click()
    assert d.schnitte == [500] and d.knoepfe["weg"].text() == "✓ Doch schneiden"
    d.knoepfe["weg"].click()
    assert d.schnitte == [500, 950]
    d.reject()


def test_korb_zeigt_nur_moegliche_aktionen(fenster):
    from PySide6.QtCore import Qt
    f = fenster
    korb = f.korb

    def knoepfe():
        return [[a.iconText() for a in zeile] for zeile in korb._knopf_zeilen]
    f.korb.aktualisieren()
    assert knoepfe() == [[f.a_import.iconText()]]               # alles platziert: nur „Material …“
    assert "Alles platziert" in korb.hinweis.text()
    h1, h2 = f.p.kamera("Hand").teile
    f.p.platzieren(h2, None)
    f.p.platzieren(f.p.kamera("Seite").teile[0], None)
    korb.aktualisieren()
    assert knoepfe()[1] == ["Alle 2 im Korb passend einfügen", "Schritt für Schritt einfügen"]
    assert "noch im Korb" in korb.hinweis.text()
    item = next(korb.baum.topLevelItem(i).child(j) for i in range(korb.baum.topLevelItemCount())
                for j in range(korb.baum.topLevelItem(i).childCount())
                if korb.baum.topLevelItem(i).child(j).data(0, Qt.UserRole) is h2)
    item.setSelected(True)
    assert knoepfe()[1:] == [["Passend einfügen (1 gewählt)"], ["Takes suchen (1 Clip) …"]]
    korb.baum.clearSelection()
    texte = [e[0] for e in f.korb_menue(h1, []) if isinstance(e, tuple)]
    assert "Zum Clip springen" in texte and "Zurück in den Korb" not in texte      # nicht beim Ausrichten
    assert any(isinstance(e, str) for e in f.korb_menue(h1, []))               # Hinweis, wo es geht
    f.ausrichten_setzen(True)
    texte = [e[0] for e in f.korb_menue(h1, []) if isinstance(e, tuple)]
    assert "Zurück in den Korb" in texte and "Im Schnitteditor teilen …" in texte
    texte = [e[0] for e in f.korb_menue(h2, []) if isinstance(e, tuple)]
    assert texte[0].startswith("Ansehen") and "Passend einfügen (per Ton)" in texte and "Aus dem Projekt entfernen" in texte


def test_ausrichten_rechteck_und_gruppe(sichtbar):
    """Umschalt+Ziehen markiert Clips aus mehreren Spuren; gemeinsam ziehen, ←/→, Entf."""
    from PySide6.QtCore import Qt
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    h1, h2 = f.p.kamera("Hand").teile
    seite = f.p.kamera("Seite").teile[0]
    f.ausrichten_setzen(True)
    vh2, vs = round(h2.versatz * 25), round(seite.versatz * 25)
    z.zentrieren(vh2 + 200, 0.5)
    y_hand, y_seite = zl.SPUREN_Y + zl.SPUR / 2, zl.SPUREN_Y + 1.5 * zl.SPUR
    # Rechteck über Hand und Seite, nur im Bereich von H2
    _maus(z, "druck", z._x(vh2 + 50), y_hand - 10, mods=Qt.ShiftModifier)
    _maus(z, "zug", z._x(vh2 + 300), y_seite + 10, mods=Qt.ShiftModifier)
    _maus(z, "los", z._x(vh2 + 300), y_seite + 10, mods=Qt.ShiftModifier)
    assert {id(t) for t in z.markierte()} == {id(h2), id(seite)}
    # Umschalt+Klick nimmt H2 wieder heraus und wieder dazu
    _maus(z, "druck", z._x(vh2 + 100), y_hand, mods=Qt.ShiftModifier)
    _maus(z, "los", z._x(vh2 + 100), y_hand, mods=Qt.ShiftModifier)
    assert [id(t) for t in z.markierte()] == [id(seite)]
    _maus(z, "druck", z._x(vh2 + 100), y_hand, mods=Qt.ShiftModifier)
    _maus(z, "los", z._x(vh2 + 100), y_hand, mods=Qt.ShiftModifier)
    assert len(z.markierte()) == 2
    # gemeinsam ziehen: beide um +20 Bilder
    _maus(z, "druck", z._x(vh2 + 100), y_hand)
    _maus(z, "zug", z._x(vh2 + 120), y_hand)
    _maus(z, "los", z._x(vh2 + 120), y_hand)
    assert (round(h2.versatz * 25), round(seite.versatz * 25)) == (vh2 + 20, vs + 20)
    f._clip_ruecken(-5)
    assert (round(h2.versatz * 25), round(seite.versatz * 25)) == (vh2 + 15, vs + 15)
    assert "2 Clips gemeinsam" in f.korb.protokoll.toPlainText()
    f.zurueck_in_korb()
    assert h2.versatz is None and seite.versatz is None and not z.markierte()
    f.rueckgaengig()
    assert f.p.kamera("Seite").teile[0].versatz is not None


def test_zoom_luft_hinter_letztem_clip(sichtbar):
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    z.alles_zeigen()
    QtWidgets.QApplication.processEvents()
    ende = z._xa(z.achse.laenge)
    assert abs(ende - (z.width() - zl.LUFT_PX)) <= 1             # ≈ 2 cm Luft
    assert not f.bildlauf.isVisible()                            # kein Bildlauf beim ganzen Konzert
    z.zoomen(4)
    QtWidgets.QApplication.processEvents()
    assert f.bildlauf.isVisible() and f.bildlauf.maximum() > 0
    z.verschieben_auf(10 ** 9)                                   # ganz nach rechts: Ende + Luft am Rand
    assert abs(z._xa(z.achse.laenge) - (z.width() - zl.LUFT_PX)) <= 1


def test_wiedergabespur_luecke_nach_entfernen(sichtbar):
    """Clip entfernt → in der Wiedergabespur einfach schwarz, kein rotes Kreuzmuster."""
    from PySide6.QtGui import QColor
    from konzertschnitt.gui import zeitleiste as zl
    f = sichtbar
    z = f.zeitleiste
    seite = f.p.kamera("Seite").teile[0]                 # Seite liegt 0–1000 in der Wiedergabespur
    f.p.entfernen(seite)
    z.alles_zeigen()
    QtWidgets.QApplication.processEvents()
    bild = z.grab().toImage()
    y = zl.WIEDER_Y + zl.WIEDER // 2
    farben = {QColor(bild.pixel(x, y)).name() for x in range(int(z._x(50)), int(z._x(950)))}
    assert farben == {"#10141c"}                         # leer – Wiedergabespur ist gewählt (heller Grund)
    assert any(QColor(bild.pixel(x, y)).name() != "#10141c" for x in range(int(z._x(1100)), int(z._x(1400))))


def test_vorschlag_vorlaeufig_naechster_verwerfen(fenster):
    """Vorschlag liegt vorläufig; N legt ihn an den nächsten Treffer, ✗ zurück in den Korb."""
    from konzertschnitt.sync import SyncErgebnis
    f = fenster
    h2 = f.p.kamera("Hand").teile[1]
    v = round(h2.versatz * 25)
    f.p.platzieren(h2, None)
    tr = [SyncErgebnis(versatz=w / 25, ton_versatz=w / 25, guete=g, streuung_ms=0.1, drift_ppm=0, fenster=5)
          for w, g in ((v, 9.0), (v + 300, 4.0))]
    f.vorschlaege[id(h2)] = (h2, tr, 0)
    assert f._vorlaeufig_ablegen(h2, tr, 0)
    f._geister()
    assert round(h2.versatz * 25) == v and id(h2) in f.zeitleiste.vorlaeufig
    f.korb.auswaehlen([h2])
    f.vorschlag_weiter()                                   # N: zweiter Treffer, liegt wieder vorläufig
    assert round(h2.versatz * 25) == v + 300 and h2.sync.get("vorlaeufig")
    assert f.zeitleiste.position == v + 300
    f.vorschlag_verwerfen()
    assert h2.versatz is None and not f.vorschlaege and "vorlaeufig" not in h2.sync
    f.rueckgaengig()                                       # Verwerfen zurück: wieder vorläufig und Vorschlag
    h2 = f.p.kamera("Hand").teile[1]
    assert round(h2.versatz * 25) == v + 300 and id(h2) in f.vorschlaege

def test_vorschlag_in_der_spur_anklicken_und_ablegen(sichtbar, monkeypatch):
    """Klick auf den gestrichelten Vorschlag wählt ihn (Spur, Korb); Rechtsklick → übernehmen."""
    from PySide6.QtCore import Qt
    from konzertschnitt.gui import zeitleiste as zl
    from konzertschnitt.sync import SyncErgebnis
    f = sichtbar
    z = f.zeitleiste
    stativ = f.p.kamera("Stativ").teile[0]
    v = round(stativ.versatz * 25)
    f.p.platzieren(stativ, None)
    e = SyncErgebnis(versatz=v / 25, ton_versatz=v / 25, guete=9.0, streuung_ms=0.1, drift_ppm=0, fenster=5)
    f.vorschlaege[id(stativ)] = (stativ, [e], 0)
    f._geister()
    z.alles_zeigen()
    y = zl.SPUREN_Y + 2.5 * zl.SPUR                       # Spur 3 = Stativ
    _maus(z, "druck", z._x(v + 500), y)
    _maus(z, "los", z._x(v + 500), y)
    assert z.gewaehlt == 0 and f.korb.gewaehlte_teile() == [stativ] and stativ.versatz is None
    f._vorschlag_aktion(stativ, "ok")                     # = Rechtsklick „übernehmen“
    assert round(stativ.versatz * 25) == v and not f.vorschlaege


def test_vorlaeufige_vorschlaege_ueberstehen_neues_oeffnen(fenster):
    from konzertschnitt.sync import SyncErgebnis
    f = fenster
    st = f.p.kamera("Stativ").teile[0]
    v = round(st.versatz * 25)
    f.p.platzieren(st, None)
    e = SyncErgebnis(versatz=v / 25, ton_versatz=v / 25, guete=7.5, streuung_ms=0.2, drift_ppm=0, fenster=4)
    f.vorschlaege[id(st)] = (st, [e], 0)
    f._vorlaeufig_ablegen(st, [e], 0)
    f._speichern()
    f.oeffnen(f.p.pfad)
    st = f.p.kamera("Stativ").teile[0]
    assert round(st.versatz * 25) == v and id(st) in f.vorschlaege and id(st) in f.zeitleiste.vorlaeufig
    f.vorschlag_uebernehmen()
    assert "vorlaeufig" not in st.sync and not f.vorschlaege


def test_seitenleiste_ausblenden(sichtbar):
    f = sichtbar
    assert f.dock.isVisible()
    breite = f.zeitleiste.width()
    f.a_seitenleiste.trigger()                              # F9
    QtWidgets.QApplication.processEvents()
    assert not f.dock.isVisible() and f.zeitleiste.width() > breite
    f.a_seitenleiste.trigger()
    QtWidgets.QApplication.processEvents()
    assert f.dock.isVisible()


def test_clip_neu_einmessen(fenster):
    """Clip liegt 300 ms daneben → Neu einmessen (E) holt ihn an die Ton-Lage zurück."""
    f = fenster
    st = f.p.kamera("Stativ").teile[0]
    soll = st.versatz
    st.versatz = soll + 0.3
    f.zeitleiste.gewaehlter_clip = st
    f.clip_neu_einmessen()                                # ohne Modus: nur Hinweis
    assert not f._job and st.versatz == pytest.approx(soll + 0.3)
    f.ausrichten_setzen(True)
    f.zeitleiste.gewaehlter_clip = st
    f.clip_neu_einmessen()
    _warten(f)
    assert st.versatz == pytest.approx(soll, abs=0.002)
    assert "Neu eingemessen: Stativ" in f.korb.protokoll.toPlainText()
    # … aber nur als Vorschlag: liegt vorläufig, → = bisherige Lage, ✓ bestätigt
    assert st.sync.get("vorlaeufig") and id(st) in f.vorschlaege and id(st) in f.zeitleiste.vorlaeufig
    knoepfe = {k[2]: k[3] for k in f.zeitleiste.vorschlag_knoepfe() if k[1] is st}
    assert knoepfe == {"ok": True, "weiter": True, "weg": True}
    f.korb.auswaehlen([st])
    f.vorschlag_weiter()
    assert st.versatz == pytest.approx(soll + 0.3) and st.sync.get("vorlaeufig")
    assert "bisherige Lage" in f.korb._zustand(f.p, st, 25.0)[1]
    f.vorschlag_weiter()                                  # wieder die gemessene Lage
    f.korb.auswaehlen([st])
    f.vorschlag_uebernehmen()
    assert st.versatz == pytest.approx(soll, abs=0.002) and not st.sync.get("vorlaeufig")
    assert id(st) not in f.vorschlaege and st.sync["methode"] == "auto"
    f.rueckgaengig()                                      # ✓ rückgängig
    f.rueckgaengig()                                      # → rückgängig
    f.rueckgaengig()                                      # → rückgängig
    f.rueckgaengig()                                      # Neu einmessen rückgängig
    assert f.p.kamera("Stativ").teile[0].versatz == pytest.approx(soll + 0.3)
    assert not f.p.kamera("Stativ").teile[0].sync.get("vorlaeufig")


def test_platz_schaffen_fuer_ueberlappenden_vorschlag(fenster, monkeypatch):
    """Zweiter Teil derselben Kamera überlappt: Pultton-Teil 2 samt Anhang nach hinten, Vorschlag liegt dann."""
    from konzertschnitt.gui import hauptfenster
    from konzertschnitt.projekt import MasterTeil
    from konzertschnitt.sync import SyncErgebnis
    f = fenster
    p = f.p
    m1 = p.master.teile[0]                                       # Mischpult.wav 0–150 s
    m2 = MasterTeil(m1.datei, dauer=40.0, datei_dauer=150.0, versatz=100.0, beginn=0.0)
    m1.dauer = 60.0                                              # Teil 1: 0–60 s, Teil 2 ab 100 s
    p.master.teile.append(m2)
    h1, h2 = p.kamera("Hand").teile                              # H1 ab 4,37 s (Datei bis ~69 s)
    p.platzieren(h2, None)
    e = SyncErgebnis(versatz=50.0, ton_versatz=50.0, guete=9.0, streuung_ms=1.0, drift_ppm=0, fenster=5)
    f.vorschlaege[id(h2)] = (h2, [e], 0)                         # 50–116 s: überlappt H1, Ton über m2
    f._geister()
    assert h2.versatz is None and not f.zeitleiste.geister[0][3]
    monkeypatch.setattr(hauptfenster.QMessageBox, "question", staticmethod(lambda *a, **k: hauptfenster.QMessageBox.Yes))
    f.platz_schaffen(h2)
    h1_ende = round(h1.versatz * 25) - h1.beginn + p.datei_frames(h1)
    assert h2.versatz is not None and round(h2.versatz * 25) == h1_ende           # direkt hinter H1
    assert m2.versatz == pytest.approx(100.0 + (h1_ende - 1250) / 25)
    assert "Pause verlängert" in f.korb.protokoll.toPlainText()
    f.rueckgaengig()
    assert f.p.master.teile[1].versatz == pytest.approx(100.0)


def test_vorschau_fuer_clips_im_korb(fenster, monkeypatch):
    """Doppelklick auf einen Clip im Korb öffnet die Vorschau; ↑/↓ blättert; Entfernen nimmt genau diesen."""
    from konzertschnitt.gui import analyse
    monkeypatch.setattr(analyse, "Player", _Video.klasse())
    monkeypatch.setattr(analyse.sync, "teil_huellkurve", lambda p, t: None)
    f = fenster
    h2 = f.p.kamera("Hand").teile[1]
    st = f.p.kamera("Stativ").teile[0]
    f.p.platzieren(h2, None)
    f.p.platzieren(st, None)
    f.korb.aktualisieren()
    f._teil_zeigen(h2)                                      # = Doppelklick im Korb
    d = f._vorschau_fenster
    assert d is not None and d.isVisible() and d.teil is h2 and d.nur_ansehen
    assert not d.knoepfe["schnitt"].isVisible() and "im Korb" in d.info.text()
    f._vorschau_blaettern(1)
    assert d.teil is st and f.korb.gewaehlte_teile() == [st]
    f._vorschau_blaettern(-1)
    assert d.teil is h2
    f._vorschau_aktion("entfernen")
    assert h2 not in f.p.kamera("Hand").teile and d.teil is st
    f.rueckgaengig()
    assert len(f.p.kamera("Hand").teile) == 2
    d.close()


def test_schritt_fuer_schritt_einfuegen(fenster):
    """Geteilte Aufnahme im Korb: immer nur ein Stück liegt vorläufig; nach ✓/✗ kommt das nächste."""
    from konzertschnitt import analyse
    f = fenster
    k = f.p.kamera("Stativ")
    stuecke = analyse.teilen(f.p, k, k.teile[0], [1000, 2000])
    soll = {id(t): t.versatz for t in stuecke}
    for t in stuecke:
        f.p.platzieren(t, None)
    f.korb.aktualisieren()
    f.korb.auswaehlen(stuecke)
    f.schrittweise_einfuegen()
    _warten(f)
    erstes = f._runde["aktuell"]
    assert erstes is not None and erstes.sync.get("vorlaeufig")
    assert sum(t.versatz is not None for t in stuecke) == 1                 # nur einer liegt
    assert erstes.versatz == pytest.approx(soll[id(erstes)], abs=0.002)
    f.korb.auswaehlen([erstes])
    f.vorschlag_uebernehmen()                                               # ✓ → nächster Schritt
    QtWidgets.QApplication.processEvents()
    _warten(f)
    zweites = f._runde["aktuell"]
    assert zweites is not None and zweites is not erstes
    assert zweites.versatz == pytest.approx(soll[id(zweites)], abs=0.002)
    f.korb.auswaehlen([zweites])
    f.vorschlag_verwerfen()                                                 # ✗ → bleibt im Korb
    QtWidgets.QApplication.processEvents()
    _warten(f)
    drittes = f._runde["aktuell"] if f._runde else None
    assert zweites.versatz is None
    if drittes is not None:
        f.esc()                                                             # Esc beendet die Runde
    assert f._runde is None and "Schritt für Schritt beendet" in f.korb.protokoll.toPlainText()


def test_korb_laenge_und_sortieren(fenster):
    from PySide6.QtCore import Qt
    f = fenster
    for k in f.p.kameras:
        for t in k.teile:
            f.p.platzieren(t, None)
    f.korb.aktualisieren()
    b = f.korb.baum
    assert b.headerItem().text(1) == "Länge"
    hand = next(b.topLevelItem(i) for i in range(b.topLevelItemCount()) if b.topLevelItem(i).text(0) == "Hand")
    assert [hand.child(j).text(1) for j in range(hand.childCount())] == ["1:05", "1:06"]
    b.sortByColumn(1, Qt.DescendingOrder)                   # lange Stücke zuerst
    assert [hand.child(j).text(1) for j in range(hand.childCount())] == ["1:06", "1:05"]
    assert [b.topLevelItem(i).text(0) for i in range(b.topLevelItemCount())][:2] == ["Pultton", "Hand"]


def test_vorschlag_knoepfe_am_clip(sichtbar):
    """✓ → ✗ sitzen rechts am vorläufig abgelegten Clip; der Korb bietet sie nicht mehr an."""
    from konzertschnitt import sync
    f = sichtbar
    z = f.zeitleiste
    p = f.p
    h2 = p.kamera("Hand").teile[1]
    v = h2.versatz

    def vorschlagen(n):
        p.platzieren(h2, None)
        liste = [sync.SyncErgebnis(versatz=v, ton_versatz=v, guete=5.0, streuung_ms=0.1, drift_ppm=0.0, fenster=4,
                                   bezug=p.verschoben) for _ in range(n)]
        f.vorschlaege[id(h2)] = (h2, liste, 0)
        assert f._vorlaeufig_ablegen(h2, liste, 0)
        f._material_geaendert()
        z.alles_zeigen()

    def knopf(akt):
        return next(k for k in z.vorschlag_knoepfe() if k[1] is h2 and k[2] == akt)

    def klick(akt):
        r = knopf(akt)[0]
        _maus(z, "druck", r.center().x(), r.center().y())
        _maus(z, "los", r.center().x(), r.center().y())

    vorschlagen(1)
    assert not knopf("weiter")[3] and knopf("ok")[3]               # nur ein Treffer → Pfeil grau
    r = knopf("weg")[0]
    assert r.right() <= z.width()
    texte = [e[0] for e in f.korb_menue(h2, []) if isinstance(e, tuple)]
    assert not any("übernehmen" in t or "verwerfen" in t or "Nächster" in t for t in texte)
    assert all(f.a_vorschlag_ok not in zeile for zeile in f.korb._knopf_zeilen)
    klick("weiter")                                                # grau: nichts passiert
    assert id(h2) in f.vorschlaege
    klick("ok")
    assert id(h2) not in f.vorschlaege and h2.versatz == v and not h2.sync.get("vorlaeufig")

    vorschlagen(2)
    assert knopf("weiter")[3]
    klick("weiter")
    assert f.vorschlaege[id(h2)][2] == 1
    klick("weg")
    assert id(h2) not in f.vorschlaege and h2.versatz is None


def test_vorschlag_knoepfe_am_rechten_rand(sichtbar):
    """Reicht der Vorschlag über den sichtbaren Bereich hinaus, sitzen die Knöpfe am rechten Rand."""
    from konzertschnitt import sync
    f = sichtbar
    z = f.zeitleiste
    p = f.p
    h2 = p.kamera("Hand").teile[1]
    v = h2.versatz
    p.platzieren(h2, None)
    liste = [sync.SyncErgebnis(versatz=v, ton_versatz=v, guete=5.0, streuung_ms=0.1, drift_ppm=0.0, fenster=4,
                               bezug=p.verschoben)]
    f.vorschlaege[id(h2)] = (h2, liste, 0)
    f._vorlaeufig_ablegen(h2, liste, 0)
    f._material_geaendert()
    z.zentrieren(round(v * float(p.fps)) + 5, ppf=4)                # stark gezoomt, Clipende weit rechts draußen
    r = next(k[0] for k in z.vorschlag_knoepfe() if k[1] is h2 and k[2] == "weg")
    assert z.width() - 12 <= r.right() <= z.width()


def test_korb_umbenennen(fenster):
    from PySide6.QtCore import Qt
    from konzertschnitt.projekt import Projekt
    f = fenster
    h1 = f.p.kamera("Hand").teile[0]
    datei = h1.name
    f.clip_umbenennen(h1, "  Lied 3 ")
    assert h1.titel == "Lied 3" and h1.name == "Lied 3" and f._teil_name(h1) == "Lied 3"
    item = next(f.korb.baum.topLevelItem(i).child(j) for i in range(f.korb.baum.topLevelItemCount())
                for j in range(f.korb.baum.topLevelItem(i).childCount())
                if f.korb.baum.topLevelItem(i).child(j).data(0, Qt.UserRole) is h1)
    assert item.text(0) == "Lied 3"
    f.p.speichern()
    assert Projekt.laden(f.p.pfad).kamera("Hand").teile[0].name == "Lied 3"
    f.rueckgaengig()
    h1 = f.p.kamera("Hand").teile[0]
    assert h1.name == datei
    # direkt im Baum bearbeitet (F2) – Ergebnis kommt nach dem Signal an
    item = next(f.korb.baum.topLevelItem(i).child(j) for i in range(f.korb.baum.topLevelItemCount())
                for j in range(f.korb.baum.topLevelItem(i).childCount())
                if f.korb.baum.topLevelItem(i).child(j).data(0, Qt.UserRole) is h1)
    assert item.flags() & Qt.ItemIsEditable
    item.setText(0, "Zugabe")
    QtWidgets.QApplication.processEvents()
    assert h1.titel == "Zugabe"
    f.clip_umbenennen(h1, "")                                      # leer = wieder Dateiname
    assert h1.titel == "" and h1.name == datei
    mt = f.p.master.teile[0]
    f.clip_umbenennen(mt, "Pult 1. Hälfte")
    assert f._teil_name(mt) == "Pultton Pult 1. Hälfte"
    assert "Umbenennen\tF2" in [e[0] for e in f.korb_menue(h1, []) if isinstance(e, tuple)]


def test_ein_monitor_spur_mosaik(fenster):
    """Ein Monitor: Klick auf eine Spur zeigt sie (auch die Wiedergabespur), Tab = Mosaik;
    der zweite Player kommt nur beim Schnitte-Bearbeiten dazu (Aus | Ein)."""
    f = fenster
    f.springen(1200)                                   # Wiedergabe: Hand
    a, k = f.programm.ansichten[-1]
    assert a[:2] == (0, True) and k["titel"] == "Wiedergabe · Hand"
    f.quelle_setzen(True)                              # Mosaik, laufende Kamera umrahmt
    a, k = f.programm.ansichten[-1]
    assert a[1] is False and a[0] == 0
    f._spur_waehlen(2)                                 # Klick auf Stativ → zurück auf Spur
    a, k = f.programm.ansichten[-1]
    assert not f.mosaik and f.a_spur.isChecked() and k["titel"] == "Spur · 3  Stativ"
    f._spur_wechseln(1)                                # Umschalt+↓ nach der letzten: Wiedergabe
    assert f.zeitleiste.wiedergabe_gewaehlt and f.programm.ansichten[-1][1]["titel"] == "Wiedergabe · Hand"
    f._spur_wechseln(1)
    assert not f.zeitleiste.wiedergabe_gewaehlt and f.zeitleiste.gewaehlt == 0
    assert not f.quelle_an
    f.trimmen_setzen(True)
    assert not f.quelle_an                             # Aus | Ein erst, wenn ein Schnitt gewählt ist
    f.zeitleiste.schnittGewaehlt.emit(1)
    assert f.quelle_an and f.quelle.sichtbar
    f.trimmen_setzen(False)
    assert not f.quelle_an and not f.quelle.sichtbar


def test_video_vollbild(sichtbar):
    f = sichtbar
    f.video_vollbild()
    assert f._video_voll is not None and not f.unten.isVisible() and not f.menuBar().isVisible()
    f.esc()                                            # Esc zuerst: Vollbild verlassen
    assert f._video_voll is None and f.unten.isVisible() and f.menuBar().isVisible()
    f.dock.hide()
    f.video_vollbild()
    f.video_vollbild()                                 # Doppelklick schaltet zurück
    assert f._video_voll is None and not f.dock.isVisible()   # Seitenleiste bleibt, wie sie war
