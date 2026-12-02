from fractions import Fraction

import pytest

from konzertschnitt.projekt import Abschnitt, Kamera, Master, Projekt, Teil


@pytest.fixture
def p():
    p = Projekt(fps=Fraction(25), breite=320, hoehe=180,
                master=Master(datei="m.wav", dauer=100.0),
                kameras=[Kamera("A", [Teil("a1", frames=1000, dauer=40, versatz=0.0),
                                      Teil("a2", frames=1000, dauer=40, versatz=60.0)]),
                         Kamera("B", [Teil("b", frames=2500, dauer=100, versatz=0.0)])])
    p.schnitt = [Abschnitt(0, "A")]
    return p


def test_schneiden_und_kamera(p):
    p.schneiden(100, "B")
    p.schneiden(200, "A")
    assert [(a.ab, a.kamera) for a in p.schnitt] == [(0, "A"), (100, "B"), (200, "A")]
    assert p.kamera_bei(150) == "B"
    p.kamera_setzen(150, "A")          # Schnitte bleiben stehen, auch ohne Kamerawechsel
    assert [(a.ab, a.kamera) for a in p.schnitt] == [(0, "A"), (100, "A"), (200, "A")]
    p.schneiden(300)                   # Schnitt ohne Kamera: beide Hälften behalten A
    assert [(a.ab, a.kamera) for a in p.schnitt][-1] == (300, "A")
    assert p.schnitt_bei(300) == 3 and p.schnitt_bei(301) is None and p.schnitt_bei(0) is None


def test_wiedergabespur_leer_und_nach_hause(p):
    p.schnitt[0].kamera = None
    assert p.kamera_bei(50) is None and p.teil_bei(None, 50) is None
    p.schneiden(100)
    p.schneiden(200)
    p.kamera_setzen(150, "B")          # Clip in die Wiedergabespur
    assert [a.kamera for a in p.schnitt] == [None, "B", None]
    p.kamera_setzen(150, "A")          # B geht nach Hause, A kommt hoch
    assert [a.kamera for a in p.schnitt] == [None, "A", None]
    p.kamera_setzen(150, None)         # A nach Hause → schwarz
    assert [a.kamera for a in p.schnitt] == [None, None, None]
    assert p.luecken() == []           # Leere Wiedergabe ist keine Lücke, sondern gewollt schwarz


def test_multicam_umschalten(p):
    p.schnitt[0].kamera = None
    assert p.umschalten(100, "A")
    assert not p.umschalten(150, "A")  # gleiche Kamera nochmal → kein Schnitt
    assert p.umschalten(200, "B")
    assert p.umschalten(200, "A")      # genau am Schnitt: nur die Kamera tauschen
    assert [(a.ab, a.kamera) for a in p.schnitt] == [(0, None), (100, "A"), (200, "A")]


def test_schnitt_loeschen_links_reicht_weiter(p):
    p.schneiden(100, "B")
    p.schneiden(200, None)
    p.schnitt_loeschen(2)
    assert [(a.ab, a.kamera) for a in p.schnitt] == [(0, "A"), (100, "B")]


def test_schnitt_verschieben_begrenzt(p):
    p.schneiden(100, "B")
    p.schneiden(200, "A")
    p.schnitt_verschieben(1, 150)
    assert p.schnitt[1].ab == 150
    p.schnitt_verschieben(1, 500)      # nicht über den nächsten Schnitt hinaus
    assert p.schnitt[1].ab == 199
    p.schnitt_verschieben(1, -5)
    assert p.schnitt[1].ab == 1


def test_auslassungen(p):
    p.auslassen(100, 200)
    p.auslassen(150, 300)              # überlappend → zusammengefasst
    p.auslassen(1000, 1100, schwarz=True)
    assert [(a.von, a.bis, a.schwarz) for a in p.auslassungen] == [(100, 300, False), (1000, 1100, True)]
    assert p.behaltene_bereiche() == [(0, 100), (300, 1000), (1100, 2500)]
    assert p.master_zu_ausgabe(99) == 99
    assert p.master_zu_ausgabe(150) is None
    assert p.master_zu_ausgabe(300) == 100
    assert p.ausgabe_frames() == 2500 - 300
    p.wiederherstellen(1050)
    assert len(p.auslassungen) == 1


def test_anfang_ende(p):
    p.anfang, p.ende = 50, 2000
    p.auslassen(0, 100)
    assert p.behaltene_bereiche() == [(100, 2000)]


def test_luecken(p):
    # A hat zwischen 40 s und 60 s (Frame 1000–1500) kein Material
    assert p.luecken() == [(1000, 1500, "A")]
    p.schneiden(1000, "B")
    p.schneiden(1500, "A")
    assert p.luecken() == []


def test_speichern_laden(p, tmp_path):
    p.schneiden(100, "B")
    p.auslassen(10, 20, schwarz=True)
    p.speichern(tmp_path / "x.json")
    q = Projekt.laden(tmp_path / "x.json")
    assert q.schnitt == p.schnitt and q.auslassungen == p.auslassungen
    assert q.fps == Fraction(25) and q.kameras[0].teile[1].versatz == 60.0


def test_ausgabe_zu_master(p):
    p.auslassen(100, 300)
    p.auslassen(1000, 1100)
    for m in (0, 99, 300, 999, 1100, 2499):
        assert p.ausgabe_zu_master(p.master_zu_ausgabe(m)) == m
    assert p.ausgabe_zu_master(10 ** 6) == 2499


def test_helligkeit(p):
    p.schwarz_blende = 1.0                      # 25 Bilder
    p.auslassen(1000, 1100, schwarz=True)
    assert p.helligkeit_bei(0) == 0
    assert p.helligkeit_bei(25) == 1
    assert p.helligkeit_bei(999) == pytest.approx(1 / 25)
    assert p.helligkeit_bei(1100) == 0
    assert p.helligkeit_bei(1112) == pytest.approx(12 / 25)
    assert p.helligkeit_bei(1050) == 0           # ausgelassen
    assert p.helligkeit_bei(2499) == pytest.approx(1 / 25)


def test_achse_vorschau(p):
    from konzertschnitt.gui.zeitleiste import Achse
    p.auslassen(100, 300)
    a = Achse(p, vorschau=True)
    assert a.laenge == 2300
    assert a.zu_achse(50) == 50 and a.zu_achse(300) == 100 and a.zu_achse(200) == 100
    assert a.zu_master(100) == 300
    assert a.stuecke(50, 400) == [(50, 100), (100, 200)]
    assert a.fugen() == [(100, 300)]
    assert Achse(p, vorschau=False).zu_achse(200) == 200


def test_sicherungen(p, tmp_path):
    p.pfad = tmp_path / "konzert.json"
    p.speichern()                                     # erste Speicherung: noch nichts zu sichern
    p.schneiden(100, "B")
    p.speichern()
    ordner = tmp_path / "konzert.cache" / "sicherungen"
    assert len(list(ordner.glob("konzert_*.json"))) == 1
    p.speichern()                                     # innerhalb von 10 min keine weitere
    assert len(list(ordner.glob("konzert_*.json"))) == 1
