"""Vorschau aus Clip-Proxies: mpv setzt die Kameras bildgenau an ihren Lagen zusammen."""

import numpy as np
import pytest

from konzertschnitt import analyse, proxy

from . import testmaterial as tm

mpv = pytest.importorskip("mpv")


def _bilder(edl, lavfi, zeiten, fps):
    """Bild der zusammengesetzten Vorschau zu den Zeiten (Frames) – ohne Bildschirm,
    in einem eigenen Prozess (libmpv und Qt im selben Prozess vertragen sich nicht)."""
    import json
    import subprocess
    import sys
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        ziel = f"{tmp}/bilder.npz"
        subprocess.run([sys.executable, "-c", _HELFER, str(edl), lavfi, json.dumps(list(zeiten)), str(fps), ziel],
                       check=True, timeout=120)
        daten = np.load(ziel)
        return {int(k): daten[k] for k in daten.files}


_HELFER = """
import json, locale, sys, time
import numpy as np
import mpv
edl, lavfi, zeiten, fps, ziel = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), float(sys.argv[4]), sys.argv[5]
locale.setlocale(locale.LC_NUMERIC, "C")
m = mpv.MPV(vo="null", ao="null", pause=True, hr_seek="yes")
m["lavfi-complex"] = lavfi
m.loadfile(edl)
ende = time.time() + 10
while m.duration is None and time.time() < ende:
    time.sleep(0.05)
aus = {}
for f in zeiten:
    m.seek(f / fps + 0.001, reference="absolute", precision="exact")
    time.sleep(0.4)
    aus[str(f)] = np.array(m.screenshot_raw())[..., :3]
m.terminate()
np.savez(ziel, **aus)
"""


def _kachel(bild, i, anzahl):
    kb, kh = proxy.KACHEL
    x, y = proxy.kachel_position(i, anzahl)
    k = bild[y * kh:(y + 1) * kh, x * kb:(x + 1) * kb]
    # auf Originalgröße verkleinern (nächster Nachbar), dann Strichcode lesen
    zy = (np.arange(tm.H) * kh / tm.H).astype(int)
    zx = (np.arange(tm.B) * kb / tm.B).astype(int)
    return tm.bild_lesen(k[zy][:, zx])


def _pruefen(p, bilder, abbildung):
    for f, bild in bilder.items():
        m = abbildung(f)
        for i, k in enumerate(p.kameras):
            kam, nr = _kachel(bild, i, len(p.kameras))
            t = p.teil_bei(k.name, m)
            if t is None:
                assert kam == "schwarz", (f, k.name, kam)
            else:
                assert (kam, nr) == (k.name, t.beginn + m - t.versatz_frames(p.fps)), (f, m, k.name)


@pytest.mark.langsam
def test_clip_proxies_bildgenau(projekt):
    assert proxy.alle_erzeugen(projekt, meldung=lambda *_: None) is not None
    assert proxy.aktuell(projekt) and not proxy.alle_erzeugen(projekt, meldung=lambda *_: None)   # nur einmal
    # Teil-Clip: Stativ an Bild 1000 geteilt, der zweite Teil bleibt an seiner Lage
    k = projekt.kamera("Stativ")
    analyse.teilen(projekt, k, k.teile[0], [1000])
    assert proxy.aktuell(projekt)                    # gleiche Datei → kein neuer Proxy
    edl, lavfi = proxy.schnittliste(projekt)
    _pruefen(projekt, _bilder(edl, lavfi, (10, 300, 1700, 2000, 3600), float(projekt.fps)), lambda f: f)
    # Clip verschieben = nur neue Schnittliste
    projekt.platzieren(k.teile[1], None)
    projekt.platzieren(k.teile[1], 100.0)
    edl, lavfi = proxy.schnittliste(projekt)
    _pruefen(projekt, _bilder(edl, lavfi, (2400, 2600, 3400), float(projekt.fps)), lambda f: f)


@pytest.mark.langsam
def test_schnittvorschau_bereiche(projekt):
    proxy.alle_erzeugen(projekt, meldung=lambda *_: None)
    projekt.auslassen(1500, 1800)
    projekt.auslassen(2500, 2600)
    bereiche = projekt.behaltene_bereiche()
    edl, lavfi = proxy.schnittliste(projekt, bereiche)
    zeiten = (100, 1499, 1500, 2150, 2250)          # Zeit im fertigen Video
    _pruefen(projekt, _bilder(edl, lavfi, zeiten, float(projekt.fps)), projekt.ausgabe_zu_master)


def test_vorschlag_in_schnittliste(projekt, monkeypatch):
    """Probehalber: Vorschlag nur in den freien Stücken der Spur, mit passendem Dateianfang."""
    from pathlib import Path
    monkeypatch.setattr(proxy, "clip_pfad", lambda p, d: Path("/proc") / Path(d).name)
    monkeypatch.setattr(Path, "exists", lambda self: True)
    k = projekt.kamera("Hand")
    h1, h2 = k.teile
    v1 = h1.versatz_frames(projekt.fps)
    projekt.platzieren(h2, None)                       # H2 liegt im Korb, hat nur einen Vorschlag
    eintraege = proxy._kamera_spur(projekt, k, [(0, 4000)], "schwarz.mp4", probe=[(h2, v1 + 1000)])
    proben = [e for e in eintraege if "Hand_H2" in e]
    assert len(proben) == 1                            # nur hinter H1 (H1 endet bei v1+1625)
    _, start, laenge = proben[0].rsplit(",", 2)
    assert float(start) == pytest.approx(625 / 25, abs=1e-6)       # H2 ab seinem 625. Bild
    assert float(laenge) == pytest.approx((1650 - 625) / 25, abs=1e-6)
