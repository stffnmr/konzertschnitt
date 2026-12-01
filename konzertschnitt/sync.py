"""Kamerateile per Ton auf die Master-Tonspur synchronisieren.

Zweistufig, damit es auch mit wenig RAM über zwei Stunden funktioniert:

1. **Grob**: Lautstärke-Hüllkurve mit 100 Hz (log, hochpassgefiltert) des
   ganzen Teils gegen die des ganzen Masters korrelieren. Findet den Teil
   überall im Master, Genauigkeit ±10 ms.
2. **Fein**: An mehreren Stellen 10-s-Fenster des Kameratons mit GCC-PHAT
   gegen den Master (8 kHz) korrelieren. Genauigkeit < 1 ms. Die Streuung
   der Fenster zeigt Drift oder Fehlzuordnung an.
"""

from dataclasses import dataclass

import numpy as np
from scipy import signal

from . import medien

RATE = 8000           # Abtastrate für den Sync
BLOCK = 80            # Proben je Hüllkurvenwert → 100 Hz
FENSTER = 10.0        # s, Feinfenster
SUCHE = 0.15          # s, Suchbereich um die Grobschätzung


@dataclass
class SyncErgebnis:
    versatz: float            # Master-Zeit (s) des ersten Videobilds
    ton_versatz: float        # Master-Zeit (s) der ersten Tonprobe
    guete: float              # Abstand Hauptgipfel zu Nebengipfel (> 2 gut)
    streuung_ms: float        # max. Abweichung der Feinfenster vom Median
    drift_ppm: float          # Steigung der Feinfenster
    fenster: int              # Zahl verwertbarer Feinfenster

    def als_dict(self):
        return {k: round(v, 6) if isinstance(v, float) else v for k, v in self.__dict__.items()}

    def warnungen(self, fps):
        w = []
        frame_ms = 1000 / fps
        if self.guete < 2.0:
            w.append(f"unsicher (Güte {self.guete:.1f})")
        if self.streuung_ms > frame_ms / 2:
            w.append(f"Feinfenster streuen um {self.streuung_ms:.1f} ms (Drift oder falsche Stelle?)")
        if self.fenster < 2:
            w.append("zu wenig verwertbare Fenster")
        return w


def huellkurve(ton):
    """Linearer RMS-Wert je 10 ms."""
    n = len(ton) // BLOCK
    bloecke = ton[: n * BLOCK].reshape(n, BLOCK)
    return np.sqrt(np.mean(bloecke.astype(np.float64) ** 2, axis=1)).astype(np.float32)


def _merkmal(env):
    """Log-Hüllkurve, um 1-s-Mittel bereinigt und normiert – unabhängig von
    Pegel und Klangfarbe (Kameramikro vs. Mischpult)."""
    log = np.log10(env.astype(np.float64) + 1e-5)
    mittel = signal.oaconvolve(log, np.ones(100) / 100, mode="same")
    m = log - mittel
    return (m - m.mean()) / (m.std() + 1e-9)


def grob(master_env, teil_env):
    """Lag in Hüllkurvenwerten (teil[n] ≈ master[n + lag]) und Güte."""
    a, b = _merkmal(master_env), _merkmal(teil_env)
    c = signal.correlate(a, b, mode="full", method="fft")
    # Überlappung berücksichtigen, damit Randtreffer nicht bevorzugt werden
    ueberlapp = signal.correlate(np.ones_like(a), np.ones_like(b), mode="full", method="fft")
    mindest = min(len(b), len(a)) * 0.3
    c = np.where(ueberlapp > mindest, c / np.maximum(ueberlapp, 1), -np.inf)
    i = int(np.argmax(c))
    gipfel = c[i]
    rest = c.copy()
    rest[max(0, i - 100): i + 100] = -np.inf
    endlich = rest[np.isfinite(rest)]
    zweiter = endlich.max() if len(endlich) else 0.0
    streu = endlich.std() if len(endlich) else 1.0
    guete = (gipfel - zweiter) / (streu + 1e-9)
    return i - (len(b) - 1), float(guete)


def gcc_phat(x, y):
    n = 1 << int(np.ceil(np.log2(len(x) + len(y))))
    X = np.fft.rfft(x, n)
    Y = np.fft.rfft(y, n)
    R = Y * np.conj(X)
    R /= np.abs(R) + 1e-12
    return np.fft.irfft(R, n)


