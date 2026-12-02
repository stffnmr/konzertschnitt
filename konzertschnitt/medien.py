"""Mediendateien untersuchen (ffprobe) und Audio dekodieren (ffmpeg).

Alle Zeitangaben in Sekunden. Wichtig für den Sync: Bei .ts/.MTS beginnen
die Zeitstempel nicht bei 0, und Audio und Video starten oft leicht versetzt.
Deshalb merken wir uns beide Startzeiten getrennt.
"""

import json
import shutil
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"


@dataclass
class MedienInfo:
    pfad: Path
    dauer: float                    # Sekunden (Container)
    fps: Fraction | None            # None bei reinen Tondateien
    breite: int = 0
    hoehe: int = 0
    frames: int = 0                 # Videobilder (geschätzt aus Dauer, wenn nötig)
    video_start: float | None = None
    audio_start: float | None = None
    abtastrate: int = 0
    kanaele: int = 0
    dateigroesse: int = 0

    @property
    def hat_video(self):
        return self.fps is not None

    @property
    def hat_audio(self):
        return self.audio_start is not None

    @property
    def audio_vorlauf(self):
        """Wie viele Sekunden der Ton vor dem ersten Videobild beginnt
        (negativ: Ton beginnt später)."""
        if self.video_start is None or self.audio_start is None:
            return 0.0
        return self.video_start - self.audio_start


def _zahl(wert, ersatz=None):
    try:
        return float(wert)
    except (TypeError, ValueError):
        return ersatz


def untersuchen(pfad, genau=False) -> MedienInfo:
    """genau=True zählt die Videobilder durch (liest die ganze Datei). Nötig,
    weil die aus der Dauer geschätzte Bildanzahl um ±1 daneben liegen kann."""
    pfad = Path(pfad)
    ergebnis = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", str(pfad)],
        capture_output=True, text=True, check=True)
    daten = json.loads(ergebnis.stdout)
    fmt = daten.get("format", {})
    info = MedienInfo(pfad=pfad, dauer=_zahl(fmt.get("duration"), 0.0), fps=None,
                      dateigroesse=int(fmt.get("size", 0) or 0))
    for s in daten.get("streams", []):
        art = s.get("codec_type")
        if art == "video" and info.fps is None and s.get("disposition", {}).get("attached_pic", 0) == 0:
            fps = Fraction(s.get("avg_frame_rate", "0/1"))
            if fps == 0:
                fps = Fraction(s.get("r_frame_rate", "0/1"))
            if fps == 0:
                continue
            info.fps = fps.limit_denominator(1001)
            info.breite = int(s.get("width", 0))
            info.hoehe = int(s.get("height", 0))
            info.video_start = _zahl(s.get("start_time"), 0.0)
            nb = s.get("nb_frames")
            dauer = _zahl(s.get("duration"), info.dauer)
            info.frames = int(nb) if nb and nb.isdigit() else int(round(dauer * float(info.fps)))
        elif art == "audio" and info.audio_start is None:
            info.audio_start = _zahl(s.get("start_time"), 0.0)
            info.abtastrate = int(s.get("sample_rate", 0))
            info.kanaele = int(s.get("channels", 0))
    if info.hat_video and genau:
        info.frames = frames_zaehlen(pfad)
    return info


def zeitstempel(pfad):
    """Aufnahmebeginn in Sekunden seit Mitternacht aus dem BWF-Zeitstempel
    (WAV von Rekordern/Pulten) oder None."""
    try:
        ergebnis = subprocess.run(
            [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(pfad)],
            capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError:
        return None
    daten = json.loads(ergebnis.stdout)
    tags = {k.lower(): v for k, v in daten.get("format", {}).get("tags", {}).items()}
    rate = next((int(s.get("sample_rate", 0)) for s in daten.get("streams", []) if s.get("codec_type") == "audio"), 0)
    wert = _zahl(tags.get("time_reference"))
    return wert / rate if wert and rate else None


def frames_zaehlen(pfad) -> int:
    """Exakte Bildanzahl durch Durchzählen der Pakete (langsam, aber sicher)."""
    ergebnis = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(pfad)],
        capture_output=True, text=True, check=True)
    return int(ergebnis.stdout.strip().split(",")[0])


def ton_laden(pfad, abtastrate=8000, beginn=None, dauer=None) -> np.ndarray:
    """Erste Tonspur als Mono-float32 dekodieren. Probe 0 entspricht dem
    Beginn der Tonspur (audio_start), nicht dem Containerstart."""
    befehl = [FFMPEG, "-v", "error", "-nostdin"]
    if beginn is not None:
        befehl += ["-ss", f"{beginn:.6f}"]
    if dauer is not None:
        befehl += ["-t", f"{dauer:.6f}"]
    befehl += ["-i", str(pfad), "-map", "0:a:0", "-vn", "-ac", "1",
               "-ar", str(abtastrate), "-f", "f32le", "-"]
    ergebnis = subprocess.run(befehl, capture_output=True, check=True)
    return np.frombuffer(ergebnis.stdout, dtype=np.float32)


# MPEG-TS (AVCHD, viele Camcorder) hat keinen Index. MLT/Kdenlive springt
# darin nicht bildgenau (nachgewiesen: Schnitt landet bis zu einer GOP zu
# spät). Solche Dateien werden deshalb verlustfrei nach MKV umverpackt.
UMVERPACKEN = {".ts", ".mts", ".m2ts", ".m2t", ".mpg", ".mpeg", ".vob"}


def braucht_umverpacken(pfad):
    return Path(pfad).suffix.lower() in UMVERPACKEN


def muxen(ziel, teile):
    """Eine oder mehrere Dateien einer durchgehenden Aufnahme (z. B. AVCHD
    00000.MTS, 00001.MTS …) verlustfrei zu einer Datei zusammenfügen bzw.
    umverpacken (Ziel am besten .mkv). Originale bleiben unverändert."""
    ziel = Path(ziel)
    if ziel.exists():
        raise FileExistsError(f"{ziel} existiert schon – wird nicht überschrieben")
    liste = ziel.with_suffix(ziel.suffix + ".liste.txt")
    liste.write_text("".join(
        "file '{}'\n".format(str(Path(t).resolve()).replace("'", "'\\''")) for t in teile))
    try:
        subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-f", "concat", "-safe", "0",
                        "-i", str(liste), "-map", "0", "-c", "copy", str(ziel)], check=True)
    finally:
        liste.unlink(missing_ok=True)
    return ziel
