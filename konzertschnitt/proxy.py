"""Vorschau: ein kleiner Proxy je Datei, zusammengesetzt erst beim Abspielen.

* Je Kameradatei wird **einmal** ein kleiner Proxy gerechnet (480×270, ein
  Schlüsselbild je Sekunde, ohne Ton). Bild i im Proxy ist Bild i der Datei –
  unabhängig davon, wo die Datei liegt. Platzieren, Verschieben und Teilen
  kosten deshalb keine Neuberechnung, und auch Clips im Korb haben schon einen.
* Zum Abspielen entsteht eine mpv-Schnittliste (EDL) mit parallelen Spuren:
  Pultton, dann je Kamera die Proxy-Stücke an ihren Lagen, Lücken schwarz.
  mpv setzt die Kameras live im quadratischen Raster zusammen (``lavfi``).
  In der Schnittvorschau enthält jede Spur nur die behaltenen Bereiche.

Zeit in der Schnittliste = Master-Zeit (bzw. Zeit im fertigen Video).
"""

import hashlib
import math
import subprocess
from pathlib import Path

from . import medien
from .sync import cache_ordner

KACHEL = (480, 270)
FUELLER_S = 60                  # Länge der Schwarz-/Stille-Dateien, aus denen Lücken gebaut werden


def raster(anzahl):
    return max(1, math.ceil(math.sqrt(anzahl)))


def kachel_position(index, anzahl):
    n = raster(anzahl)
    return index % n, index // n


# ---------- Clip-Proxies ----------

def _ordner(projekt):
    o = cache_ordner(projekt) / "clips"
    o.mkdir(exist_ok=True)
    return o


def clip_pfad(projekt, datei):
    pfad = projekt.datei(datei)
    groesse = pfad.stat().st_size if pfad.exists() else 0
    schluessel = hashlib.sha1(f"{pfad}|{groesse}|{projekt.fps}".encode()).hexdigest()[:16]
    return _ordner(projekt) / f"{pfad.stem[:40]}_{schluessel}.mp4"


def dateien(projekt):
    """Alle Kameradateien des Projekts (auch im Korb), jede einmal."""
    return list(dict.fromkeys(t.datei for k in projekt.kameras for t in k.teile))


def fehlende(projekt):
    return [d for d in dateien(projekt) if not clip_pfad(projekt, d).exists()]


def aktuell(projekt):
    return not fehlende(projekt)


