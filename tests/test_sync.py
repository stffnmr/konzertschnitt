import pytest


def test_versatz_genau(projekt, material):
    _, wahrheit = material
    for k in projekt.kameras:
        soll = [t["versatz"] for t in wahrheit["kameras"][k.name]]
        for t, s in zip(k.teile, soll):
            assert t.versatz == pytest.approx(s, abs=0.002), (k.name, t.datei)
            assert t.sync["guete"] > 3
            assert t.sync["streuung_ms"] < 1


def test_versatz_frames_gerundet(projekt):
    assert projekt.kamera("Hand").teile[0].versatz_frames(projekt.fps) == 109     # 4.37 s · 25
    assert projekt.kamera("Seite").teile[0].versatz_frames(projekt.fps) in (-62, -63)


def test_pultton_aus_gekuerzten_teilen(projekt, tmp_path):
    """Geteilter und vorn gekürzter Pultton wird probengenau verschmolzen."""
    import numpy as np

    from konzertschnitt import medien, sync
    projekt.pfad = tmp_path / "p.json"
    (tmp_path / "Arbeitsdateien").mkdir()
    m = projekt.master.teile[0]
    original = projekt.datei(m.datei)
    rechts = projekt.teilen(m, 60 * 25)                 # bei 60 s teilen
    projekt.trimmen(rechts, "anfang", 70 * 25)          # 60–70 s weg → Stille
    projekt.trimmen(rechts, "ende", 140 * 25)           # Ende bei 140 s
    assert not projekt.master_einfach()
    sync.master_schreiben(projekt, meldung=lambda *_: None)
    aus = medien.ton_laden(projekt.datei(projekt.master.datei), 48000)
    ein = medien.ton_laden(original, 48000)
    s = 48000
    assert len(aus) == pytest.approx(140 * s, abs=2)
    assert np.allclose(aus[:60 * s], ein[:60 * s], atol=1e-3)
    assert np.abs(aus[60 * s + 10: 70 * s - 10]).max() < 1e-6
    assert np.allclose(aus[70 * s: 140 * s - 10], ein[70 * s: 140 * s - 10], atol=1e-3)
