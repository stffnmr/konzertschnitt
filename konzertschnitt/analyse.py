"""Material analysieren: Was liegt in einer Datei vor, was gehört zusammen?

Je Kameradatei drei unabhängige Hinweise:

* **Zeitstempel** – springen die Zeitstempel der Videopakete, wurde die
  Aufnahme angehalten (typisch bei .ts/.m2ts). Schnell und eindeutig.
* **Bildwechsel** – harte Schnitte im Bild (Szenenwechsel-Wert von ffmpeg).
  Rohes Kameramaterial hat keine Schnitte; ein harter Wechsel ist deshalb ein
  Kandidat für eine Take-Grenze – oder ein schneller Schwenk.
* **Ton gegen den Pultton** – abschnittsweise gemessener Versatz. Springt er,
  liegt sicher eine Take-Grenze dazwischen; läuft er durch, war der
  Bildwechsel kein Take. Der Tonverlauf zeigt auch, ob eine Datei dort
  weitergeht, wo die vorige derselben Kamera endet.

Ergebnis sind Berichte mit Vorschlägen; angewendet wird nichts. ``anwenden``
setzt nur die bestätigten Vorschläge um (zusammenfügen bzw. in Teil-Clips
teilen).
"""

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import medien, sync
from .projekt import Teil

SZENE = 0.35          # Schwelle für harte Bildwechsel (ffmpeg scene 0…1); Schwenks fängt die Tonprüfung ab
FENSTER_S = 45.0      # Tonverlauf: Fensterlänge (kürzer wird die Messung bei Saalton unsicher)
SCHRITT_S = 10.0      # Tonverlauf: Abstand der Fenster
SPRUNG_S = 0.12       # Versatz ändert sich um mehr → Take-Grenze
DRIFT_MAX = 5e-4      # so viel darf der Versatz je Sekunde wandern (Uhren-Drift), ohne als Sprung zu gelten
FANG_S = 6.0          # Tonsprung und Bildwechsel so nah → dieselbe Stelle


@dataclass
class Fund:
    frame: int                 # erstes Bild des neuen Takes (in der Datei, relativ zu ``beginn``)
    grund: str
    sicher: bool               # standardmäßig angekreuzt
    ungefaehr: bool = False    # Lage nur auf ein paar Sekunden genau – im Clip prüfen


@dataclass
class Bericht:
    kamera: object
    teil: Teil
    funde: list[Fund] = field(default_factory=list)
    anschluss: str = ""        # Text: schließt an die vorige Datei an
    zusammen: bool = False     # Vorschlag: mit der vorigen Datei zusammenfügen
    zusammenfassung: str = ""
    verlauf: list = field(default_factory=list)   # [(sek, versatz_s oder None)]
    hinweise: list[str] = field(default_factory=list)


# ---------- einzelne Prüfungen ----------

def zeitstempel_spruenge(pfad, fps):
    """Stellen, an denen die Video-Zeitstempel springen: [(frame, sprung_s)]."""
    erg = subprocess.run([medien.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "packet=pts_time,dts_time", "-of", "csv=p=0", str(pfad)],
                         capture_output=True, text=True, check=True)
    zeiten = []
    for zeile in erg.stdout.splitlines():
        teile = zeile.split(",")
        wert = teile[0] if teile and teile[0] not in ("", "N/A") else (teile[1] if len(teile) > 1 else "")
        try:
            zeiten.append(float(wert))
        except ValueError:
            continue
    return spruenge_finden(zeiten, fps)


def spruenge_finden(zeiten, fps):
    """Paketzeiten → Sprünge. B-Frames kommen ungeordnet, deshalb sortiert."""
    if len(zeiten) < 2:
        return []
    z = np.sort(np.array(zeiten))
    d = np.diff(z)
    bild = 1.0 / fps
    aus = []
    for i in np.nonzero((d > 3 * bild) | (d < -bild))[0]:
        aus.append((int(i + 1), float(d[i] - bild)))
    return aus


