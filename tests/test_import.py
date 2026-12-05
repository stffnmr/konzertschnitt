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
    """Projekt mit Pultton ab 60 s; dann kommt der Anfang dazu → alles rückt 1500 Bilder nach hinten."""
    ordner, wahrheit = material
    p = _neu(ordner, tmp_path, [pultteile["b"]])
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    stativ_vorher = p.kamera("Stativ").teile[0].versatz
    p.schnitt = [Abschnitt(0, None), Abschnitt(500, "Stativ")]
    p.auslassen(700, 800)
    p.material_hinzufuegen([pultteile["a"]], meldung=lambda *_: None)
    assert [t for _, t in p.im_korb()] == [p.master.teile[1]]          # neuer Pultton liegt im Korb
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    assert [(a.ab, a.kamera) for a in p.schnitt] == [(0, None), (2000, "Stativ")]
    assert (p.auslassungen[0].von, p.auslassungen[0].bis) == (2200, 2300)
    assert p.kamera("Stativ").teile[0].versatz == pytest.approx(stativ_vorher + 60.0, abs=1e-6)
    wahr = _wahre_versaetze(wahrheit)
    assert p.kamera("Stativ").teile[0].versatz == pytest.approx(wahr["Stativ"], abs=0.002)
    (_, luecke, _), = p.master_uebergaenge()
    assert abs(luecke) < 0.002 and not p.master_veraltet


def test_platzieren_ohne_ueberlappung(material, tmp_path):
    ordner, _ = material
    p = Projekt.neu(ordner / "Mischpult.wav", {"Hand": [ordner / "Hand_H1.ts", ordner / "Hand_H2.ts"]},
                    basis=tmp_path, meldung=lambda *_: None)
    p.pfad = tmp_path / "projekt.json"
    h1, h2 = p.kamera("Hand").teile
    assert len(p.im_korb()) == 2
    assert p.platzieren(h1, 10.0) == 0
    with pytest.raises(ValueError):
        p.platzieren(h2, 10.0 + h1.frames / 25 - 0.04)                 # ein Bild Überlappung
    assert h2.versatz is None
    p.platzieren(h2, 10.0 + h1.frames / 25)                            # bündig geht
    assert p.spielraum(h1) == (None, 250)                              # vorn frei, hinten H2
    p.schneiden(400, "Hand")
    assert p.platzieren(h1, -1.0) == 0 and h1.versatz == -1.0          # automatisch: darf vorn überstehen
    assert p.platzieren(h1, -2.0, vorziehen=True) == 50 and h1.versatz == 0.0   # von Hand → alles rückt
    assert p.schnitt[1].ab == 450 and p.master.teile[0].versatz == pytest.approx(2.0)
    assert p.master_veraltet                                           # Pultton braucht jetzt Stille vorn
    sync.master_schreiben(p, meldung=lambda *_: None)
    assert not p.master_veraltet and p.master.dauer == pytest.approx(2.0 + 150.0, abs=0.01)
    p.platzieren(h2, None)                                             # zurück in den Korb
    assert h2 in [t for _, t in p.im_korb()]
    assert p.master_frames >= (2.0 + 150.0) * 25 - 1


def test_kamera_nachtraeglich(material, tmp_path):
    ordner, wahrheit = material
    p = Projekt.neu(ordner / "Mischpult.wav", {"Seite": [ordner / "Seite_H1.mp4"]}, basis=tmp_path,
                    meldung=lambda *_: None)
    p.pfad = tmp_path / "projekt.json"
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    p.schneiden(300, "Seite")
    n = p.material_hinzufuegen(kameras={"Hand": [ordner / "Hand_H1.ts", ordner / "Hand_H2.ts"],
                                        "Seite": [ordner / "Seite_H1.mp4"]}, meldung=lambda *_: None)
    assert len(n) == 2                                                 # Seite war schon da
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


def test_pultton_drift_messen_und_angleichen(material, tmp_path):
    """Pultrekorder-Uhr läuft 1000 ppm schneller: Kameras zeigen das gemeinsam,
    nach dem Angleich liegen alle Clips wieder richtig und driften nicht mehr."""
    ordner, wahrheit = material
    pult = tmp_path / "pult_drift.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(ordner / "Mischpult.wav"), "-af",
                    f"asetrate={48000 / 1.001:.6f},aresample=48000", str(pult)], check=True)
    p = Projekt.neu(pult, _kameras(ordner), basis=tmp_path, meldung=lambda *_: None)
    p.pfad = tmp_path / "projekt.json"
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    p.schneiden(2500, "Stativ")
    p.kamera("Seite").teile[0].sync["vorlaeufig"] = True         # noch nicht bestätigter Vorschlag
    zeilen, gemeinsam, spanne = sync.drift_messen(p, meldung=lambda *_: None)
    assert gemeinsam == pytest.approx(1000, abs=150) and spanne < 200, zeilen
    sync.tempo_angleichen(p, gemeinsam * 1e-6, meldung=lambda *_: None)
    assert p.schnitt[1].ab == pytest.approx(2500 / (1 + gemeinsam * 1e-6), abs=1)
    wahr = _wahre_versaetze(wahrheit)
    for k in p.kameras:
        assert k.teile[0].versatz == pytest.approx(wahr[k.name], abs=0.01), k.name
    assert p.kamera("Seite").teile[0].sync.get("vorlaeufig")      # bleibt Vorschlag, nur neu eingemessen
    _, rest, _ = sync.drift_messen(p, meldung=lambda *_: None)
    assert abs(rest) < 150


def test_ausgabeformat_groesste_kamera(material, tmp_path):
    ordner, _ = material
    klein = tmp_path / "klein.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(ordner / "Seite_H1.mp4"), "-t", "20", "-vf",
                    "scale=160:90", "-c:a", "copy", str(klein)], check=True)
    p = Projekt.neu(ordner / "Mischpult.wav", {"Klein": [klein], "Stativ": [ordner / "Stativ.MTS"]},
                    basis=tmp_path, meldung=lambda *_: None)
    assert (p.breite, p.hoehe) == (320, 180)               # nicht die zuerst genannte kleine Kamera
    assert p.aufloesungen() == [(320, 180), (160, 90)]
