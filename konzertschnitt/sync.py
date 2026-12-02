"""Kamerateile per Ton auf die Master-Tonspur synchronisieren.

Zweistufig, damit es auch mit wenig RAM über zwei Stunden funktioniert:

1. **Grob**: Lautstärke-Hüllkurve mit 100 Hz (log, hochpassgefiltert) des
   ganzen Teils gegen die des ganzen Masters korrelieren. Findet den Teil
   überall im Master, Genauigkeit ±10 ms.
2. **Fein**: An mehreren Stellen 10-s-Fenster des Kameratons mit GCC-PHAT
   gegen den Master (8 kHz) korrelieren. Genauigkeit < 1 ms. Die Streuung
   der Fenster zeigt Drift oder Fehlzuordnung an.

Pultton in mehreren Teilen (``master_zusammensetzen``): Jeder Kamerateil wird
gegen jeden Pultton-Teil synchronisiert. Ein Kamerateil, der über eine
Trennstelle läuft, liefert den genauen Abstand der beiden Pultton-Teile
(lückenlos, Lücke oder Überlappung). Ohne überbrückende Kamera hilft der
BWF-Zeitstempel der WAV-Datei, sonst wird mit kurzer Pause geschätzt – dann
hängt im Bild ohnehin nichts über die Stelle hinweg zusammen. Die Teile
werden zu einer WAV in ``Arbeitsdateien/`` verschmolzen (Lücken still).
"""

import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy import signal

from . import medien

RATE = 8000           # Abtastrate für den Sync
BLOCK = 80            # Proben je Hüllkurvenwert → 100 Hz
FENSTER = 10.0        # s, Feinfenster
SUCHE = 0.15          # s, Suchbereich um die Grobschätzung
PAUSE_GESCHAETZT = 2.0   # s, Abstand zwischen Pultton-Teilen ohne jede Messung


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


def teil_synchronisieren(master: MasterTon, pfad, info: medien.MedienInfo | None = None,
                         ton=None) -> SyncErgebnis:
    info = info or medien.untersuchen(pfad)
    if not info.hat_audio:
        raise ValueError(f"{pfad}: keine Tonspur – nur manueller Sync möglich")
    if ton is None:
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


def verlaesslich(e: SyncErgebnis, fps):
    return e.guete >= 3.0 and e.fenster >= 2 and e.streuung_ms <= 500 / fps


def master_noetig(projekt):
    """Müssen Pultton-Teile (neu) angeordnet und verschmolzen werden?"""
    m = projekt.master
    if any(t.versatz is None for t in m.teile):
        return True
    return len(m.teile) > 1 and not projekt.datei(m.datei).exists()


