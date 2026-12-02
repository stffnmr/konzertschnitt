"""Gerendertes Video Bild für Bild gegen das Projektmodell prüfen."""

import subprocess

import numpy as np

from . import testmaterial as tm


def bilder_lesen(pfad):
    roh = subprocess.run(["ffmpeg", "-v", "error", "-i", str(pfad), "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-s", f"{tm.B}x{tm.H}", "-"],
                         capture_output=True, check=True).stdout
    bilder = np.frombuffer(roh, np.uint8).reshape(-1, tm.H, tm.B, 3)
    return [tm.bild_lesen(b) for b in bilder]


def erwartung(p):
    """Liste (kamera, quellbild) je Ausgabebild; None-Kamera = schwarz/Lücke."""
    aus = []
    for von, bis in p.behaltene_bereiche():
        for m in range(von, bis):
            kam = p.kamera_bei(m)
            t = p.teil_bei(kam, m)           # leere Wiedergabespur → None → schwarz
            aus.append((kam, t.beginn + m - t.versatz_frames(p.fps)) if t else ("schwarz", None))
    return aus


def vergleichen(p, pfad, rand=0):
    ist = bilder_lesen(pfad)
    soll = erwartung(p)
    assert len(ist) == len(soll), (len(ist), len(soll))
    fehler = []
    for i, (a, b) in enumerate(zip(ist, soll)):
        if i < rand or i >= len(soll) - rand:
            continue
        if b[0] == "schwarz":
            ok = a[0] == "schwarz"
        else:
            ok = a == b
        if not ok:
            fehler.append((i, a, b))
    return fehler
