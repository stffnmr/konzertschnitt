"""Material analysieren: Takes in einer Datei, zusammengehörende Dateien."""

import subprocess

import pytest

from konzertschnitt import analyse, sync
from konzertschnitt.projekt import Projekt


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


@pytest.fixture(scope="module")
def dateien(material, tmp_path_factory):
    ordner, _ = material
    ziel = tmp_path_factory.mktemp("analyse")
    # Zwei Takes in einer Datei: Hand Bild 0–1599, dann Stativ Bild 1000–2599 (andere Stelle im Konzert)
    takes = ziel / "Takes.mp4"
    # Zwei Takes in einer Datei: Seite Bild 0–2499, dann Stativ Bild 1000–3249 (andere Stelle im Konzert)
    _ffmpeg("-i", ordner / "Seite_H1.mp4", "-i", ordner / "Stativ.MTS", "-filter_complex",
            "[0:v]trim=start_frame=0:end_frame=2500,setpts=PTS-STARTPTS[v0];"
            "[0:a]aresample=async=1:first_pts=0,atrim=end=100,asetpts=PTS-STARTPTS[a0];"
            "[1:v]trim=start_frame=1000:end_frame=3250,setpts=PTS-STARTPTS,negate[v1];"
            "[1:a]atrim=start=40.005:end=130.005,asetpts=PTS-STARTPTS[a1];"   # Bild beginnt 5 ms nach dem Ton
            "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]",
            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", takes)
    # Eine Aufnahme in zwei Dateien zerlegt (Zeitstempel beginnen jeweils neu)
    a, b = ziel / "Seite_A.mp4", ziel / "Seite_B.mp4"
    _ffmpeg("-i", ordner / "Seite_H1.mp4", "-t", "70", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", a)
    _ffmpeg("-ss", "70", "-i", ordner / "Seite_H1.mp4", "-c:v", "libx264", "-preset", "veryfast",
            "-c:a", "aac", b)
    return ordner, takes, a, b


def test_tonverlauf_ausreisser_und_drift():
    """Wie bei der Volkstheater-Kamera rechts: Drift und einzelne Fehltreffer → kein Take."""
    verlauf = [(t, -2.44 + 230e-6 * t) for t in range(0, 3000, 15)]
    verlauf[20] = (verlauf[20][0], 2638.07)                  # einzelner Fehltreffer
    verlauf[40] = (verlauf[40][0], None)
    verlauf[90] = (verlauf[90][0], 1558.45)
    verlauf[150] = (verlauf[150][0], 873.0)                  # Fehltreffer, im überlappenden
    verlauf[151] = (verlauf[151][0], 873.01)                 # Nachbarfenster wiederholt
    assert analyse.tonspruenge(verlauf) == []
    # echter Take: neue Lage über mehrere Fenster
    verlauf += [(t, 15.7) for t in range(3000, 3200, 15)]
    (von, bis, sprung), = analyse.tonspruenge(verlauf)
    assert sprung == pytest.approx(15.7 + 2.44 - 230e-6 * 2985, abs=0.01)


def test_spruenge_finden():
    zeiten = [i / 25 for i in range(100)] + [100 / 25 + 7.0 + i / 25 for i in range(50)]
    (f, s), = analyse.spruenge_finden(zeiten, 25)
    assert f == 100 and s == pytest.approx(7.0, abs=0.01)


def test_takes_in_einer_datei(dateien, tmp_path):
    ordner, takes, _, _ = dateien
    p = Projekt.neu(ordner / "Mischpult.wav", {"Seite": [takes]}, basis=tmp_path, meldung=lambda *_: None)
    p.pfad = tmp_path / "p.json"
    (b,) = analyse.analysieren(p, [(p.kameras[0], p.kameras[0].teile[0])], meldung=lambda *_: None)
    sicher = [x for x in b.funde if x.sicher]
    assert len(sicher) == 1 and abs(sicher[0].frame - 2500) <= 1, b.funde
    assert "Ton springt" in sicher[0].grund and "Bildwechsel" in sicher[0].grund
    assert b.zusammenfassung == "enthält vermutlich 2 Takes"
    # Anwenden: zwei Teil-Clips im Korb, jeder passt an seine Stelle
    k = p.kameras[0]
    erster, zweiter = analyse.teilen(p, k, k.teile[0], [sicher[0].frame])
    assert (erster.beginn, erster.frames, zweiter.beginn) == (0, sicher[0].frame, sicher[0].frame)
    vs = sync.vorschlaege(p, [erster, zweiter], meldung=lambda *_: None)
    assert vs[id(erster)][0].lage(p) == pytest.approx(-2.5, abs=0.02)            # Seite beginnt bei −2,5 s
    assert vs[id(zweiter)][0].lage(p) == pytest.approx(10.0 + 40.0, abs=0.04)     # Stativ Bild 1000 = 50 s
    assert "[1/2]" in erster.name


def test_zusammengehoerende_dateien(dateien, tmp_path):
    ordner, _, a, b = dateien
    p = Projekt.neu(ordner / "Mischpult.wav", {"Seite": [b, a]}, basis=tmp_path, meldung=lambda *_: None)
    p.pfad = tmp_path / "p.json"
    k = p.kameras[0]
    berichte = analyse.analysieren(p, [(k, t) for t in k.teile], meldung=lambda *_: None)
    assert [x.zusammenfassung for x in berichte] == ["durchgehende Aufnahme"] * 2
    assert berichte[1].zusammen and "lückenlos" in berichte[1].anschluss, berichte[1].anschluss
    neu = analyse.zusammenfuegen(p, k, list(k.teile), meldung=lambda *_: None)
    assert k.teile == [neu] and abs(neu.frames - 3775) <= 2
