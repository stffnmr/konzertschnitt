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
