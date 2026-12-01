"""Hauptfenster-Logik ohne Bildschirm und ohne mpv (Player wird ersetzt)."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


class FakePlayer:
    def __init__(self):
        self.pos, self.bereiche, self.spielt, self.ansichten = 0, None, False, []
        self._letzte = None

    def laden(self, pfad, fps, namen, bereiche=None, start=0):
        self.bereiche, self.pos = bereiche, start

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

    def schliessen(self):
        pass


@pytest.fixture
def fenster(synchron, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from konzertschnitt import proxy
    from konzertschnitt.gui import hauptfenster
    monkeypatch.setattr(proxy, "aktuell", lambda p: True)
    f = hauptfenster.Hauptfenster()
    f.player.deleteLater()
    f.player = FakePlayer()
    f.oeffnen(synchron)
    from konzertschnitt.projekt import Abschnitt
    f.p.schnitt = [Abschnitt(0, "Seite"), Abschnitt(1000, "Hand")]
    f.p.auslassungen = []
    f.p.auslassen(1500, 1800)
    f.p.auslassen(2500, 2600, schwarz=True)
    f._speichern_timer.stop()
    yield f
    f._speichern_timer.stop()
    app.processEvents()


def test_vorschau_zeitbasis(fenster):
    f = fenster
    f.springen(2000)
    f.modus_setzen("vorschau")
    assert f.player.bereiche == f.p.behaltene_bereiche()
    assert f.player.pos == 1700                       # 2000 − 300 ausgelassen
    f.springen(1600)                                  # ausgelassen → an die Fuge
    assert f.zeitleiste.position == 1800 and f.player.pos == 1500
    f._schritt(-1)                                    # über die Fuge zurück
    assert f.zeitleiste.position == 1499


def test_vorschau_live_umschnitt(fenster):
    f = fenster
    f.modus_setzen("vorschau")
    f.player.spielt = True
    f.player.pos = 1700                               # Ausgabe 1700 = Master 2000
    f.kamera_ab_hier("Stativ")
    assert f.p.kamera_bei(2000) == "Stativ" and f.p.kamera_bei(1999) == "Hand"


def test_vorschau_neue_auslassung_laedt_neu(fenster):
    f = fenster
    f.modus_setzen("vorschau")
    f.zeitleiste.auswahl = (100, 200)
    f.auslassen(False)
    assert f.player.bereiche == f.p.behaltene_bereiche() and f.player.bereiche[0] == (0, 100)


def test_vorschau_schwarzblende(fenster):
    f = fenster
    f.modus_setzen("vorschau")
    f.springen(2490)                                  # 10 Bilder vor der Halbzeit-Fuge
    _, k = f.player.ansichten[-1]
    assert k["sauber"] and k["dunkel"] == pytest.approx(1 - 10 / 25)


def test_zurueck_zum_mosaik(fenster):
    f = fenster
    f.modus_setzen("vorschau")
    f.springen(2000)
    f.modus_setzen("mosaik")
    assert f.player.bereiche is None and f.player.pos == 2000
    assert not f.zeitleiste.achse.vorschau
