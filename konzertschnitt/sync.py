"""Kamerateile per Ton auf die Master-Tonspur synchronisieren.

Zweistufig, damit es auch mit wenig RAM über zwei Stunden funktioniert:

1. **Grob**: Lautstärke-Hüllkurve mit 100 Hz (log, hochpassgefiltert) des
   ganzen Teils gegen die des ganzen Masters korrelieren. Findet den Teil
   überall im Master, Genauigkeit ±10 ms.
2. **Fein**: An mehreren Stellen 10-s-Fenster des Kameratons mit GCC-PHAT
   gegen den Master (8 kHz) korrelieren. Genauigkeit < 1 ms. Die Streuung
   der Fenster zeigt Drift oder Fehlzuordnung an.

Ergebnis sind **Vorschläge** (``vorschlaege``): bis zu drei Kandidaten je
Clip, die die GUI anzeigt und erst auf Bestätigung platziert. Pultton-Teile
im Korb werden über bereits platzierte Kameras gefunden, die über sie laufen
(``master_vorschlaege``). ``master_schreiben`` verschmilzt die platzierten
Pultton-Teile zu einer WAV (Lücken still). ``projekt_synchronisieren`` (für
``ks sync``) übernimmt die besten verlässlichen Vorschläge auf freie Plätze.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy import signal

from . import medien

RATE = 8000           # Abtastrate für den Sync
BLOCK = 80            # Proben je Hüllkurvenwert → 100 Hz
FENSTER = 10.0        # s, Feinfenster
SUCHE = 1.0           # s, Suchbereich der Feinfenster um die Grobschätzung (Drift bis ~1 s je Hälfte)
PAUSE_GESCHAETZT = 2.0   # s, Abstand zwischen Pultton-Teilen ohne jede Messung


@dataclass
class SyncErgebnis:
    versatz: float            # Master-Zeit (s) des ersten Videobilds
    ton_versatz: float        # Master-Zeit (s) der ersten Tonprobe
    guete: float              # Abstand Hauptgipfel zu Nebengipfel (> 2 gut)
    streuung_ms: float        # typische Abweichung eines Feinfensters (robust, ohne Ausreißer)
    drift_ppm: float          # Steigung der Feinfenster
    fenster: int              # Zahl verwertbarer Feinfenster (ohne Ausreißer)
    bezug: float = 0.0        # projekt.verschoben beim Messen – Lage gilt für diesen Stand
    unsicher_ms: float = float("nan")   # wie genau die Lage selbst ist (Fehler des Medians)
    ausreisser: int = 0       # Feinfenster, die woanders hinzeigten (Applaus, Stille …) – verworfen

    def lage(self, projekt):
        """Vorgeschlagene Lage, umgerechnet auf den aktuellen Stand (falls das
        Projekt seit der Messung nach hinten gerückt ist)."""
        return self.versatz + projekt.verschoben - self.bezug

    def als_dict(self):
        return {k: round(v, 6) if isinstance(v, float) else v for k, v in self.__dict__.items() if k != "bezug"}

    def warnungen(self, fps):
        w = []
        frame_ms = 1000 / fps
        if self.guete < 2.0:
            w.append(f"unsicher (Güte {self.guete:.1f})")
        genau = self.unsicher_ms if self.unsicher_ms == self.unsicher_ms else self.streuung_ms
        if genau > frame_ms / 2:
            w.append(f"Lage nur auf ±{genau:.0f} ms genau (Feinfenster streuen um {self.streuung_ms:.0f} ms)")
        if self.fenster < 2:
            w.append("zu wenig verwertbare Fenster")
        if abs(self.drift_ppm) > 100:
            w.append(f"Drift {self.drift_ppm:+.0f} ppm – Material › Pultton-Drift prüfen")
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
    """Pultton einmal dekodieren, dann beliebig viele Teile synchronisieren."""

    def __init__(self, pfad):
        self.ton = medien.ton_laden(pfad, RATE)
        self.env = huellkurve(self.ton)


class TonLager:
    """Kameraton je Datei einmal dekodieren (für Teil-Clips derselben Datei)."""

    def __init__(self, projekt):
        self.p = projekt
        self._daten = {}

    def ton(self, teil):
        """Ton eines Kamerateils ab seinem ersten Bild (Probe 0 = Bild ``beginn``)."""
        pfad = self.p.datei(teil.datei)
        if pfad not in self._daten:
            info = medien.untersuchen(pfad)
            if not info.hat_audio:
                self._daten[pfad] = (info, None)
            else:
                self._daten[pfad] = (info, medien.ton_laden(pfad, RATE))
        info, ton = self._daten[pfad]
        if ton is None:
            return None
        fps = float(self.p.fps)
        start = int(round(((info.video_start or 0.0) - (info.audio_start or 0.0) + teil.beginn / fps) * RATE))
        laenge = int(round(teil.frames / fps * RATE))
        if start < 0:
            return np.concatenate([np.zeros(-start, np.float32), ton[: max(0, laenge + start)]])
        return ton[start: start + laenge]


def _grob_kandidaten(master_env, teil_env, n):
    """Wie ``grob``, aber die n besten, mindestens 2 s auseinanderliegenden Lagen."""
    a, b = _merkmal(master_env), _merkmal(teil_env)
    c = signal.correlate(a, b, mode="full", method="fft")
    ueberlapp = signal.correlate(np.ones_like(a), np.ones_like(b), mode="full", method="fft")
    mindest = min(len(b), len(a)) * 0.3
    c = np.where(ueberlapp > mindest, c / np.maximum(ueberlapp, 1), -np.inf)
    endlich = c[np.isfinite(c)]
    streu = endlich.std() if len(endlich) else 1.0
    gipfel = []
    rest = c.copy()
    for _ in range(n + 1):
        i = int(np.argmax(rest))
        if not np.isfinite(rest[i]):
            break
        gipfel.append((i, rest[i]))
        rest[max(0, i - 200): i + 200] = -np.inf
    aus = []
    for j, (i, wert) in enumerate(gipfel[:n]):
        naechster = gipfel[j + 1][1] if j + 1 < len(gipfel) else 0.0
        aus.append((i - (len(b) - 1), float((wert - naechster) / (streu + 1e-9))))
    return aus


def _auswerten(master, ton, lag_env, guete):
    feine = fein(master.ton, ton, lag_env * BLOCK)
    ausreisser = 0
    unsicher = float("nan")
    if feine:
        lags = np.array([l for _, l in feine], dtype=float)
        pos = np.array([s for s, _ in feine], dtype=float)

        def rest(lg, ps):
            # gleichmäßige Drift ist kein Messfehler: Abweichung von der Driftgeraden.
            # Theil-Sen (Median der paarweisen Steigungen) – ein Ausreißer kippt sie nicht.
            if len(lg) >= 3:
                i, j = np.triu_indices(len(lg), 1)
                st = float(np.median((lg[j] - lg[i]) / (ps[j] - ps[i])))
                ac = float(np.median(lg - st * ps))
                return lg - (st * ps + ac), st
            return lg - np.median(lg), 0.0
        r, steigung = rest(lags, pos)
        # Ausreißer (ein Fenster auf Applaus/Stille zeigt woanders hin) verwerfen,
        # statt die ganze Messung daran scheitern zu lassen
        mad = float(np.median(np.abs(r - np.median(r))))
        grenze = max(5 * 1.4826 * mad, 0.025 * RATE)      # erst ab 25 ms ist ein Fenster ein Ausreißer
        gut = np.abs(r - np.median(r)) <= grenze
        if 2 <= gut.sum() < len(lags):
            ausreisser = int(len(lags) - gut.sum())
            lags, pos = lags[gut], pos[gut]
            r, steigung = rest(lags, pos)
        median = float(np.median(lags))
        drift = steigung * 1e6
        sigma = 1.4826 * float(np.median(np.abs(r - np.median(r)))) / RATE * 1000
        streuung = sigma if len(lags) >= 3 else float(np.max(np.abs(r))) / RATE * 1000
        unsicher = 1.2533 * streuung / np.sqrt(len(lags))
    else:
        median, streuung, drift = float(lag_env * BLOCK), float("nan"), 0.0
        lags = []
    t = median / RATE
    return SyncErgebnis(versatz=t, ton_versatz=t, guete=guete, streuung_ms=streuung,
                        drift_ppm=drift, fenster=len(lags), unsicher_ms=unsicher, ausreisser=ausreisser)


def kandidaten(master: MasterTon, ton, n=3):
    """Bis zu n mögliche Lagen eines Tons im Master, beste zuerst. ``versatz``
    ist die Master-Zeit der ersten Probe."""
    if ton is None or len(ton) < RATE:
        return []
    return [_auswerten(master, ton, lag, g) for lag, g in _grob_kandidaten(master.env, huellkurve(ton), n)]


def teil_synchronisieren(master: MasterTon, pfad, info: medien.MedienInfo | None = None,
                         ton=None) -> SyncErgebnis:
    """Ganze Datei (ab dem ersten Videobild) gegen den Master – beste Lage."""
    info = info or medien.untersuchen(pfad)
    if not info.hat_audio:
        raise ValueError(f"{pfad}: keine Tonspur – nur manueller Sync möglich")
    if ton is None:
        ton = medien.ton_laden(pfad, RATE)
    lag_env, guete = grob(master.env, huellkurve(ton))
    e = _auswerten(master, ton, lag_env, guete)
    e.versatz = e.ton_versatz + ((info.video_start or 0.0) - (info.audio_start or 0.0))
    return e


def verlaesslich(e: SyncErgebnis, fps):
    """Eindeutiger Treffer, mehrere Feinfenster, und die Lage selbst ist auf ein
    halbes Bild genau (Fehler des Medians – nicht die Streuung einzelner Fenster,
    die bei Saalton 10–20 ms beträgt, ohne dass die Lage ungenau wäre)."""
    genau = e.unsicher_ms if e.unsicher_ms == e.unsicher_ms else e.streuung_ms     # nan → alte Messung
    return e.guete >= 3.0 and e.fenster >= 2 and genau <= 500 / fps


def master_noetig(projekt):
    """Muss die verschmolzene Pultton-Datei (neu) geschrieben werden?"""
    return projekt.master_veraltet and any(t.versatz is not None for t in projekt.master.teile)


def vorschlaege(projekt, teile, meldung=print, fortschritt=None, master=None, lager=None):
    """Kandidaten für Kamerateile im Korb: {id(teil): [SyncErgebnis …]}.
    Schreibt vorher den Pultton, falls er veraltet ist. ``master``/``lager``:
    schon dekodierter Pultton bzw. Kameraton (Schritt für Schritt – spart das
    erneute Dekodieren; der Aufrufer sorgt dafür, dass der Pultton passt)."""
    if master is None:
        if master_noetig(projekt):
            master_schreiben(projekt, meldung)
        meldung(f"Pultton dekodieren: {Path(projekt.master.datei).name}")
        master = MasterTon(projekt.datei(projekt.master.datei))
        _huellkurve_speichern(projekt, master.env)
    lager = lager or TonLager(projekt)
    fps = float(projekt.fps)
    aus = {}
    for n, t in enumerate(teile):
        fenster = projekt.suchfenster(t) if hasattr(t, "frames") else None
        if hasattr(t, "frames") and fenster is None:
            for a_, b_ in projekt.reihenfolge_fehler(projekt.spur_von(t)):
                meldung(f"  ⚠ Reihenfolge: {b_.name} liegt vor {a_.name}, wurde aber danach aufgenommen – "
                        "einer von beiden liegt falsch (Fenster deshalb nicht genutzt)")
        if fenster is None:
            meldung(f"  suche Platz für {t.name} …")
            aus[id(t)] = kandidaten(master, lager.ton(t))
        else:
            lo, hi, anschluss = fenster
            von = "Anfang" if lo is None else f"{lo / fps:.1f} s"
            bis = "Ende" if hi is None else f"{(hi + t.frames) / fps:.1f} s"
            meldung(f"  suche Platz für {t.name} zwischen den Nachbarn ({von} … {bis}) …")
            aus[id(t)] = _im_fenster(master, lager.ton(t), lo, hi, anschluss, t.frames, fps)
        for e in aus[id(t)]:
            e.bezug = projekt.verschoben
        if fortschritt:
            fortschritt((n + 1) / len(teile))
    return aus


class _Ausschnitt:
    """Teil des Pulttons für die Suche in einem Fenster (gleiche Felder wie MasterTon)."""

    def __init__(self, master, a, b):
        self.ton = master.ton[a:b]
        self.env = master.env[a // BLOCK: b // BLOCK]


def _im_fenster(master, ton, lo, hi, anschluss, frames, fps):
    """Kandidaten nur im erlaubten Fenster (Start zwischen lo und hi, Frames,
    je None = offen) – kleiner Suchraum, weniger Verwechslungen. Dazu die
    nahtlosen Anschluss-Lagen als eigene Vorschläge, falls der Ton dort nichts findet."""
    rand = 2.0
    a_s = max(0.0, (lo / fps - rand) if lo is not None else 0.0)
    b_s = min(len(master.ton) / RATE, ((hi + frames) / fps + rand) if hi is not None else len(master.ton) / RATE)
    a = int(a_s * RATE) // BLOCK * BLOCK
    b = int(b_s * RATE)
    aus = []
    if ton is not None and b - a > RATE:
        for e in kandidaten(_Ausschnitt(master, a, b), ton):
            e.versatz += a / RATE
            e.ton_versatz += a / RATE
            if (lo is None or e.versatz >= lo / fps - 0.5) and (hi is None or e.versatz <= hi / fps + 0.5):
                aus.append(e)
    sicher = any(verlaesslich(e, fps) for e in aus)
    naht = []
    for f in anschluss:
        if not any(abs(e.versatz * fps - f) < 2 for e in aus):
            e = SyncErgebnis(versatz=f / fps, ton_versatz=f / fps, guete=0.0, streuung_ms=float("nan"),
                             drift_ppm=0.0, fenster=0)
            e.anschluss = True
            naht.append(e)
    # Findet der Ton im Fenster nichts Verlässliches, ist der nahtlose Anschluss der beste Vorschlag
    return aus + naht if sicher else naht + aus


def master_vorschlaege(projekt, teile, meldung=print):
    """Lage von Pultton-Teilen im Korb über platzierte Kameras, die über sie
    laufen (sonst über BWF-Zeitstempel). {id(teil): [SyncErgebnis …]}."""
    fps = float(projekt.fps)
    lager = TonLager(projekt)
    kams = [t for k in projekt.kameras for t in k.teile if t.versatz is not None]
    platziert = [t for t in projekt.master.teile if t.versatz is not None]
    aus = {}
    for mt in teile:
        meldung(f"  suche Platz für Pultton {Path(mt.datei).name} …")
        ton = MasterTon(projekt.datei(mt.datei))
        schaetzungen, belege = [], []
        for kt in kams:
            k_ton = lager.ton(kt)
            if k_ton is None:
                continue
            e = next(iter(kandidaten(ton, k_ton, 1)), None)
            if e and verlaesslich(e, fps):
                # Kamera beginnt bei kt.versatz (Master) und bei e.versatz (in diesem Teil, ohne Tempo-Angleich)
                schaetzungen.append(kt.versatz - e.versatz / projekt.master.tempo)
                belege.append(e)
        if schaetzungen:
            werte = np.array(schaetzungen)
            beste = max(belege, key=lambda e: e.guete)
            aus[id(mt)] = [SyncErgebnis(versatz=float(np.median(werte)), ton_versatz=float(np.median(werte)),
                                        guete=beste.guete, streuung_ms=float(np.ptp(werte)) * 1000,
                                        drift_ppm=0.0, fenster=len(werte), bezug=projekt.verschoben)]
            continue
        z = medien.zeitstempel(projekt.datei(mt.datei))
        bezug = next(((p, medien.zeitstempel(projekt.datei(p.datei))) for p in platziert), (None, None))
        if z is not None and bezug[1] is not None:
            v = bezug[0].versatz + z - bezug[1]
            aus[id(mt)] = [SyncErgebnis(versatz=v, ton_versatz=v, guete=0.0, streuung_ms=float("nan"),
                                        drift_ppm=0.0, fenster=0, bezug=projekt.verschoben)]
            aus[id(mt)][0].zeitstempel = True
        else:
            aus[id(mt)] = []
    return aus


def master_schreiben(projekt, meldung=print):
    """Platzierte Pultton-Teile zu einer WAV verschmelzen: vorn und in Lücken
    Stille, bei Überlappung gilt der frühere Teil. Probengenau."""
    m = projekt.master
    if projekt.master_einfach():
        projekt.master_aktualisieren()
        return
    teile = sorted((t for t in m.teile if t.versatz is not None), key=lambda t: t.versatz)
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
        laenge = int(round(t.dauer / m.tempo * rate))
        vorn = int(round(t.beginn / m.tempo * rate))       # gekürzter/geteilter Teil: erst ab ``beginn``
        if weg >= laenge:
            continue
        eingaben += ["-i", str(projekt.datei(t.datei))]
        # Tempo-Angleich (Uhr des Pultrekorders): schneller/langsamer abspielen, Tonhöhe minimal mit
        tempo = f"asetrate={t.abtastrate * m.tempo:.6f}," if m.tempo != 1.0 else ""
        graph.append(f"[{len(eingaben) // 2 - 1}:a:0]{tempo}aresample={rate},"
                     f"aformat=sample_fmts=s32:channel_layouts=stereo,"
                     f"atrim=start_sample={vorn + weg}:end_sample={vorn + laenge},asetpts=N/SR/TB[t{n}]")
        namen.append(f"[t{n}]")
        pos = start + laenge
    graph.append(f"{''.join(namen)}concat=n={len(namen)}:v=0:a=1[aus]")
    tmp = ziel.with_suffix(".tmp.wav")
    meldung(f"Pultton schreiben → {ziel.relative_to(projekt.basis)}")
    subprocess.run([medien.FFMPEG, "-v", "error", "-nostdin", "-y", *eingaben, "-filter_complex", ";".join(graph),
                    "-map", "[aus]", "-c:a", "pcm_s24le", "-rf64", "auto", str(tmp)], check=True)
    tmp.replace(ziel)
    info = medien.untersuchen(ziel)
    m.datei = str(ziel.relative_to(projekt.basis))
    m.dauer, m.abtastrate, m.dateigroesse = info.dauer, info.abtastrate, info.dateigroesse
    m.geschrieben = projekt.master_stand()
    (cache_ordner(projekt) / "master_huellkurve.npy").unlink(missing_ok=True)


def folgeteile_buendig(projekt, meldung=print):
    """Gesplittete Aufnahmen: Schließt ein Teil bis auf ein Bild an den
    vorigen derselben Kamera an, wird er bündig gesetzt."""
    fps = projekt.fps
    for k in projekt.kameras:
        teile = sorted((t for t in k.teile if t.versatz is not None), key=lambda t: t.versatz)
        for a, b in zip(teile, teile[1:]):
            ende = a.versatz_frames(fps) + a.frames
            if b.versatz_frames(fps) != ende and abs(b.versatz_frames(fps) - ende) <= 1:
                b.versatz = float(a.versatz + a.frames / fps)
                b.sync = {**(b.sync or {}), "folgeteil": True}
                meldung(f"  {k.name}: {b.name} schließt bündig an {a.name} an")


def projekt_synchronisieren(projekt, nur_fehlende=True, meldung=print):
    """Für ``ks sync``: alles im Korb so weit wie möglich automatisch
    platzieren – je Clip der beste verlässliche Vorschlag auf einem freien
    Platz. Kamera- und Pultton-Teile im Wechsel, bis sich nichts mehr tut.
    Gibt [(kamera, teil, SyncErgebnis)] der platzierten Kamerateile zurück."""
    fps = float(projekt.fps)
    if not nur_fehlende:
        for k in projekt.kameras:
            for t in k.teile:
                t.versatz = None
    ergebnisse = []
    while True:
        bewegt = False
        kam_korb = [(k, t) for k, t in projekt.im_korb() if k is not None]
        if kam_korb:
            vs = vorschlaege(projekt, [t for _, t in kam_korb], meldung)
            for k, t in kam_korb:
                e = next((e for e in vs[id(t)] if verlaesslich(e, fps)
                          and projekt.platz_frei(t, round(e.lage(projekt) * fps))), None)
                if e is None:
                    meldung(f"  ⚠ {k.name}: {t.name} – kein sicherer freier Platz gefunden")
                    continue
                projekt.platzieren(t, e.lage(projekt), {**e.als_dict(), "methode": "auto"})
                ergebnisse.append((k, t, e))
                bewegt = True
                meldung(f"    {k.name}: {t.name} bei {t.versatz:+.4f} s, Güte {e.guete:.1f}, "
                        f"Streuung {e.streuung_ms:.2f} ms")
        pult_korb = [t for k, t in projekt.im_korb() if k is None]
        if pult_korb:
            vs = master_vorschlaege(projekt, pult_korb, meldung)
            for t in pult_korb:
                e = next((e for e in vs[id(t)] if projekt.platz_frei(t, round(e.lage(projekt) * fps))), None)
                if e is None:
                    continue
                projekt.platzieren(t, e.lage(projekt), {"methode": "zeitstempel" if getattr(e, "zeitstempel", False)
                                                  else "kamera", "streuung_ms": round(e.streuung_ms, 3)})
                bewegt = True
                meldung(f"  Pultton {Path(t.datei).name} bei {t.versatz:.3f} s")
        if not bewegt:
            break
    if master_noetig(projekt):
        master_schreiben(projekt, meldung)
    for t in [t for k, t in projekt.im_korb()]:
        meldung(f"  ⚠ noch im Korb: {t.name if hasattr(t, 'name') else Path(t.datei).name}")
    return ergebnisse


def cache_ordner(projekt):
    ordner = projekt.basis / (projekt.pfad.stem + ".cache")
    ordner.mkdir(exist_ok=True)
    return ordner


def _huellkurve_speichern(projekt, env):
    np.save(cache_ordner(projekt) / "master_huellkurve.npy", env)


@dataclass
class DriftZeile:
    kamera: str
    teil: str
    minuten: float
    ppm: float | None          # Steigung des Versatzes; None = nicht messbar
    rest_ms: float | None      # Abweichung der Fenster von der Geraden
    fenster: int


def drift_messen(projekt, meldung=print, fortschritt=None):
    """Drift jedes platzierten Kameraclips gegen den Pultton: wie stark der
    Versatz über die Länge wandert. Gibt (Zeilen, gemeinsame ppm oder None,
    Spannweite ppm) zurück. Liest nur."""
    from . import analyse
    fps = float(projekt.fps)
    if master_noetig(projekt):
        master_schreiben(projekt, meldung)
    meldung("Pultton dekodieren …")
    master = MasterTon(projekt.datei(projekt.master.datei))
    lager = TonLager(projekt)
    teile = [(k, t) for k in projekt.kameras for t in k.teile if t.versatz is not None]
    zeilen = []
    for n, (k, t) in enumerate(teile):
        meldung(f"  {k.name}: {t.name} …")
        ton = lager.ton(t)
        punkte = []
        if ton is not None:
            for sek, v in analyse.tonverlauf(master, ton, fps):
                if v is None:
                    continue
                s = int(sek * RATE)
                stueck = ton[s: s + int(analyse.FENSTER_S * RATE)]
                feine = fein(master.ton, stueck, int(round((v + sek) * RATE)))
                if feine:                                     # genauer als die 10-ms-Hüllkurve
                    v = float(np.median([l for _, l in feine])) / RATE - sek
                punkte.append((sek, v))
        ppm = rest = None
        if len(punkte) >= 5:
            # nur das längste Stück ohne Sprung (Takes) auswerten
            stuecke, aktuell = [], [punkte[0]]
            for a, b in zip(punkte, punkte[1:]):
                if abs(b[1] - a[1]) > analyse.SPRUNG_S:
                    stuecke.append(aktuell)
                    aktuell = []
                aktuell.append(b)
            stuecke.append(aktuell)
            laengstes = max(stuecke, key=len)
            if len(laengstes) >= 5:
                x = np.array([p[0] for p in laengstes])
                y = np.array([p[1] for p in laengstes])
                steigung, achse = np.polyfit(x, y, 1)
                ppm = float(steigung * 1e6)
                rest = float(np.std(y - (steigung * x + achse)) * 1000)
        zeilen.append(DriftZeile(k.name, t.name, t.frames / fps / 60, ppm, rest, len(punkte)))
        if fortschritt:
            fortschritt((n + 1) / len(teile))
    werte = [z.ppm for z in zeilen if z.ppm is not None and z.minuten >= 2]
    if not werte:
        return zeilen, None, None
    return zeilen, float(np.median(werte)), float(max(werte) - min(werte))


def tempo_angleichen(projekt, drift, meldung=print):
    """Pultton um ``drift`` angleichen, neu schreiben und automatisch
    platzierte Kameraclips nahe ihrer Lage neu einmessen (ihr bisheriger
    Versatz war ein Mittelwert über den driftenden Verlauf). Von Hand
    ausgerichtete Clips werden nur mitskaliert. Gibt Meldungszeilen zurück."""
    fps = float(projekt.fps)
    projekt.tempo_angleichen(drift)
    master_schreiben(projekt, meldung)
    master = MasterTon(projekt.datei(projekt.master.datei))
    _huellkurve_speichern(projekt, master.env)
    lager = TonLager(projekt)
    zeilen = [f"Pultton um {drift * 1e6:+.0f} ppm angeglichen (Tempo {projekt.master.tempo:.6f})"]
    for k in projekt.kameras:
        for t in k.teile:
            if t.versatz is None:
                continue
            if (t.sync or {}).get("methode") != "auto":
                zeilen.append(f"  {k.name}: {t.name} von Hand ausgerichtet – nur mitskaliert, bitte prüfen")
                continue
            e = neu_einmessen(master, lager.ton(t), t.versatz, fps, spanne=1.0)
            if e is None:
                zeilen.append(f"  {k.name}: {t.name} ließ sich nicht neu einmessen – mitskaliert, bitte prüfen")
                continue
            alt = t.versatz
            vorlaeufig = (t.sync or {}).get("vorlaeufig")
            t.versatz = e.versatz
            t.sync = {**e.als_dict(), "methode": "auto", **({"vorlaeufig": True} if vorlaeufig else {})}
            zeilen.append(f"  {k.name}: {t.name} neu eingemessen ({(e.versatz - alt) * 1000:+.0f} ms)"
                          + (" – weiterhin Vorschlag" if vorlaeufig else ""))
    for z in zeilen:
        meldung(z)
    return zeilen


def neu_einmessen(master, ton, versatz, fps, spanne=3.0):
    """Clip nahe seiner Lage (±``spanne`` s) per Ton neu einmessen: der
    verlässliche Treffer, der der jetzigen Lage am nächsten liegt, oder None."""
    kand = [e for e in kandidaten(master, ton, 5) if verlaesslich(e, fps) and abs(e.versatz - versatz) < spanne]
    return min(kand, key=lambda e: abs(e.versatz - versatz)) if kand else None


def teil_huellkurve(projekt, teil):
    """Hüllkurve (100 Hz) eines Kamera- oder Pultton-Teils, zwischengespeichert –
    für die Wellenform beim Ausrichten von Hand. None ohne Ton."""
    import hashlib
    # Pultton-Teile: immer die ganze Datei (gekürzt wird beim Zeichnen)
    beginn = getattr(teil, "beginn", 0) if hasattr(teil, "frames") else "ganz"
    schluessel = hashlib.sha1(f"{teil.datei}|{beginn}|{getattr(teil, 'frames', 0)}|"
                              f"{teil.dateigroesse}".encode()).hexdigest()[:16]
    pfad = cache_ordner(projekt) / f"clip_{schluessel}.npy"
    if pfad.exists():
        return np.load(pfad)
    if hasattr(teil, "frames"):
        ton = TonLager(projekt).ton(teil)
    else:
        ton = medien.ton_laden(projekt.datei(teil.datei), RATE)
    if ton is None:
        return None
    env = huellkurve(ton)
    np.save(pfad, env)
    return env


def huellkurve_laden(projekt):
    """Hüllkurve des Masters (100 Hz) für die Wellenform in der GUI."""
    pfad = cache_ordner(projekt) / "master_huellkurve.npy"
    if pfad.exists():
        return np.load(pfad)
    env = huellkurve(medien.ton_laden(projekt.datei(projekt.master.datei), RATE))
    np.save(pfad, env)
    return env
