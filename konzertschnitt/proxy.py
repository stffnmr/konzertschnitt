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
    """Proxy einer Datei. Der Schlüssel nutzt den Pfad relativ zum Projekt –
    so bleibt der Cache gültig, wenn der Projektordner umzieht (andere
    Platte, anderer Rechner). Proxies mit altem Schlüssel (absoluter Pfad)
    werden einmal umbenannt statt neu gerechnet."""
    pfad = projekt.datei(datei)
    groesse = pfad.stat().st_size if pfad.exists() else 0
    try:
        name = pfad.relative_to(projekt.basis.resolve()).as_posix()
    except ValueError:
        name = str(pfad)                        # Datei außerhalb des Projektordners
    ordner = _ordner(projekt)
    ziel = ordner / f"{pfad.stem[:40]}_{_schluessel(name, groesse, projekt.fps)}.mp4"
    if not ziel.exists():
        alt = ordner / f"{pfad.stem[:40]}_{_schluessel(pfad, groesse, projekt.fps)}.mp4"
        if alt.exists():
            alt.rename(ziel)
    return ziel


def _schluessel(name, groesse, fps):
    return hashlib.sha1(f"{name}|{groesse}|{fps}".encode()).hexdigest()[:16]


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


def _kamera_spur(projekt, kamera, bereiche, schwarz):
    """Einträge einer Kameraspur über die Bereiche [(von, bis)] in Frames."""
    fps = float(projekt.fps)
    # Clips ohne fertigen Proxy bleiben solange schwarz (er wird gerade erzeugt)
    clips = sorted(((t.versatz_frames(projekt.fps), t) for t in kamera.teile
                    if t.versatz is not None and clip_pfad(projekt, t.datei).exists()), key=lambda x: x[0])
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


def schnittliste(projekt, bereiche=None):
    """EDL-Datei und lavfi-Graph für mpv. ``bereiche`` (Frames) = nur diese
    Stücke hintereinander (Schnittvorschau), sonst die ganze Zeitachse."""
    schwarz, stille = _fueller(projekt)
    ganz = [(0, projekt.master_frames)]
    bereiche = bereiche or ganz
    zeilen = ["# mpv EDL v0", "!new_stream", *_ton_spur(projekt, bereiche, stille)]
    for k in projekt.kameras:
        zeilen += ["!new_stream", *_kamera_spur(projekt, k, bereiche, schwarz)]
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