def bildwechsel(pfad, fps, fortschritt=None, dauer=None):
    """Harte Bildwechsel: [(frame, wert)]. Dekodiert die ganze Datei (klein skaliert)."""
    befehl = [medien.FFMPEG, "-v", "error", "-nostdin", "-progress", "pipe:2", "-i", str(pfad), "-an", "-sn",
              "-vf", f"scale=96:-2,select='gt(scene\\,{SZENE})',metadata=print:file=/dev/stdout",
              "-f", "null", "-"]
    proc = subprocess.Popen(befehl, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    aus, zeit = [], None
    import threading

    def fortschritt_lesen():
        for zeile in proc.stderr:
            if zeile.startswith("out_time_us=") and fortschritt and dauer:
                try:
                    fortschritt(min(1.0, int(zeile.split("=")[1]) / 1e6 / dauer))
                except ValueError:
                    pass
    leser = threading.Thread(target=fortschritt_lesen, daemon=True)
    leser.start()
    for zeile in proc.stdout:
        if zeile.startswith("frame:") and "pts_time:" in zeile:
            zeit = float(zeile.split("pts_time:")[1].split()[0])
        elif zeile.startswith("lavfi.scene_score=") and zeit is not None:
            aus.append((zeit, float(zeile.split("=")[1])))
            zeit = None
    proc.wait()
    leser.join(timeout=1)
    if not aus:
        return []
    start = medien.untersuchen(pfad).video_start or 0.0
    return [(int(round((t - start) * fps)), w) for t, w in aus]


def tonverlauf(master, ton, fps):
    """Versatz des Kameratons gegen den Pultton in Fenstern: [(sek, versatz_s oder None)].
    versatz = Master-Zeit des Dateianfangs (bezogen auf ``ton``), aus diesem Fenster gemessen."""
    r = sync.RATE
    w, schritt = int(FENSTER_S * r), int(SCHRITT_S * r)
    aus = []
    for s in range(0, max(1, len(ton) - w + 1), schritt):
        stueck = ton[s: s + w]
        if np.sqrt(np.mean(stueck ** 2)) < 1e-4:
            aus.append((s / r, None))
            continue
        lag, guete = sync.grob(master.env, sync.huellkurve(stueck))
        aus.append((s / r, lag / 100 - s / r if guete >= 3.0 else None))
    return aus


def laeufe(verlauf, streng=True):
    """Bestätigte Abschnitte des Tonverlaufs: aufeinanderfolgende gültige
    Fenster mit passendem Versatz (Drift erlaubt), die mindestens eine
    Fensterlänge auseinanderliegen. Einzelne Treffer sind bei Saalton oft
    falsch und zählen nicht."""
    gruppen = []
    for t, v in ((t, v) for t, v in verlauf if v is not None):
        if gruppen:
            t0, v0 = gruppen[-1][-1]
            if abs(v - v0) <= SPRUNG_S + DRIFT_MAX * (t - t0):
                gruppen[-1].append((t, v))
                continue
        gruppen.append([(t, v)])
    # bestätigt nur durch Fenster, die sich nicht überlappen – sonst „bestätigt“
    # ein Fehltreffer sich selbst im Nachbarfenster mit demselben Ton
    bestaetigt = [g for g in gruppen if g[-1][0] - g[0][0] >= (FENSTER_S if streng else 0.1)]
    # gleiche Lage, nur durch Ausreißer unterbrochen → zusammenfassen
    aus = []
    for g in bestaetigt:
        if aus and abs(g[0][1] - aus[-1][-1][1]) <= SPRUNG_S + DRIFT_MAX * (g[0][0] - aus[-1][-1][0]):
            aus[-1] += g
        else:
            aus.append(g)
    return aus


def tonspruenge(verlauf):
    """[(sek_von, sek_bis, sprung_s)] zwischen zwei bestätigten Abschnitten."""
    l = laeufe(verlauf)
    return [(a[-1][0] + FENSTER_S / 2, b[0][0] + FENSTER_S / 2, b[0][1] - a[-1][1]) for a, b in zip(l, l[1:])]


# ---------- Bericht ----------

def analysieren(projekt, teile, meldung=print, fortschritt=None):
    """Berichte für Kamerateile [(kamera, teil)]. Liest nur, ändert nichts."""
    fps = float(projekt.fps)
    master = None
    if projekt.master.datei and projekt.datei(projekt.master.datei).exists():
        meldung("Pultton dekodieren …")
        master = sync.MasterTon(projekt.datei(projekt.master.datei))
    lager = sync.TonLager(projekt)
    berichte = []
    for n, (k, t) in enumerate(teile):
        pfad = projekt.datei(t.datei)
        b = Bericht(kamera=k, teil=t)
        teilfort = (lambda a, n=n: fortschritt((n + a) / len(teile))) if fortschritt else None
        meldung(f"{k.name}: {t.name} – Zeitstempel …")
        ts = [(f - t.beginn, s) for f, s in zeitstempel_spruenge(pfad, fps) if t.beginn < f < t.beginn + t.frames]
        meldung(f"{k.name}: {t.name} – Bildwechsel suchen …")
        bw = [(f - t.beginn, w) for f, w in bildwechsel(pfad, fps, teilfort, t.dauer)
              if t.beginn < f < t.beginn + t.frames]
        spruenge = []
        ton = lager.ton(t)
        if master is not None and ton is not None:
            meldung(f"{k.name}: {t.name} – Ton gegen den Pultton …")
            b.verlauf = tonverlauf(master, ton, fps)
            spruenge = tonspruenge(b.verlauf)
        elif ton is None:
            b.hinweise.append("kein Ton – Takes nur am Bild erkennbar")

        genutzt = set()
        for f, s in ts:
            b.funde.append(Fund(f, f"Aufnahmepause: Zeitstempel springen um {s:.1f} s", True))
        for t0, t1, sprung in spruenge:
            mitte = (t0 + t1) / 2
            nah = [(w, f) for f, w in bw if t0 - FANG_S <= f / fps <= t1 + FANG_S]
            if nah:
                _, f = max(nah)                     # der deutlichste Bildwechsel in der Nähe
                genutzt.add(f)
                b.funde.append(Fund(f, f"Ton springt um {sprung:+.2f} s, harter Bildwechsel", True))
            else:
                b.funde.append(Fund(int(round(mitte * fps)), f"Ton springt um {sprung:+.2f} s "
                                    f"(Stelle nur ungefähr – im Clip prüfen)", True, ungefaehr=True))
        ruhig = 0
        for f, w in bw:
            if f in genutzt or any(abs(f - x.frame) < fps for x in b.funde):
                continue
            if _ton_laeuft_durch(b.verlauf, f / fps):
                ruhig += 1
                continue
            b.funde.append(Fund(f, f"harter Bildwechsel (Wert {w:.2f}), Ton hier nicht prüfbar", False))
        if ruhig:
            b.hinweise.append(f"{ruhig} Bildwechsel ohne Tonsprung (vermutlich Schwenks) – ignoriert")
        b.funde.sort(key=lambda x: x.frame)
        sicher = sum(x.sicher for x in b.funde)
        b.zusammenfassung = (f"enthält vermutlich {sicher + 1} Takes" if sicher
                             else "durchgehende Aufnahme" + (" (unsichere Stellen ansehen)" if b.funde else ""))
        berichte.append(b)
        if fortschritt:
            fortschritt((n + 1) / len(teile))
    _anschluesse(projekt, berichte, fps)
    return berichte


def _ton_laeuft_durch(verlauf, sek):
    """Liegt die Stelle mitten in einem bestätigten Abschnitt (Ton läuft durch)?"""
    return any(g[0][0] + FENSTER_S / 2 <= sek <= g[-1][0] + FENSTER_S / 2 for g in laeufe(verlauf))


def _anschluesse(projekt, berichte, fps):
    """Folgen zwei Dateien derselben Kamera lückenlos aufeinander?"""
    for vor, b in zip(berichte, berichte[1:]):
        if vor.kamera is not b.kamera or vor.teil.beginn or b.teil.beginn:
            continue
        a, c = vor.teil, b.teil
        ia, ic = medien.untersuchen(projekt.datei(a.quelle or a.datei)), medien.untersuchen(projekt.datei(c.quelle or c.datei))
        if (ia.breite, ia.hoehe, ia.fps) != (ic.breite, ic.hoehe, ic.fps):
            continue
        ende_a = (ia.video_start or 0.0) + a.frames / fps
        if abs((ic.video_start or 0.0) - ende_a) < 0.1 and ic.video_start:
            b.anschluss = f"schließt lückenlos an {a.name} an (Zeitstempel)"
            b.zusammen = True
            continue
        # für den Anschluss-Hinweis reichen zur Not auch überlappende Fenster (kurze Dateien)
        la = laeufe(vor.verlauf) or laeufe(vor.verlauf, streng=False)
        lc = laeufe(b.verlauf) or laeufe(b.verlauf, streng=False)
        va = [v for _, v in la[-1]] if la else []
        vc = [v for _, v in lc[0]] if lc else []
        if va and vc:
            # Master-Zeit des Dateiendes von A gegen Master-Zeit des Anfangs von C
            luecke = vc[0] - (va[-1] + a.frames / fps)
            if abs(luecke) <= 2 / fps:
                b.anschluss = f"schließt lückenlos an {a.name} an (Ton läuft weiter)"
                b.zusammen = True
            elif 0 < luecke < 600:
                b.anschluss = f"folgt {luecke:.1f} s nach {a.name} (Pause)"
        if a.versatz is not None and c.versatz is not None and not b.anschluss:
            d = round(c.versatz * fps) - (round(a.versatz * fps) + a.frames)
            if abs(d) <= 1:
                b.anschluss = f"liegt bündig hinter {a.name}"
                b.zusammen = True


# ---------- Anwenden ----------

def zusammenfuegen(projekt, kamera, teile, meldung=print):
    """Dateien einer durchgehenden Aufnahme verlustfrei zu einer verbinden
    (Arbeitsdateien/…mkv). Liegt die erste schon, bleibt die Lage."""
    basis = projekt.basis
    erste = teile[0]
    ziel = basis / "Arbeitsdateien" / f"{kamera.name}_{Path(erste.quelle or erste.datei).stem}+{len(teile) - 1}.mkv"
    ziel.parent.mkdir(exist_ok=True)
    if ziel.exists():
        ziel.unlink()                               # eigene Arbeitsdatei, kein Original
    meldung(f"Zusammenfügen: {', '.join(t.name for t in teile)} → {ziel.name}")
    medien.muxen(ziel, [projekt.datei(t.datei) for t in teile])
    info = medien.untersuchen(ziel, genau=True)
    neu = Teil(datei=str(ziel.relative_to(basis)), frames=info.frames, dauer=info.dauer,
               video_start=info.video_start or 0.0, audio_start=info.audio_start,
               dateigroesse=info.dateigroesse, quelle=erste.quelle or erste.datei, gesamt=info.frames,
               versatz=erste.versatz, sync={**(erste.sync or {}), "zusammengefuegt": [t.name for t in teile]})
    i = next(i for i, t in enumerate(kamera.teile) if t is erste)
    kamera.teile = [t for t in kamera.teile if not any(t is x for x in teile)]
    kamera.teile.insert(i, neu)
    return neu


def teilen(projekt, kamera, teil, schnitte):
    """Teil an den Bildern ``schnitte`` (relativ zum Teil) in Teil-Clips zerlegen.
    Lag er schon, behalten die Stücke ihre bisherige Lage."""
    fps = float(projekt.fps)
    grenzen = [0] + sorted(s for s in set(schnitte) if 0 < s < teil.frames) + [teil.frames]
    stuecke = []
    for n, (a, b) in enumerate(zip(grenzen, grenzen[1:]), 1):
        stuecke.append(Teil(datei=teil.datei, frames=b - a, dauer=(b - a) / fps, video_start=teil.video_start,
                            audio_start=teil.audio_start, dateigroesse=teil.dateigroesse, quelle=teil.quelle,
                            beginn=teil.beginn + a, gesamt=teil.gesamt or (teil.beginn + teil.frames
                                                                           if not teil.beginn else 0),
                            versatz=None if teil.versatz is None else teil.versatz + a / fps,
                            sync={**(teil.sync or {}), "abschnitt": f"{n}/{len(grenzen) - 1}"}))
    i = next(i for i, t in enumerate(kamera.teile) if t is teil)
    kamera.teile[i:i + 1] = stuecke
    return stuecke
