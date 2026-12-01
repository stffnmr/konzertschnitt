"""Synthetisches Konzertmaterial mit bekannter Wahrheit.

* Master: 150 s „Musik“ (Akkorde, Pausen zwischen Liedern, Applaus-Rauschen)
* Kameras mit Raumklang-Ton, nicht bildgenauen Versätzen, Ton-/Bild-Versatz
  im Container, zwei Teilen pro Kamera und einer Kamera, die vor dem Master
  startet.
* Jedes Videobild trägt Kamerafarbe und Bildnummer als Strichcode, damit
  Renderergebnisse bildgenau geprüft werden können.

Aufruf: python tests/testmaterial.py [Zielordner]
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.io import wavfile

FPS = 25
B, H = 320, 180
SR = 48000
MASTER_DAUER = 150.0
BITS = 16
FARBEN = {"Hand": (200, 40, 40), "Seite": (40, 160, 40), "Stativ": (40, 70, 200)}

# Kamera → Liste von Teilen: (Master-Zeit erstes Bild, Dauer, Ton-Verzögerung im Container, Endung)
KAMERAS = {
    "Hand": [(4.37, 65.0, 0.12, ".ts"), (78.11, 66.0, 0.12, ".ts")],
    "Seite": [(-2.5, 151.0, 0.0, ".mp4")],
    # Stativ: eine Aufnahme, von der Kamera in zwei Dateien gesplittet
    "Stativ": [(10.0, 130.0, 0.0, ".MTS")],
}
STATIV_SPLIT = 60.0


def master_ton(rng):
    n = int(MASTER_DAUER * SR)
    t = np.arange(n) / SR
    ton = np.zeros(n)
    pos = 0.0
    while pos < MASTER_DAUER:
        if rng.random() < 0.04:                       # Pause zwischen Liedern + Applaus
            dauer = rng.uniform(2, 4)
            a, b = int(pos * SR), int(min(MASTER_DAUER, pos + dauer) * SR)
            ton[a:b] += rng.normal(0, 0.05, b - a) * np.hanning(b - a)
            pos += dauer
            continue
        dauer = rng.uniform(0.15, 1.0)
        a, b = int(pos * SR), int(min(MASTER_DAUER, pos + dauer) * SR)
        huelle = np.minimum(1, np.linspace(0, 8, b - a)) * np.exp(-np.linspace(0, rng.uniform(1, 4), b - a))
        for f in rng.uniform(150, 1500, 3):
            ton[a:b] += 0.08 * huelle * np.sin(2 * np.pi * f * t[a:b] + rng.uniform(0, 6))
        pos += dauer
    return ton


def kamera_ton(master, beginn, dauer, rng):
    """Kameramikro: Raumhall, Tiefpass, leiser, Eigenrauschen. Vor/nach dem
    Master nur Rauschen."""
    n = int(dauer * SR)
    a = int(round(beginn * SR))
    aus = np.zeros(n)
    lo, hi = max(0, a), min(len(master), a + n)
    if hi > lo:
        aus[lo - a: hi - a] = master[lo:hi]
    hall = np.exp(-np.arange(int(0.25 * SR)) / (0.05 * SR)) * rng.normal(0, 1, int(0.25 * SR))
    hall *= 0.02
    hall[0] = 1.0
    aus = signal.oaconvolve(aus, hall, mode="full")[:n]
    sos = signal.butter(4, 3500, "low", fs=SR, output="sos")
    aus = 0.3 * signal.sosfilt(sos, aus) + rng.normal(0, 0.003, n)
    return aus


def bilder(farbe, anzahl):
    """rgb24-Bilder: Hintergrund = Kamerafarbe, Strichcode = Bildnummer."""
    basis = np.empty((H, B, 3), np.uint8)
    basis[:] = farbe
    for i in range(anzahl):
        bild = basis.copy()
        for bit in range(BITS):
            wert = 255 if (i >> bit) & 1 else 0
            bild[70:110, bit * 20: bit * 20 + 20] = wert
        yield bild.tobytes()


def video_schreiben(ziel, farbe, frames, ton, ton_verzoegerung, wav_tmp):
    wavfile.write(wav_tmp, SR, (np.clip(ton, -1, 1) * 32767).astype(np.int16))
    endung = Path(ziel).suffix.lower()
    if endung == ".mp4":
        audio = ["-c:a", "aac", "-b:a", "128k"]
    elif endung == ".mts":
        audio = ["-c:a", "ac3", "-b:a", "192k", "-f", "mpegts"]
    else:
        audio = ["-c:a", "aac", "-b:a", "128k", "-f", "mpegts"]
    befehl = ["ffmpeg", "-v", "error", "-y",
              "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{B}x{H}", "-r", str(FPS), "-i", "-",
              "-itsoffset", f"{ton_verzoegerung}", "-i", str(wav_tmp),
              "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "ultrafast",
              "-qp", "10", "-g", str(FPS), "-pix_fmt", "yuv420p", *audio, str(ziel)]
    proc = subprocess.Popen(befehl, stdin=subprocess.PIPE)
    for b in bilder(farbe, frames):
        proc.stdin.write(b)
    proc.stdin.close()
    if proc.wait():
        raise RuntimeError(f"ffmpeg fehlgeschlagen: {ziel}")


def erzeugen(ordner):
    ordner = Path(ordner)
    wahrheit_pfad = ordner / "wahrheit.json"
    if wahrheit_pfad.exists():
        return json.loads(wahrheit_pfad.read_text())
    ordner.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7)
    master = master_ton(rng)
    wavfile.write(ordner / "Mischpult.wav", SR,
                  (np.clip(np.stack([master, master * 0.9], 1), -1, 1) * 32767).astype(np.int16))
    wahrheit = {"master": "Mischpult.wav", "kameras": {}}
    tmp = ordner / "tmp.wav"
    for name, teile in KAMERAS.items():
        dateien = []
        for nr, (beginn, dauer, verz, endung) in enumerate(teile, 1):
            frames = int(dauer * FPS)
            ton = kamera_ton(master, beginn + verz, dauer - verz, rng)
            if name == "Stativ":
                # Kamera splittet die Aufnahme in zwei Dateien
                n1 = int(STATIV_SPLIT * FPS)
                for k, (f0, f1) in enumerate([(0, n1), (n1, frames)]):
                    ziel = ordner / f"{name}_{k:05d}{endung}"
                    t0, t1 = f0 / FPS, f1 / FPS
                    teil_ton = ton[int(t0 * SR): int(t1 * SR)]
                    _video_ab(ziel, FARBEN[name], f0, f1 - f0, teil_ton, tmp)
                    dateien.append(ziel.name)
                wahrheit["kameras"][name] = [{"dateien": dateien, "versatz": beginn, "frames": frames}]
                continue
            ziel = ordner / f"{name}_H{nr}{endung}"
            video_schreiben(ziel, FARBEN[name], frames, ton, verz, tmp)
            wahrheit["kameras"].setdefault(name, []).append(
                {"dateien": [ziel.name], "versatz": beginn, "frames": frames})
    tmp.unlink()
    wahrheit_pfad.write_text(json.dumps(wahrheit, indent=1))
    return wahrheit


def _video_ab(ziel, farbe, erstes, anzahl, ton, wav_tmp):
    """Wie video_schreiben, aber Bildnummern ab ``erstes`` (gesplittete Aufnahme)."""
    wavfile.write(wav_tmp, SR, (np.clip(ton, -1, 1) * 32767).astype(np.int16))
    befehl = ["ffmpeg", "-v", "error", "-y",
              "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{B}x{H}", "-r", str(FPS), "-i", "-",
              "-i", str(wav_tmp), "-map", "0:v", "-map", "1:a",
              "-c:v", "libx264", "-preset", "ultrafast", "-qp", "10", "-g", str(FPS),
              "-pix_fmt", "yuv420p", "-c:a", "ac3", "-b:a", "192k", "-f", "mpegts", str(ziel)]
    proc = subprocess.Popen(befehl, stdin=subprocess.PIPE)
    gen = bilder(farbe, erstes + anzahl)
    for i, b in enumerate(gen):
        if i >= erstes:
            proc.stdin.write(b)
    proc.stdin.close()
    if proc.wait():
        raise RuntimeError(f"ffmpeg fehlgeschlagen: {ziel}")


def bild_lesen(rgb):
    """(Kamera, Bildnummer) aus einem rgb24-Bild (H×B×3) lesen."""
    hinter = rgb[10:40, 10:40].reshape(-1, 3).mean(0)
    abstand = {n: np.abs(hinter - np.array(f)).sum() for n, f in FARBEN.items()}
    kamera = min(abstand, key=abstand.get)
    if abstand[kamera] > 60:
        kamera = "schwarz" if hinter.sum() < 60 else None
    nr = 0
    for bit in range(BITS):
        if rgb[80:100, bit * 20 + 5: bit * 20 + 15].mean() > 128:
            nr |= 1 << bit
    return kamera, nr


if __name__ == "__main__":
    ziel = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent.parent / ".testdaten")
    print(json.dumps(erzeugen(ziel), indent=1))