def master_zusammensetzen(projekt, meldung=print):
    """Pultton-Teile anordnen und zu einer Datei verschmelzen. Kamerateile,
    die dabei sicher gemessen wurden, bekommen gleich ihren Versatz. Kommt ein
    Teil vor den bisherigen Anfang, wird das Projekt bildgenau verschoben.
    Gibt die Kamera-Ergebnisse [(kamera, teil, SyncErgebnis)] zurück."""
    m = projekt.master
    teile = m.teile
    fps = float(projekt.fps)
    if len(teile) == 1:
        t = teile[0]
        t.versatz, t.messung = 0.0, {"methode": "einzig"}
        m.datei, m.dauer, m.abtastrate, m.dateigroesse = t.datei, t.dauer, t.abtastrate, t.dateigroesse
        return []
    meldung(f"Pultton: {len(teile)} Teile dekodieren …")
    toene = [MasterTon(projekt.datei(t.datei)) for t in teile]

    # Jeder Kamerateil gegen jeden Pultton-Teil
    kt = [(k, t) for k in projekt.kameras for t in k.teile]
    treffer = []                       # (kamera, teil, {pultton_index: SyncErgebnis})
    for k, t in kt:
        pfad = projekt.datei(t.datei)
        info = medien.untersuchen(pfad)
        if not info.hat_audio:
            continue
        meldung(f"  Übergänge messen mit {k.name}: {Path(t.datei).name} …")
        ton = medien.ton_laden(pfad, RATE)
        gut = {}
        for i, mt in enumerate(toene):
            e = teil_synchronisieren(mt, pfad, info, ton=ton)
            if verlaesslich(e, fps):
                gut[i] = e
        treffer.append((k, t, gut))

    # Abstände zwischen Pultton-Teilen: lage[j] − lage[i] = ton_i − ton_j
    paare = {}
    for k, _, gut in treffer:
        for i in gut:
            for j in gut:
                if i != j:
                    paare.setdefault((i, j), []).append((gut[i].ton_versatz - gut[j].ton_versatz, k.name))
    zeit = [medien.zeitstempel(projekt.datei(t.datei)) for t in teile]
    lage = [None] * len(teile)
    messung = [None] * len(teile)
    for start in range(len(teile)):
        if lage[start] is not None:
            continue
        # neue Gruppe ohne Verbindung zu den bisherigen: Zeitstempel oder Pause
        platziert = [i for i in range(len(teile)) if lage[i] is not None]
        bezug = next((i for i in platziert if zeit[i] is not None and zeit[start] is not None), None)
        if not platziert:
            lage[start], messung[start] = 0.0, {"methode": "bezug"}
        elif bezug is not None:
            lage[start] = lage[bezug] + zeit[start] - zeit[bezug]
            messung[start] = {"methode": "zeitstempel"}
        else:
            ende = max(lage[i] + teile[i].dauer for i in platziert)
            lage[start] = ende + PAUSE_GESCHAETZT
            messung[start] = {"methode": "geschätzt"}
        offen = [start]
        while offen:
            i = offen.pop()
            for j in range(len(teile)):
                if lage[j] is None and (i, j) in paare:
                    werte = np.array([w for w, _ in paare[(i, j)]])
                    lage[j] = lage[i] + float(np.median(werte))
                    messung[j] = {"methode": "kamera",
                                  "kameras": sorted({n for _, n in paare[(i, j)]}),
                                  "streuung_ms": round(float(np.ptp(werte)) * 1000, 3)}
                    offen.append(j)

    # Lage im Projekt: bisher angeordnete Teile bleiben, wo sie waren; kommt
    # etwas davor, rückt alles um ganze Bilder nach hinten.
    alt = next(((i, t.versatz) for i, t in enumerate(teile) if t.versatz is not None), (0, 0.0))
    roh = [x - lage[alt[0]] + alt[1] for x in lage]
    bilder = math.ceil(max(0.0, -min(roh)) * fps - 1e-9)
    verschiebung = bilder / fps
    if bilder:
        meldung(f"Pultton beginnt früher – Projekt rückt um {bilder} Bilder nach hinten")
        projekt.verschieben(bilder)
    for t, x, mess in zip(teile, roh, messung):
        t.versatz = x + verschiebung
        t.messung = mess
    for f, luecke, methode in projekt.master_uebergaenge():
        art = "lückenlos" if abs(luecke) < 0.002 else f"Lücke {luecke:.3f} s" if luecke > 0 \
            else f"Überlappung {-luecke:.3f} s"
        meldung(f"  Übergang bei {f / fps:.1f} s: {art} ({methode})")
    _master_schreiben(projekt, meldung)

    # Kamerateile, die schon sicher gemessen sind, gleich setzen
    ergebnisse = []
    for k, t, gut in treffer:
        if t.versatz is not None or not gut:
            continue
        i, e = max(gut.items(), key=lambda x: x[1].guete)
        basis = teile[i].versatz
        e = SyncErgebnis(versatz=basis + e.versatz, ton_versatz=basis + e.ton_versatz, guete=e.guete,
                         streuung_ms=e.streuung_ms, drift_ppm=e.drift_ppm, fenster=e.fenster)
        t.versatz = e.versatz
        t.sync = {**e.als_dict(), "methode": "auto"}
        ergebnisse.append((k, t, e))
    return ergebnisse


