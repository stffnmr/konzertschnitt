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


# ---------- Clips bearbeiten (Material ausrichten) ----------

def _kamera_teil(p, name="A", i=0):
    t = p.kamera(name).teile[i]
    t.gesamt = 1000
    return t


def test_trimmen_kamera_bleibt_synchron(p):
    t = _kamera_teil(p)                       # Datei-Bild f liegt bei Master-Frame f
    assert p.trimmen(t, "anfang", 100) == 100
    assert (t.beginn, t.frames, t.versatz_frames(p.fps)) == (100, 900, 100)
    assert p.trimmen(t, "ende", 500) == -500 and t.frames == 400
    # Master-Frame m zeigt weiterhin Datei-Bild m
    assert t.versatz_frames(p.fps) - t.beginn == 0
    p.trimmen(t, "anfang", -50)               # nicht vor den Dateianfang
    assert t.beginn == 0 and t.versatz_frames(p.fps) == 0
    p.trimmen(t, "ende", 5000)                # nicht über das Dateiende
    assert t.frames == 1000


def test_trimmen_nicht_ueber_nachbarn(p):
    a = _kamera_teil(p, "A", 0)               # 0–1000
    b = _kamera_teil(p, "A", 1)               # 1500–2500
    p.trimmen(b, "anfang", 1600)
    p.trimmen(b, "anfang", 800)               # Nachbar a endet bei 1000, Datei ab 1500
    assert b.versatz_frames(p.fps) == 1500
    p.trimmen(a, "ende", 900)
    b.beginn, b.frames, b.versatz = 600, 400, 2100 / 25   # b könnte nach vorn bis 1500
    p.trimmen(b, "anfang", 1000)
    assert b.versatz_frames(p.fps) == 1500 and b.beginn == 0


def test_teilen_und_entfernen(p):
    a = _kamera_teil(p)
    rechts = p.teilen(a, 300)
    assert (a.frames, rechts.beginn, rechts.frames, rechts.versatz_frames(p.fps)) == (300, 300, 700, 300)
    assert p.kamera("A").teile[1] is rechts and a.sync["abschnitt"] == "a"
    with pytest.raises(ValueError):
        p.teilen(a, 300)                      # Schnitt am Rand → kein Clip
    p.entfernen(rechts)
    assert rechts not in p.kamera("A").teile and p.teil_bei("A", 400) is None


def test_pultton_trimmen_teilen_ersetzen(p):
    from konzertschnitt.projekt import MasterTeil
    m = MasterTeil("m.wav", dauer=100.0, datei_dauer=100.0, versatz=0.0, messung={"methode": "bezug"})
    p.master.teile = [m]
    p.trimmen(m, "ende", 2000)                # 80 s
    assert m.dauer == pytest.approx(80.0) and m.getrimmt
    assert "[0.000000+80.000000]" in p.master_stand() and not p.master_einfach()
    b = p.teilen(m, 1000)
    assert (m.dauer, b.beginn, b.dauer, b.versatz) == pytest.approx((40.0, 40.0, 40.0, 40.0))
    p.trimmen(b, "anfang", 500)               # nicht über den Nachbarn m (endet bei 1000)
    assert b.versatz == pytest.approx(40.0)
    neu = MasterTeil("neu.wav", dauer=90.0, datei_dauer=90.0)
    p.master.teile.append(neu)
    with pytest.raises(ValueError):
        p.ersetzen(m, neu)                    # 90 s würde b überlappen
    assert m.versatz == 0.0 and neu.versatz is None
    p.entfernen(b)
    p.ersetzen(m, neu)
    assert p.master.teile == [neu] and neu.versatz == 0.0 and neu.messung["methode"] == "bezug"
    assert p.master_einfach()


def test_gruppe_verschieben(p):
    a1, a2 = p.kamera("A").teile                      # 0–1000, 1500–2500
    b = p.kamera("B").teile[0]                        # 0–2500
    b.versatz = 3000 / 25                             # B weit hinten: 3000–5500
    assert p.gruppen_spielraum([a2, b]) == (-500, None)   # a2 stößt an a1
    assert p.gruppe_verschieben([a2, b], -800) == -500
    assert (a2.versatz_frames(p.fps), b.versatz_frames(p.fps)) == (1000, 2500)
    assert p.gruppe_verschieben([a1, a2], -10) == -10  # Kameraclips dürfen vorn überstehen
    assert (a1.versatz_frames(p.fps), a2.versatz_frames(p.fps)) == (-10, 990)
    from konzertschnitt.projekt import MasterTeil
    m = MasterTeil("m.wav", dauer=10.0, versatz=0.0)
    p.master.teile = [m]
    assert p.gruppe_verschieben([b, m], -10) == 0      # Pultton bleibt ab 0, auch in der Gruppe


