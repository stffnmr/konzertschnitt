"""Import: Pultton in Teilen (Lücken messen, verschmelzen), Material nachträglich
hinzufügen, gesplittete Aufnahmen bündig setzen."""

import subprocess

import numpy as np
import pytest

from konzertschnitt import medien, sync
from konzertschnitt.projekt import Abschnitt, Projekt

RATE = 8000


def _schneiden(quelle, ziel, von, bis=None):
    befehl = ["ffmpeg", "-v", "error", "-y", "-i", str(quelle), "-af",
              f"atrim=start={von}" + (f":end={bis}" if bis else "") + ",asetpts=N/SR/TB", "-c:a", "flac", str(ziel)]
    subprocess.run(befehl, check=True)
    return ziel


@pytest.fixture
def pultteile(material, tmp_path):
    ordner, _ = material
    m = ordner / "Mischpult.wav"
    return {
        "a": _schneiden(m, tmp_path / "pult_1a.flac", 0, 60),
        "b": _schneiden(m, tmp_path / "pult_1b.flac", 60),            # lückenlos nach a
        "c": _schneiden(m, tmp_path / "pult_2.flac", 63.2),           # 3,2 s Lücke nach a
        "spaet": _schneiden(m, tmp_path / "pult_spaet.flac", 40),     # beginnt bei 40 s
    }


def _kameras(ordner):
    return {"Seite": [ordner / "Seite_H1.mp4"], "Stativ": [ordner / "Stativ.MTS"]}


def _neu(ordner, tmp_path, master):
    p = Projekt.neu(master, _kameras(ordner), basis=tmp_path, meldung=lambda *_: None)
    p.pfad = tmp_path / "projekt.json"
    return p


def _wahre_versaetze(wahrheit):
    return {name: teile[0]["versatz"] for name, teile in wahrheit["kameras"].items()}


def test_pultton_lueckenlos(material, tmp_path, pultteile):
    ordner, wahrheit = material
    p = _neu(ordner, tmp_path, [pultteile["b"], pultteile["a"]])        # Reihenfolge egal
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    a, b = sorted(p.master.teile, key=lambda t: t.versatz)
    assert a.versatz == pytest.approx(0.0, abs=1e-6)
    assert b.versatz == pytest.approx(60.0, abs=0.001)
    assert {a.messung["methode"], b.messung["methode"]} == {"bezug", "kamera"}
    (f, luecke, _), = p.master_uebergaenge()
    assert abs(luecke) < 0.001 and p.master_luecken() == []
    # Verschmolzener Ton = Original
    ganz = medien.ton_laden(ordner / "Mischpult.wav", RATE)
    neu = medien.ton_laden(p.datei(p.master.datei), RATE)
    assert abs(len(ganz) - len(neu)) < 10
    stelle = slice(59 * RATE, 61 * RATE)
    assert np.corrcoef(ganz[stelle], neu[stelle])[0, 1] > 0.99
    wahr = _wahre_versaetze(wahrheit)
    for k in p.kameras:
        assert k.teile[0].versatz == pytest.approx(wahr[k.name], abs=0.002), k.name


def test_pultton_mit_luecke(material, tmp_path, pultteile):
    ordner, wahrheit = material
    p = _neu(ordner, tmp_path, [pultteile["a"], pultteile["c"]])
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    a, c = sorted(p.master.teile, key=lambda t: t.versatz)
    assert c.versatz == pytest.approx(63.2, abs=0.001)
    (von, bis, methode), = p.master_luecken()
    assert (von, bis, methode) == (1500, 1580, "kamera")               # 3,2 s = 80 Bilder bei 25 fps
    wahr = _wahre_versaetze(wahrheit)
    assert p.kamera("Stativ").teile[0].versatz == pytest.approx(wahr["Stativ"], abs=0.002)


def test_pultton_vorne_nachtraeglich(material, tmp_path, pultteile):
    """Projekt mit Pultton ab 40 s; dann kommt der Anfang dazu → alles rückt 1000 Bilder nach hinten."""
    ordner, wahrheit = material
    p = _neu(ordner, tmp_path, [pultteile["spaet"]])
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    stativ_vorher = p.kamera("Stativ").teile[0].versatz
    p.schnitt = [Abschnitt(0, None), Abschnitt(500, "Stativ")]
    p.auslassen(700, 800)
    p.material_hinzufuegen([pultteile["a"]], meldung=lambda *_: None)
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    assert [(a.ab, a.kamera) for a in p.schnitt] == [(0, None), (1500, "Stativ")]
    assert (p.auslassungen[0].von, p.auslassungen[0].bis) == (1700, 1800)
    assert p.kamera("Stativ").teile[0].versatz == pytest.approx(stativ_vorher + 40.0, abs=1e-6)
    wahr = _wahre_versaetze(wahrheit)
    assert p.kamera("Stativ").teile[0].versatz == pytest.approx(wahr["Stativ"], abs=0.002)
    ueberlapp = [l for _, l, _ in p.master_uebergaenge()]
    assert ueberlapp[0] == pytest.approx(-20.0, abs=0.001)            # 1a geht bis 60 s, „spät“ ab 40 s


def test_kamera_nachtraeglich(material, tmp_path):
    ordner, wahrheit = material
    p = Projekt.neu(ordner / "Mischpult.wav", {"Seite": [ordner / "Seite_H1.mp4"]}, basis=tmp_path,
                    meldung=lambda *_: None)
    p.pfad = tmp_path / "projekt.json"
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    p.schneiden(300, "Seite")
    n = p.material_hinzufuegen(kameras={"Hand": [ordner / "Hand_H1.ts", ordner / "Hand_H2.ts"],
                                        "Seite": [ordner / "Seite_H1.mp4"]}, meldung=lambda *_: None)
    assert n == 2                                                      # Seite war schon da
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    assert [(a.ab, a.kamera) for a in p.schnitt] == [(0, None), (300, "Seite")]
    wahr = wahrheit["kameras"]["Hand"]
    for t, w in zip(p.kamera("Hand").teile, wahr):
        assert t.versatz == pytest.approx(w["versatz"], abs=0.002)
    assert p.kamera("Hand").teile[0].quelle.endswith("Hand_H1.ts")
    p.speichern()
    q = Projekt.laden(p.pfad)
    assert len(q.master.teile) == 1 and q.kamera("Hand").teile[1].quelle.endswith("Hand_H2.ts")


def test_folgedateien_buendig(material, tmp_path):
    """AVCHD-Folgedateien direkt als Teile: der zweite schließt bildgenau an."""
    ordner, _ = material
    p = Projekt.neu(ordner / "Mischpult.wav",
                    {"Stativ": [ordner / "Stativ_00001.MTS", ordner / "Stativ_00000.MTS"]},
                    basis=tmp_path, meldung=lambda *_: None)
    p.pfad = tmp_path / "projekt.json"
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    a, b = p.kamera("Stativ").teile
    assert a.datei.endswith("Stativ_00000.mkv")                          # nach Namen sortiert
    assert b.versatz_frames(p.fps) == a.versatz_frames(p.fps) + a.frames
    assert p.luecken() == []


def test_altes_projekt_laden(projekt):
    assert len(projekt.master.teile) == 1 and projekt.master.teile[0].versatz == 0.0