def _master_schreiben(projekt, meldung):
    """Pultton-Teile zu einer WAV verschmelzen: Lücken still, bei Überlappung
    gilt der frühere Teil. Probengenau."""
    m = projekt.master
    teile = sorted(m.teile, key=lambda t: t.versatz)
    rate = max(t.abtastrate for t in teile) or 48000
    ziel = projekt.basis / "Arbeitsdateien" / f"Pultton_{projekt.pfad.stem}.wav"
    ziel.parent.mkdir(exist_ok=True)
    eingaben, graph, namen = [], [], []
    pos = 0
    for n, t in enumerate(teile):
        start = int(round(t.versatz * rate))
        if start > pos:
            graph.append(f"anullsrc=r={rate}:cl=stereo,atrim=end_sample={start - pos},"
                         f"aformat=sample_fmts=s32:channel_layouts=stereo[s{n}]")
            namen.append(f"[s{n}]")
            pos = start
        weg = pos - start
        laenge = int(round(t.dauer * rate))
        if weg >= laenge:
            continue
        eingaben += ["-i", str(projekt.datei(t.datei))]
        graph.append(f"[{len(eingaben) // 2 - 1}:a:0]aresample={rate},aformat=sample_fmts=s32:channel_layouts=stereo,"
                     f"atrim=start_sample={weg},asetpts=N/SR/TB[t{n}]")
        namen.append(f"[t{n}]")
        pos = start + laenge
    graph.append(f"{''.join(namen)}concat=n={len(namen)}:v=0:a=1[aus]")
    tmp = ziel.with_suffix(".tmp.wav")
    meldung(f"Pultton verschmelzen → {ziel.relative_to(projekt.basis)}")
    subprocess.run([medien.FFMPEG, "-v", "error", "-nostdin", "-y", *eingaben, "-filter_complex", ";".join(graph),
                    "-map", "[aus]", "-c:a", "pcm_s24le", "-rf64", "auto", str(tmp)], check=True)
    tmp.replace(ziel)
    info = medien.untersuchen(ziel)
    m.datei = str(ziel.relative_to(projekt.basis))
    m.dauer, m.abtastrate, m.dateigroesse = info.dauer, info.abtastrate, info.dateigroesse
    (cache_ordner(projekt) / "master_huellkurve.npy").unlink(missing_ok=True)


def folgeteile_buendig(projekt, meldung=print):
    """Gesplittete Aufnahmen (z. B. AVCHD 00000/00001.MTS): Schließt ein Teil
    bis auf ein Bild an den vorigen derselben Kamera an, wird er bündig
    gesetzt – so entsteht an der Trennstelle weder Lücke noch Doppelbild."""
    fps = projekt.fps
    for k in projekt.kameras:
        teile = sorted((t for t in k.teile if t.versatz is not None), key=lambda t: t.versatz)
        for a, b in zip(teile, teile[1:]):
            ende = a.versatz_frames(fps) + a.frames
            if b.versatz_frames(fps) != ende and abs(b.versatz_frames(fps) - ende) <= 1:
                b.versatz = float(a.versatz + a.frames / fps)
                b.sync = {**(b.sync or {}), "folgeteil": True}
                meldung(f"  {k.name}: {Path(b.datei).name} schließt bündig an {Path(a.datei).name} an")


def projekt_synchronisieren(projekt, nur_fehlende=True, meldung=print):
    """Pultton anordnen (falls nötig) und alle (bzw. alle noch nicht
    synchronen) Kamerateile synchronisieren."""
    ergebnisse = []
    if not nur_fehlende and len(projekt.master.teile) > 1:
        for t in projekt.master.teile[1:]:        # neu messen, der erste Teil bleibt der Bezug
            t.versatz = None
    if master_noetig(projekt):
        ergebnisse += master_zusammensetzen(projekt, meldung)
    erledigt = {id(t) for _, t, _ in ergebnisse}
    offen = [(k, t) for k in projekt.kameras for t in k.teile
             if not (nur_fehlende and t.versatz is not None) and id(t) not in erledigt]
    if not offen:
        folgeteile_buendig(projekt, meldung)
        if not ergebnisse:
            meldung("Alle Teile sind schon synchron.")
        return ergebnisse
    meldung(f"Master dekodieren: {projekt.master.datei}")
    master = MasterTon(projekt.datei(projekt.master.datei))
    _huellkurve_speichern(projekt, master.env)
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
    folgeteile_buendig(projekt, meldung)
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
