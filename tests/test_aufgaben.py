"""Hintergrundaufgaben: parallel, sofern sie sich nicht bedingen."""

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


def _warten(v, bedingung, s=10):
    app = QtWidgets.QApplication.instance()
    ende = time.time() + s
    while not bedingung() and time.time() < ende:
        app.processEvents()
        time.sleep(0.01)
    assert bedingung()


@pytest.fixture
def v():
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from konzertschnitt.gui.aufgaben import Aufgabenverwaltung
    return Aufgabenverwaltung()


def test_parallel_und_wartend(v):
    tor = threading.Event()
    log = []
    v.starten("Proxies", "proxy", lambda arb: tor.wait(5), lambda _: log.append("proxy"))
    v.starten("Analyse", "lesen", lambda arb: tor.wait(5), lambda _: log.append("lesen"))
    stand = {}
    v.starten("Angleichen", "aendern", lambda arb: arb.daten, lambda d: log.append(("aendern", d)),
              vorbereiten=lambda: stand.get("x"))
    v.starten("Export", "export", lambda arb: "e", lambda _: log.append("export"))
    assert [a.titel for a in v.laufend] == ["Proxies", "Analyse", "Export"]        # alle drei zugleich
    assert [a.titel for a in v.wartend] == ["Angleichen"]
    assert "Analyse" in v.wartend[0].text
    _warten(v, lambda: "export" in log)
    stand["x"] = 42                                    # Vorbereitung erst beim Start
    tor.set()
    _warten(v, lambda: not v.aktiv)
    assert ("aendern", 42) in log and log.index(("aendern", 42)) > log.index("lesen")


def test_lesen_wartet_auf_pultton_und_ueberholt_nicht(v):
    tor = threading.Event()
    log = []
    v.starten("Pultton", "pultton", lambda arb: tor.wait(5), lambda _: log.append("pultton"))
    v.starten("Passend", "lesen", lambda arb: None, lambda _: log.append("lesen"))
    v.starten("Proxy", "proxy", lambda arb: None, lambda _: log.append("proxy"))
    _warten(v, lambda: "proxy" in log)                 # Proxy läuft trotzdem
    assert "lesen" not in log
    tor.set()
    _warten(v, lambda: not v.aktiv)
    assert log.index("lesen") > log.index("pultton")


def test_fehler_und_zwischen(v):
    zwischen, fehler = [], []

    def aufgabe(arb):
        arb.zwischen.emit(1)
        arb.zwischen.emit(2)
        raise RuntimeError("kaputt")
    v.starten("X", "proxy", aufgabe, zwischen=zwischen.append, fehler=lambda t, x: fehler.append((t, x)))
    _warten(v, lambda: not v.aktiv)
    assert zwischen == [1, 2] and fehler == [("X", "kaputt")]