def fein(master_ton, teil_ton, grob_lag):
    """Feinversätze (in Proben) an mehreren Stellen des Teils."""
    w = int(FENSTER * RATE)
    m = int(SUCHE * RATE)
    # Bereich des Teils, der im Master liegt
    start = max(0, -grob_lag + m)
    ende = min(len(teil_ton), len(master_ton) - grob_lag - m) - w
    if ende <= start:
        return []
    anzahl = int(np.clip((ende - start) / (60 * RATE), 3, 12))
    punkte = np.linspace(start, ende, anzahl).astype(int)
    ergebnis = []
    for s in punkte:
        x = teil_ton[s: s + w]
        if np.sqrt(np.mean(x ** 2)) < 1e-4:          # Stille
            continue
        y = master_ton[s + grob_lag - m: s + grob_lag + w + m]
        cc = gcc_phat(x, y)[: 2 * m + 1]
        k = int(np.argmax(cc))
        schaerfe = cc[k] / (np.std(cc) + 1e-12)
        if schaerfe < 6:                               # kein klarer Gipfel
            continue
        ergebnis.append((s, grob_lag + k - m))
    return ergebnis


class MasterTon:
    """Master einmal dekodieren, dann beliebig viele Teile synchronisieren."""

    def __init__(self, pfad):
        self.ton = medien.ton_laden(pfad, RATE)
        self.env = huellkurve(self.ton)


def teil_synchronisieren(master: MasterTon, pfad, info: medien.MedienInfo | None = None) -> SyncErgebnis:
    info = info or medien.untersuchen(pfad)
    if not info.hat_audio:
        raise ValueError(f"{pfad}: keine Tonspur – nur manueller Sync möglich")
    ton = medien.ton_laden(pfad, RATE)
    lag_env, guete = grob(master.env, huellkurve(ton))
    feine = fein(master.ton, ton, lag_env * BLOCK)
    if feine:
        lags = np.array([l for _, l in feine], dtype=float)
        median = float(np.median(lags))
        streuung = float(np.max(np.abs(lags - median))) / RATE * 1000
        if len(feine) >= 3:
            pos = np.array([s for s, _ in feine], dtype=float)
            drift = float(np.polyfit(pos, lags, 1)[0]) * 1e6
        else:
            drift = 0.0
    else:
        median, streuung, drift = float(lag_env * BLOCK), float("nan"), 0.0
    ton_versatz = median / RATE
    versatz = ton_versatz + ((info.video_start or 0.0) - (info.audio_start or 0.0))
    return SyncErgebnis(versatz=versatz, ton_versatz=ton_versatz, guete=guete,
                        streuung_ms=streuung, drift_ppm=drift, fenster=len(feine))


def projekt_synchronisieren(projekt, nur_fehlende=True, meldung=print):
    """Alle (bzw. alle noch nicht synchronen) Teile synchronisieren."""
    offen = [(k, t) for k in projekt.kameras for t in k.teile
             if not (nur_fehlende and t.versatz is not None)]
    if not offen:
        meldung("Alle Teile sind schon synchron.")
        return []
    meldung(f"Master dekodieren: {projekt.master.datei}")
    master = MasterTon(projekt.datei(projekt.master.datei))
    _huellkurve_speichern(projekt, master.env)
    ergebnisse = []
    for k, t in offen:
        meldung(f"  {k.name}: {t.datei} …")
        e = teil_synchronisieren(master, projekt.datei(t.datei))
        t.versatz = e.versatz
        t.sync = {**e.als_dict(), "methode": "auto"}
        ergebnisse.append((k, t, e))
        frames = t.versatz_frames(projekt.fps)
        text = f"    Versatz {e.versatz:+.4f} s = Frame {frames:+d}, Güte {e.guete:.1f}, Streuung {e.streuung_ms:.2f} ms, Drift {e.drift_ppm:+.0f} ppm"
        meldung(text)
        for w in e.warnungen(float(projekt.fps)):
            meldung(f"    ⚠ {w}")
    return ergebnisse


def cache_ordner(projekt):
    ordner = projekt.basis / (projekt.pfad.stem + ".cache")
    ordner.mkdir(exist_ok=True)
    return ordner


def _huellkurve_speichern(projekt, env):
    np.save(cache_ordner(projekt) / "master_huellkurve.npy", env)


def huellkurve_laden(projekt):
    """Hüllkurve des Masters (100 Hz) für die Wellenform in der GUI."""
    pfad = cache_ordner(projekt) / "master_huellkurve.npy"
    if pfad.exists():
        return np.load(pfad)
    env = huellkurve(medien.ton_laden(projekt.datei(projekt.master.datei), RATE))
    np.save(pfad, env)
    return env
