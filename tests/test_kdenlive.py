"""Export prüfen: .kdenlive mit melt rendern und Bild für Bild vergleichen.

Braucht das Kdenlive-Flatpak (oder melt) – markiert als ``langsam``.
"""

import shutil
import subprocess
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from konzertschnitt import kdenlive, medien

from . import pruefen_render as pr


def _schnitt(p):
    p.kamera_setzen(0, "Seite")
    p.schneiden(250, "Stativ")
    p.schneiden(500, "Hand")          # Hand H1 mitten in einer GOP
    p.schneiden(700)                  # Schnitt ohne Kamerawechsel
    p.schneiden(1000, "Seite")
    p.schneiden(2000, "Hand")         # Hand H2
    p.schneiden(2200, None)           # leere Wiedergabespur → schwarz
    p.schneiden(2300, "Hand")
    p.schneiden(3000, "Stativ")       # Stativ endet bei 3500 → Lücke
    p.auslassen(1500, 1800)           # Lied raus, Ton-Überblendung
    p.auslassen(2500, 2600, schwarz=True)   # „Halbzeit“
    return p


def _blendfenster(p):
    """Ausgabe-Frames, in denen Schwarzblenden laufen (nicht vergleichbar)."""
    s = int(p.schwarz_blende * p.fps)
    fenster = set(range(0, s)) | set(range(p.ausgabe_frames() - s, p.ausgabe_frames()))
    for a in p.auslassungen:
        if a.schwarz:
            g = p.master_zu_ausgabe(a.bis)
            fenster |= set(range(g - s, g + s))
    return fenster


def test_struktur(projekt):
    _schnitt(projekt)
    baum = kdenlive.dokument(projekt)
    root = baum.getroot()
    namen = [e.text for e in root.iter("property") if e.get("name") == "kdenlive:track_name"]
    assert namen == ["Master A", "Master B", "Ton Hand", "Ton Seite", "Ton Stativ", "Hand", "Seite", "Stativ"]
    haupt = root.findall("tractor")[-1]
    hide = [t.get("hide") for t in haupt.findall("track")]
    assert hide[3:6] == ["both"] * 3       # Kameraton stumm
    ids = [e.text for e in root.iter("property") if e.get("name") == "kdenlive_id"]
    assert ids.count("fadein") >= 2 and ids.count("fade_to_black") >= 1


@pytest.mark.langsam
def test_melt_bildgenau(projekt, tmp_path):
    _schnitt(projekt)
    ziel = projekt.basis / "melt_test.mp4"
    kdenlive.rendern(projekt, ziel, meldung=lambda *_: None)
    ist = pr.bilder_lesen(ziel)
    soll = pr.erwartung(projekt)
    assert len(ist) == len(soll) == projekt.ausgabe_frames()
    blenden = _blendfenster(projekt)
    fehler = [(i, a, b) for i, (a, b) in enumerate(zip(ist, soll))
              if i not in blenden and (a != b if b[0] != "schwarz" else a[0] != "schwarz")]
    assert fehler == []


@pytest.mark.langsam
def test_melt_ton_synchron(projekt):
    """Master-Ton liegt nach Auslassungen an der richtigen Stelle."""
    _schnitt(projekt)
    ziel = projekt.basis / "melt_test.mp4"
    if not ziel.exists():
        kdenlive.rendern(projekt, ziel, meldung=lambda *_: None)
    rate = 8000
    ist = medien.ton_laden(ziel, rate)
    master = medien.ton_laden(projekt.datei(projekt.master.datei), rate)
    for m in (1200, 2100, 3200):                      # Master-Frames mitten in Bereichen
        a = projekt.master_zu_ausgabe(m)
        t_aus, t_mas = int(a / projekt.fps * rate), int(m / projekt.fps * rate)
        x = ist[t_aus: t_aus + 2 * rate]
        y = master[t_mas - 400: t_mas + 2 * rate + 400]
        c = np.correlate(y, x, "valid")
        assert abs(int(np.argmax(c)) - 400) <= 8, m       # ≤ 1 ms


@pytest.mark.langsam
@pytest.mark.skipif(not shutil.which("flatpak"), reason="Kdenlive-Flatpak fehlt")
def test_kdenlive_laedt(projekt):
    """Kdenlive selbst öffnet und rendert die Datei (Länge stimmt)."""
    _schnitt(projekt)
    datei = projekt.basis / "kdenlive_test.kdenlive"
    kdenlive.exportieren(projekt, datei)
    ziel = projekt.basis / "kdenlive_test.mp4"
    ziel.unlink(missing_ok=True)
    subprocess.run(["flatpak", "run", "--env=QT_QPA_PLATFORM=offscreen", kdenlive.KDENLIVE_FLATPAK,
                    "--render", str(datei), str(ziel)], capture_output=True, timeout=300)
    assert medien.untersuchen(ziel, genau=True).frames == projekt.ausgabe_frames()


@pytest.mark.langsam
def test_lieder_einzeln(projekt, tmp_path):
    from konzertschnitt.projekt import Marker
    _schnitt(projekt)
    projekt.marker = [Marker(400, "01 Erstes"), Marker(1200, "Zweites / mit Schrägstrich"), Marker(2700, "Drittes")]
    lieder = projekt.lieder()
    # Lied 2 geht über die Auslassung 1500–1800 hinweg: 300 Bilder fehlen im fertigen Video
    assert [(n, v, b) for n, _, v, b in lieder] == [(1, 400, 1200), (2, 1200, 2300), (3, 2300, 3350)]
    ziele = kdenlive.lieder_rendern(projekt, projekt.basis / "lieder_test", meldung=lambda *_: None)   # Flatpak sieht /tmp nicht
    assert [z.name for z in ziele] == ["01 Erstes.mp4", "02 Zweites _ mit Schrägstrich.mp4", "03 Drittes.mp4"]
    ist = pr.bilder_lesen(ziele[1])
    soll = pr.erwartung(projekt)[1200:2300]
    assert len(ist) == len(soll) == 1100
    fehler = [(i, a, b) for i, (a, b) in enumerate(zip(ist, soll))
              if (a != b if b[0] != "schwarz" else a[0] != "schwarz") and i + 1200 not in _blendfenster(projekt)]
    assert fehler == []