def clip_erzeugen(projekt, datei, fortschritt=None):
    """Proxy einer Datei: feste Bildrate, Bild i ↔ Datei-Bild i."""
    ziel = clip_pfad(projekt, datei)
    fps = projekt.fps
    kb, kh = KACHEL
    tmp = ziel.with_suffix(".tmp.mp4")
    befehl = [medien.FFMPEG, "-v", "error", "-nostdin", "-y", "-i", str(projekt.datei(datei)), "-an", "-sn",
              "-vf", f"setpts=N/({float(fps)}*TB),scale={kb}:{kh}:force_original_aspect_ratio=decrease:"
                     f"flags=fast_bilinear,pad={kb}:{kh}:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
              "-r", str(fps), "-vsync", "passthrough", "-c:v", "libx264", "-preset", "veryfast",
              "-tune", "fastdecode", "-crf", "28", "-g", str(max(1, round(fps))), "-keyint_min",
              str(max(1, round(fps))), "-sc_threshold", "0", "-progress", "pipe:1", str(tmp)]
    dauer = medien.untersuchen(projekt.datei(datei)).dauer or 1.0
    proc = subprocess.Popen(befehl, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for zeile in proc.stdout:
        if zeile.startswith("out_time_us=") and fortschritt:
            try:
                fortschritt(min(1.0, int(zeile.split("=")[1]) / 1e6 / dauer))
            except ValueError:
                pass
    fehler = proc.stderr.read()
    if proc.wait():
        raise RuntimeError(f"ffmpeg: {fehler[-2000:]}")
    tmp.replace(ziel)
    return ziel


def alle_erzeugen(projekt, fortschritt=None, meldung=print):
    offen = fehlende(projekt)
    for n, d in enumerate(offen):
        meldung(f"Vorschau-Proxy {n + 1}/{len(offen)}: {Path(d).name}")
        clip_erzeugen(projekt, d, (lambda a, n=n: fortschritt((n + a) / len(offen))) if fortschritt else None)
    _fueller(projekt)
    return offen


def _fueller(projekt):
    """Schwarzes Video und Stille, aus denen Lücken zusammengesetzt werden."""
    o = _ordner(projekt)
    kb, kh = KACHEL
    fps = projekt.fps
    schwarz = o / f"schwarz_{fps.numerator}_{fps.denominator}.mp4"
    if not schwarz.exists():
        subprocess.run([medien.FFMPEG, "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
                        f"color=c=black:s={kb}x{kh}:r={fps}:d={FUELLER_S}", "-c:v", "libx264", "-preset",
                        "veryfast", "-crf", "40", "-g", str(max(1, round(fps))), "-pix_fmt", "yuv420p",
                        str(schwarz)], check=True)
    stille = o / "stille.wav"
    if not stille.exists():
        subprocess.run([medien.FFMPEG, "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
                        f"anullsrc=r=48000:cl=stereo:d={FUELLER_S}", "-t", str(FUELLER_S), str(stille)], check=True)
    return schwarz, stille


# ---------- Schnittliste ----------

def _eintrag(pfad, start, laenge):
    p = str(pfad)
    return f"%{len(p.encode())}%{p},{start:.6f},{laenge:.6f}"


def _luecke(fueller, sek):
    aus = []
    while sek > 1e-9:
        teil = min(sek, FUELLER_S)
        aus.append(_eintrag(fueller, 0.0, teil))
        sek -= teil
    return aus


def _kamera_spur(projekt, kamera, bereiche, schwarz, probe=()):
    """Einträge einer Kameraspur über die Bereiche [(von, bis)] in Frames.
    ``probe``: [(Teil, Start)] – Vorschläge, die probehalber mitspielen; wo sie
    einen platzierten Clip überlappen, gewinnt der platzierte."""
    fps = float(projekt.fps)
    # Clips ohne fertigen Proxy bleiben solange schwarz (er wird gerade erzeugt)
    clips = sorted(((t.versatz_frames(projekt.fps), 0, t) for t in kamera.teile
                    if t.versatz is not None and clip_pfad(projekt, t.datei).exists()), key=lambda x: x[0])
    belegt = [(v, v + t.frames) for v, _, t in clips]
    for t, v in probe:
        if not clip_pfad(projekt, t.datei).exists():
            continue
        # nur die freien Stücke des Vorschlags (als Teil-Clip mit passendem Anfang)
        stuecke = [(v, v + t.frames)]
        for a, b in belegt:
            stuecke = [x for s0, s1 in stuecke for x in ((s0, min(s1, a)), (max(s0, b), s1)) if x[1] > x[0]]
        for s0, s1 in stuecke:
            clips.append((s0, 1, _Stueck(t.datei, t.beginn + s0 - v, s1 - s0)))
    clips = [(v, t) for v, _, t in sorted(clips, key=lambda x: (x[0], x[1]))]
    aus = []
    for von, bis in bereiche:
        pos = von
        for v, t in clips:
            a, b = max(v, pos), min(v + t.frames, bis)
            if b <= a:
                continue
            if a > pos:
                aus += _luecke(schwarz, (a - pos) / fps)
            aus.append(_eintrag(clip_pfad(projekt, t.datei), (t.beginn + a - v) / fps, (b - a) / fps))
            pos = b
        if bis > pos:
            aus += _luecke(schwarz, (bis - pos) / fps)
    return aus


class _Stueck:
    """Ausschnitt eines Clips für die Schnittliste (nur datei/beginn/frames)."""

    def __init__(self, datei, beginn, frames):
        self.datei, self.beginn, self.frames = datei, beginn, frames


def _ton_spur(projekt, bereiche, stille):
    """Pultton über die Bereiche; wo er fehlt, Stille – damit nichts gegen das Bild verrutscht."""
    fps = float(projekt.fps)
    master = projekt.datei(projekt.master.datei)
    ende = projekt.master.dauer
    if not any(t.versatz is not None for t in projekt.master.teile):
        ende = 0.0                    # kein Pultton in der Zeitleiste → Stille statt altem Ton
    aus = []
    for von, bis in bereiche:
        a, b = von / fps, bis / fps
        if a < ende:
            aus.append(_eintrag(master, a, min(b, ende) - a))
        if b > max(a, ende):
            aus += _luecke(stille, b - max(a, ende))
    return aus


def schnittliste(projekt, bereiche=None, probe=None):
    """EDL-Datei und lavfi-Graph für mpv. ``bereiche`` (Frames) = nur diese
    Stücke hintereinander (Schnittvorschau), sonst die ganze Zeitachse.
    ``probe`` = {Kameraname: [(Teil, Start)]}: Vorschläge spielen probehalber mit."""
    schwarz, stille = _fueller(projekt)
    ganz = [(0, projekt.master_frames)]
    bereiche = bereiche or ganz
    zeilen = ["# mpv EDL v0", "!new_stream", *_ton_spur(projekt, bereiche, stille)]
    for k in projekt.kameras:
        zeilen += ["!new_stream", *_kamera_spur(projekt, k, bereiche, schwarz, (probe or {}).get(k.name, ()))]
    pfad = cache_ordner(projekt) / ("mosaik.edl" if bereiche == ganz else "vorschau.edl")
    pfad.write_text("\n".join(zeilen) + "\n")
    return pfad, lavfi(len(projekt.kameras))


def lavfi(anzahl):
    """Kameraspuren vid1…vidN im quadratischen Raster, Pultton aid1."""
    if anzahl == 1:
        return "[vid1]null[vo];[aid1]anull[ao]"
    n = raster(anzahl)
    kb, kh = KACHEL
    eingaenge = "".join(f"[vid{i + 1}]" for i in range(anzahl))
    layout = "|".join(f"{(i % n) * kb}_{(i // n) * kh}" for i in range(anzahl))
    if anzahl < n * n:                         # Raster auffüllen, damit die Größe immer n×n Kacheln ist
        return (f"{eingaenge}xstack=inputs={anzahl}:layout={layout}:fill=0x202020,"
                f"pad={n * kb}:{n * kh}:0:0:color=0x202020[vo];[aid1]anull[ao]")
    return f"{eingaenge}xstack=inputs={anzahl}:layout={layout}[vo];[aid1]anull[ao]"
