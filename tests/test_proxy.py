import subprocess

import numpy as np
import pytest

from konzertschnitt import proxy

from . import testmaterial as tm


def _kachel(pfad, frame, x, y):
    kb, kh = proxy.KACHEL
    roh = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(pfad), "-vf",
         f"select=eq(n\\,{frame}),crop={kb}:{kh}:{x * kb}:{y * kh},scale={tm.B}:{tm.H}",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True).stdout
    return tm.bild_lesen(np.frombuffer(roh, np.uint8).reshape(tm.H, tm.B, 3))


@pytest.mark.langsam
def test_mosaik_synchron(projekt):
    pfad = proxy.mosaik_erzeugen(projekt, meldung=lambda *_: None)
    assert proxy.aktuell(projekt)
    for frame in (10, 300, 1700, 2000, 3600):
        for i, k in enumerate(projekt.kameras):
            x, y = proxy.kachel_position(i, len(projekt.kameras))
            kam, nr = _kachel(pfad, frame, x, y)
            t = projekt.teil_bei(k.name, frame)
            if t is None:
                assert kam != k.name, (frame, k.name)
            else:
                assert (kam, nr) == (k.name, t.beginn + frame - t.versatz_frames(projekt.fps)), (frame, k.name)
