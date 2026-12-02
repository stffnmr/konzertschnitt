"""Mosaik-Proxy: alle Kameras synchron in einem Raster plus Master-Ton.

Statt vier HD-Videos gleichzeitig zu dekodieren, spielt die GUI nur dieses
eine kleine Video ab. Zeit im Proxy = Master-Zeit. Das Raster ist immer
quadratisch (2×2 bis 4 Kameras, 3×3 bis 9), damit die Programmansicht eine
Kachel per Zoom/Verschieben bildfüllend zeigen kann.
"""

import hashlib
import json
import math
import subprocess

from . import medien
from .sync import cache_ordner

KACHEL = (480, 270)


def raster(anzahl):
    return max(1, math.ceil(math.sqrt(anzahl)))


def kachel_position(index, anzahl):
    n = raster(anzahl)
    return index % n, index // n


def _signatur(projekt):
    daten = [projekt.master.datei, projekt.master.dateigroesse, str(projekt.fps)] + [
        (k.name, t.datei, t.versatz_frames(projekt.fps), t.dateigroesse, t.beginn, t.frames)
        for k in projekt.kameras for t in k.teile]
    return hashlib.sha1(json.dumps(daten).encode()).hexdigest()


def mosaik_pfad(projekt):
    return cache_ordner(projekt) / "mosaik.mp4"


def aktuell(projekt):
    pfad = mosaik_pfad(projekt)
    sig = pfad.with_suffix(".json")
    return pfad.exists() and sig.exists() and json.loads(sig.read_text()).get("signatur") == _signatur(projekt)


def mosaik_erzeugen(projekt, neu=False, fortschritt=None, meldung=print):
    """Proxy rendern (dauert etwa so lange wie das Konzert, je nach Rechner).
    fortschritt(anteil 0..1) wird regelmäßig aufgerufen."""
    pfad = mosaik_pfad(projekt)
    if not neu and aktuell(projekt):
        return pfad
    fps = projekt.fps
    n = raster(len(projekt.kameras))
    kb, kh = KACHEL
    dauer = projekt.master_frames / fps
    eingaben = ["-i", str(projekt.datei(projekt.master.datei))]
    graph = [f"color=c=0x202020:s={kb * n}x{kh * n}:r={fps}:d={float(dauer):.3f}[b0]"]
    letzte = "b0"
    nr = 1
    for ki, k in enumerate(projekt.kameras):
        x, y = kachel_position(ki, len(projekt.kameras))
        for t in k.teile:
            if t.versatz is None:
                continue
            eingaben += ["-i", str(projekt.datei(t.datei))]
            v = t.versatz_frames(fps)
            erstes = t.beginn + max(0, -v)          # Teil-Clip: ab Bild ``beginn`` der Datei
            schnitt = f"trim=start_frame={erstes}:end_frame={t.beginn + t.frames}," \
                if erstes or t.beginn else ""
            start = max(v, 0) / fps
            graph.append(
                f"[{nr}:v]fps={fps},{schnitt}setpts=PTS-STARTPTS+{float(start):.6f}/TB,"
                f"scale={kb}:{kh}:flags=fast_bilinear,format=yuv420p[k{nr}]")
            graph.append(f"[{letzte}][k{nr}]overlay={x * kb}:{y * kh}:eof_action=pass:repeatlast=0[b{nr}]")
            letzte = f"b{nr}"
            nr += 1
    graph.append("[0:a:0]apad[ton]")                # Zeitachse kann länger sein als der Pultton
    befehl = [medien.FFMPEG, "-v", "error", "-nostdin", "-y", *eingaben,
              "-filter_complex", ";".join(graph), "-map", f"[{letzte}]", "-map", "[ton]",
              "-c:v", "libx264", "-preset", "veryfast", "-tune", "fastdecode", "-crf", "28",
              "-g", str(max(1, round(fps))), "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "128k", "-t", f"{float(dauer):.3f}",
              "-progress", "pipe:1", str(pfad.with_suffix(".tmp.mp4"))]
    meldung(f"Mosaik-Proxy wird erzeugt ({len(projekt.kameras)} Kameras, {float(dauer) / 60:.0f} min) …")
    proc = subprocess.Popen(befehl, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for zeile in proc.stdout:
        if zeile.startswith("out_time_us=") and fortschritt:
            try:
                fortschritt(min(1.0, int(zeile.split("=")[1]) / 1e6 / float(dauer)))
            except ValueError:
                pass
    fehler = proc.stderr.read()
    if proc.wait():
        raise RuntimeError(f"ffmpeg: {fehler[-2000:]}")
    pfad.with_suffix(".tmp.mp4").replace(pfad)
    pfad.with_suffix(".json").write_text(json.dumps({"signatur": _signatur(projekt)}))
    return pfad