def test_platz_schaffen_pause_verlaengern(p):
    """Zweiter Teil derselben Kamera überlappt den ersten → Pultton-Teil 2 samt
    Anhang so weit nach hinten, dass er direkt hinter der ersten Aufnahme liegt."""
    from konzertschnitt.projekt import MasterTeil
    m1 = MasterTeil("p1.wav", dauer=40.0, versatz=0.0)          # 0–1000
    m2 = MasterTeil("p2.wav", dauer=40.0, versatz=48.0)         # 1200–2200, Pause zu kurz angesetzt
    p.master.teile = [m1, m2]
    a1, a2 = p.kamera("A").teile
    a1.versatz, a1.frames, a1.gesamt = 0.0, 900, 1100          # Datei lief bis 1100, Clip gekürzt auf 900
    a2.versatz = None                                          # zweiter Teil im Korb
    b = p.kamera("B").teile[0]
    b.versatz, b.frames = 1190 / 25, 1000                      # hängt an p2 (ragt 10 Bilder vor)
    p.schnitt = [Abschnitt(0, "A"), Abschnitt(1500, "B")]
    v = 800                                                     # Vorschlag für a2 (am Ton von p2 gemessen)
    assert not p.platz_frei(a2, v)
    traeger, x = p.platz_fuer(a2, v)
    assert traeger is m2 and x == 300                           # a1 lief (ungekürzt) bis 1100
    hinten, kams = p.pultton_nach_hinten(m2, x)
    assert hinten == [m2] and kams == [b]
    assert (m2.versatz, round(b.versatz * 25), p.schnitt[1].ab) == (60.0, 1490, 1800)
    assert a1.versatz == 0.0 and p.platz_frei(a2, v + x)


def test_suchfenster_stuecke_derselben_datei(p):
    """Stücke einer Datei liegen der Reihe nach: Fenster zwischen Vorgänger und Nachfolger."""
    k = p.kamera("A")
    vor = Teil("hand", frames=500, dauer=20, versatz=100 / 25, beginn=0, gesamt=3000)
    mitte = Teil("hand", frames=700, dauer=28, versatz=None, beginn=500, gesamt=3000)
    nach = Teil("hand", frames=800, dauer=32, versatz=2000 / 25, beginn=1200, gesamt=3000)
    k.teile = [vor, mitte, nach]
    lo, hi, anschluss = p.suchfenster(mitte)
    assert (lo, hi) == (600, 1300) and anschluss == [600, 1300]     # beide Nachbarn schließen nahtlos an
    nach.versatz = None
    assert p.suchfenster(mitte) == (600, None, [600])
    vor.versatz = None
    assert p.suchfenster(mitte) is None                             # nichts platziert → keine Einschränkung


def test_suchfenster_andere_dateien(p):
    """Spätere Datei derselben Kamera: erst nach dem Dateiende der früheren."""
    a1, a2 = p.kamera("A").teile                    # „a1“ 0–1000, Datei 1200 Bilder lang
    a1.gesamt = 1200
    a2.versatz, a2.gesamt = None, 1000
    lo, hi, _ = p.suchfenster(a2)
    assert lo == 1200 and hi is None


def test_suchfenster_ignoriert_vorlaeufige_und_meldet_widersprueche(p):
    k = p.kamera("A")
    erstes = Teil("hand", frames=500, dauer=20, versatz=9000 / 25, beginn=0, gesamt=3000,
                  sync={"vorlaeufig": True})               # unbestätigter, falscher Vorschlag weit hinten
    mitte = Teil("hand", frames=700, dauer=28, versatz=None, beginn=500, gesamt=3000)
    nach = Teil("hand", frames=800, dauer=32, versatz=2000 / 25, beginn=1200, gesamt=3000)
    k.teile = [erstes, mitte, nach]
    assert p.suchfenster(mitte) == (None, 1300, [1300])    # der vorläufige zählt nicht
    erstes.sync = {}                                       # bestätigt → widerspricht der Reihenfolge
    assert p.reihenfolge_fehler(k) == [(erstes, nach)]
    assert p.suchfenster(mitte) is None                    # Widerspruch → ohne Fenster suchen
