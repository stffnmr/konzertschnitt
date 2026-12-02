"""Export als .kdenlive (MLT-XML, Dokumentformat 1.04) und Rendern mit melt.

Format 1.04 statt des aktuellen 1.1: Es ist einfacher (keine Sequenzen) und
Kdenlive 25.x lädt es nachweislich – Kdenlives eigene Testsuite enthält
1.04-Projekte, die beim Öffnen automatisch hochgestuft werden.

Aufbau der Zeitleiste (von unten nach oben):

* A1/A2 „Master A/B“ – Mischpult-Ton schachbrettartig, damit sich an jeder
  Auslassung die beiden Seiten überlappen und überblendet werden können
  (fadeout/fadein-Effekte, in Kdenlive editierbar).
* Kameraton je Kamera (stumm, solange im Projekt nicht eingeschaltet).
* V1…Vn je Kamera eine Spur mit genau den Abschnitten, in denen sie oben liegt.

Bildschnitte sind immer hart. Schwarzblenden werden als
fade_from_black/fade_to_black-Effekte auf die betroffenen Clips gelegt.
"""

import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

from . import medien
from .projekt import _naechster_teilbeginn

KDENLIVE_FLATPAK = "org.kde.kdenlive"

STANDARD_PROFILE = {
    (1920, 1080, Fraction(25)): "atsc_1080p_25",
    (1920, 1080, Fraction(50)): "atsc_1080p_50",
    (1920, 1080, Fraction(30000, 1001)): "atsc_1080p_2997",
    (1920, 1080, Fraction(60000, 1001)): "atsc_1080p_5994",
    (3840, 2160, Fraction(25)): "uhd_2160p_25",
    (3840, 2160, Fraction(50)): "uhd_2160p_50",
    (1280, 720, Fraction(25)): "hdv_720_25p",
    (1280, 720, Fraction(50)): "hdv_720_50p",
}


def _eig(eltern, name, wert):
    e = ET.SubElement(eltern, "property", name=name)
    e.text = str(wert)
    return e


class _Dokument:
    def __init__(self, projekt):
        self.p = projekt
        self.root = ET.Element("mlt", LC_NUMERIC="C", producer="main_bin", version="7.9.0",
                               root=str(projekt.basis))
        fps = projekt.fps
        ET.SubElement(self.root, "profile", description=f"{projekt.hoehe}p {float(fps):g} fps",
                      width=str(projekt.breite), height=str(projekt.hoehe), progressive="1",
                      sample_aspect_num="1", sample_aspect_den="1",
                      display_aspect_num=str(projekt.breite), display_aspect_den=str(projekt.hoehe),
                      frame_rate_num=str(fps.numerator), frame_rate_den=str(fps.denominator),
                      colorspace="709")
        self.zaehler = {}
        self.bin = []            # (producer-id, länge)
        self.quellen = {}        # datei → (kdenlive-id, bin-id, video-id, audio-id, länge)
        self.naechste_kid = 2

    def id(self, praefix):
        n = self.zaehler.get(praefix, 0)
        self.zaehler[praefix] = n + 1
        return f"{praefix}{n}"

    def quelle(self, datei, name):
        """Bin-Clip und Zeitleisten-Producer für eine Datei (einmal je Datei)."""
        if datei in self.quellen:
            return self.quellen[datei]
        pfad = self.p.datei(datei)
        info = medien.untersuchen(pfad)
        laenge = info.frames if info.hat_video else int(info.dauer * self.p.fps) + 1
        kid = self.naechste_kid
        self.naechste_kid += 1
        ids = []
        for art in ("bin", "video", "audio"):
            if art == "video" and not info.hat_video:
                ids.append(None)
                continue
            if art == "audio" and not info.hat_audio:
                ids.append(None)
                continue
            pid = self.id("producer")
            prod = ET.SubElement(self.root, "producer", id=pid, **{"in": "0", "out": str(laenge - 1)})
            _eig(prod, "length", laenge)
            _eig(prod, "eof", "pause")
            _eig(prod, "resource", str(pfad))
            _eig(prod, "mlt_service", "avformat-novalidate")
            _eig(prod, "audio_index", 1 if info.hat_video and info.hat_audio else 0 if info.hat_audio else -1)
            _eig(prod, "video_index", 0 if info.hat_video else -1)
            _eig(prod, "seekable", 1)
            _eig(prod, "mute_on_pause", 0)
            _eig(prod, "kdenlive:clipname", name)
            _eig(prod, "kdenlive:folderid", -1)
            _eig(prod, "kdenlive:id", kid)
            _eig(prod, "kdenlive:clip_type", 0 if info.hat_video and info.hat_audio else (1 if info.hat_audio else 2))
            _eig(prod, "kdenlive:file_size", info.dateigroesse)
            if art == "video":
                _eig(prod, "set.test_audio", 1)
                _eig(prod, "set.test_image", 0)
            elif art == "audio":
                _eig(prod, "set.test_audio", 0)
                _eig(prod, "set.test_image", 1)
            ids.append(pid)
        self.bin.append((ids[0], laenge))
        self.quellen[datei] = (kid, *ids, laenge)
        return self.quellen[datei]


class _Spur:
    """Eine Kdenlive-Spur; Clips werden in Ausgabe-Frames eingefügt."""

    def __init__(self, name, audio):
        self.name = name
        self.audio = audio
        self.clips = []          # (pos, producer, kid, in, out, filter)
        self.stumm = False
        self.versteckt = False

    def clip(self, pos, producer, kid, src_in, src_out, filter=None):
        self.clips.append([pos, producer, kid, src_in, src_out, filter or []])
        return self.clips[-1]

    @property
    def ende(self):
        return max((c[0] + c[4] - c[3] + 1 for c in self.clips), default=0)


def _filter_xml(eltern, doc, f, src_in, fps):
    art, von, bis = f["art"], f["von"], f["bis"]      # von/bis: Quell-Frames
    e = ET.SubElement(eltern, "filter", id=doc.id("filter"), **{"in": str(von), "out": str(bis)})
    dauer = bis - von
    if art in ("fadein", "fadeout"):
        _eig(e, "window", 75)
        _eig(e, "max_gain", "20dB")
        _eig(e, "mlt_service", "volume")
        _eig(e, "kdenlive_id", art)
        _eig(e, "gain", f.get("a", 0 if art == "fadein" else 1))
        _eig(e, "end", f.get("b", 1 if art == "fadein" else 0))
    elif art in ("fade_from_black", "fade_to_black"):
        _eig(e, "start", 1)
        _eig(e, "level", 1)
        _eig(e, "mlt_service", "brightness")
        _eig(e, "kdenlive_id", art)
        _eig(e, "alpha", f"0={f['a']:.4f};{dauer}={f['b']:.4f}")
    elif art == "volume":
        _eig(e, "window", 75)
        _eig(e, "max_gain", "20dB")
        _eig(e, "mlt_service", "volume")
        _eig(e, "kdenlive_id", "volume")
        _eig(e, "level", f"{f['db']:.2f}")
    _eig(e, "kdenlive:collapsed", 0)


def _spur_xml(doc, spur):
    pls = []
    for nr in range(2):
        pl = ET.SubElement(doc.root, "playlist", id=doc.id("playlist"))
        if spur.audio:
            _eig(pl, "kdenlive:audio_track", 1)
        pls.append(pl)
    pos = 0
    for start, prod, kid, src_in, src_out, filter in sorted(spur.clips, key=lambda c: c[0]):
        if start < pos:
            raise ValueError(f"Überlappende Clips auf Spur {spur.name} bei Frame {start}")
        if start > pos:
            ET.SubElement(pls[0], "blank", length=str(start - pos))
        e = ET.SubElement(pls[0], "entry", producer=prod, **{"in": str(src_in), "out": str(src_out)})
        _eig(e, "kdenlive:id", kid)
        for f in filter:
            _filter_xml(e, doc, f, src_in, doc.p.fps)
        pos = start + src_out - src_in + 1
    tr = ET.SubElement(doc.root, "tractor", id=doc.id("tractor"), **{"in": "0", "out": str(max(pos - 1, 0))})
    if spur.audio:
        _eig(tr, "kdenlive:audio_track", 1)
    _eig(tr, "kdenlive:track_name", spur.name)
    _eig(tr, "kdenlive:trackheight", 67)
    _eig(tr, "kdenlive:timeline_active", 1)
    _eig(tr, "kdenlive:collapsed", 0)
    _eig(tr, "kdenlive:thumbs_format", "")
    _eig(tr, "kdenlive:audio_rec", "")
    for pl in pls:
        ET.SubElement(tr, "track", hide="video" if spur.audio else "audio", producer=pl.get("id"))
    if spur.audio:
        _interne_tonfilter(doc, tr)
    return tr.get("id")


def _interne_tonfilter(doc, eltern):
    for dienst, props in (("volume", {"window": 75, "max_gain": "20dB"}),
                          ("panner", {"channel": -1, "start": 0.5}),
                          ("audiolevel", {"iec_scale": 0, "peak": 1})):
        f = ET.SubElement(eltern, "filter", id=doc.id("filter"))
        for k, v in props.items():
            _eig(f, k, v)
        _eig(f, "mlt_service", dienst)
        _eig(f, "internal_added", 237)
        _eig(f, "disable", 1)


def _blende(spur, w0, w1, a0, a1, video):
    """Blende im Ausgabe-Fenster [w0, w1) von Wert a0 nach a1 auf alle Clips
    der Spur legen, die das Fenster berühren (auch über Schnitte hinweg)."""
    if w1 <= w0:
        return
    for c in spur.clips:
        pos, _, _, src_in, src_out, filter = c
        c_ende = pos + src_out - src_in + 1
        von, bis = max(w0, pos), min(w1, c_ende)
        if bis <= von:
            continue
        wert = lambda t: a0 + (a1 - a0) * (t - w0) / (w1 - w0)
        if video:
            art = "fade_from_black" if a1 > a0 else "fade_to_black"
        else:
            art = "fadein" if a1 > a0 else "fadeout"
        filter.append({"art": art, "von": src_in + von - pos, "bis": src_in + bis - pos - 1,
                       "a": wert(von), "b": wert(bis)})


def zeitleiste(projekt, doc, rohspuren=False):
    """Spuren mit Clips füllen. Gibt (audio_spuren, video_spuren) zurück."""
    p = projekt
    fps = p.fps
    master_kid, _, _, master_audio, master_len = doc.quelle(p.master.datei, "Master")
    master_a = _Spur("Master A", True)
    master_b = _Spur("Master B", True)
    kamera_ton = {k.name: _Spur(f"Ton {k.name}", True) for k in p.kameras}
    kamera_bild = {k.name: _Spur(k.name, False) for k in p.kameras}
    for k in p.kameras:
        kamera_ton[k.name].stumm = not k.ton
        kamera_bild[k.name].versteckt = not k.sichtbar
    master_a.stumm = master_b.stumm = p.master.stumm

    if rohspuren:
        # Alles synchron in Master-Zeit, ohne Schnitt – zum Weiterarbeiten in Kdenlive
        null = min([0] + [t.versatz_frames(fps) for k in p.kameras for t in k.teile if t.versatz is not None])
        master_a.clip(-null, master_audio, master_kid, 0, min(master_len, p.master_frames) - 1)
        for k in p.kameras:
            for t in k.teile:
                if t.versatz is None:
                    continue
                kid, _, v, a, laenge = doc.quelle(t.datei, k.name)
                pos = t.versatz_frames(fps) - null
                kamera_bild[k.name].clip(pos, v, kid, t.beginn, t.beginn + t.frames - 1)
                if a:
                    kamera_ton[k.name].clip(pos, a, kid, t.beginn, t.beginn + t.frames - 1)
        return [master_a, *kamera_ton.values()], list(kamera_bild.values())

    bereiche = p.behaltene_bereiche()
    xfade = max(0, int(round(p.ton_blende * fps)))
    schwarz = max(1, int(round(p.schwarz_blende * fps)))
    halb = xfade // 2
    ausgabe = 0
    grenzen = []          # Ausgabe-Frames der Übergänge zwischen Bereichen
    for nr, (von, bis) in enumerate(bereiche):
        laenge = bis - von
        # ---- Master-Ton, schachbrettartig mit Überlappung
        vor = halb if nr > 0 else 0
        nach = (xfade - halb) if nr < len(bereiche) - 1 else 0
        vor = min(vor, von)
        nach = min(nach, master_len - bis)
        spur = master_a if nr % 2 == 0 else master_b
        c = spur.clip(ausgabe - vor, master_audio, master_kid, von - vor, bis + nach - 1)
        if vor:
            c[5].append({"art": "fadein", "von": von - vor, "bis": von - vor + xfade - 1, "a": 0, "b": 1})
        if nach:
            c[5].append({"art": "fadeout", "von": bis + nach - xfade, "bis": bis + nach - 1, "a": 1, "b": 0})
        if vor < halb and nr > 0 or nach < xfade - halb and nr < len(bereiche) - 1:
            pass   # Master hat am Rand nicht genug Material – Blende entsprechend kürzer
        # ---- Kameraton (ohne Überlappung, kurze Ein-/Ausblende gegen Knackser)
        for k in p.kameras:
            for t in k.teile:
                mb = t.master_bereich(fps)
                if not mb:
                    continue
                a0, a1 = max(von, mb[0]), min(bis, mb[1])
                if a1 <= a0:
                    continue
                kid, _, _, aid, _ = doc.quelle(t.datei, k.name)
                if not aid:
                    continue
                c = kamera_ton[k.name].clip(ausgabe + a0 - von, aid, kid, t.beginn + a0 - mb[0],
                                            t.beginn + a1 - mb[0] - 1)
                if k.lautstaerke_db:
                    c[5].append({"art": "volume", "von": c[3], "bis": c[4], "db": k.lautstaerke_db})
                kurz = min(halb, (a1 - a0) // 2)
                if kurz and nr > 0 and a0 == von:
                    c[5].append({"art": "fadein", "von": c[3], "bis": c[3] + kurz - 1, "a": 0, "b": 1})
                if kurz and nr < len(bereiche) - 1 and a1 == bis:
                    c[5].append({"art": "fadeout", "von": c[4] - kurz + 1, "bis": c[4], "a": 1, "b": 0})
        # ---- Bild: je Abschnitt die oben liegende Kamera
        for s_von, s_bis, kam in p.stuecke(von, bis):
            if kam is None:           # leere Wiedergabespur → schwarz
                continue
            pos = s_von
            while pos < s_bis:
                t = p.teil_bei(kam, pos)
                if t is None:         # Lücke: kein Material → schwarz
                    pos = _naechster_teilbeginn(p, kam, pos, s_bis)
                    continue
                mb = t.master_bereich(fps)
                ende = min(s_bis, mb[1])
                kid, _, vid, _, _ = doc.quelle(t.datei, kam)
                kamera_bild[kam].clip(ausgabe + pos - von, vid, kid, t.beginn + pos - mb[0],
                                      t.beginn + ende - mb[0] - 1)
                pos = ende
        ausgabe += laenge
        grenzen.append(ausgabe)

    gesamt = ausgabe
    video = list(kamera_bild.values())
    ton_alle = [master_a, master_b, *kamera_ton.values()]
    # ---- Schwarzblenden
    if p.anfang_schwarz:
        for s in video:
            _blende(s, 0, schwarz, 0, 1, True)
        for s in ton_alle:
            _blende(s, 0, schwarz, 0, 1, False)
    if p.ende_schwarz:
        for s in video:
            _blende(s, gesamt - schwarz, gesamt, 1, 0, True)
        for s in ton_alle:
            _blende(s, gesamt - schwarz, gesamt, 1, 0, False)
    sortiert = sorted(p.auslassungen, key=lambda a: a.von)
    for g, (von, bis) in zip(grenzen[:-1], bereiche[:-1]):
        a = next((a for a in sortiert if a.von == bis), None)
        if a and a.schwarz:
            for s in video:
                _blende(s, g - schwarz, g, 1, 0, True)
                _blende(s, g, g + schwarz, 0, 1, True)
    return ton_alle, video


def dokument(projekt, rohspuren=False):
    doc = _Dokument(projekt)
    ton, bild = zeitleiste(projekt, doc, rohspuren)
    p = projekt

    # ---- main_bin
    mb = ET.Element("playlist", id="main_bin")
    eigenschaften = {
        "activeTrack": 2, "audioChannels": 2, "audioTarget": -1, "compositing": 1,
        "disablepreview": 0, "documentid": 1700000000000, "enableTimelineZone": 0,
        "enableexternalproxy": 0, "enableproxy": 0, "generateimageproxy": 0, "generateproxy": 0,
        "groups": "[]", "kdenliveversion": "22.11.70", "position": 0,
        "profile": STANDARD_PROFILE.get((p.breite, p.hoehe, p.fps), ""),
        "version": "1.04", "videoTarget": len(ton) + 1, "zonein": 0, "zoneout": 75, "zoom": 8,
        "guides": _guides_json(p, rohspuren),
    }
    for k, v in eigenschaften.items():
        _eig(mb, f"kdenlive:docproperties.{k}", v)
    _eig(mb, "kdenlive:documentnotes", "Erzeugt von konzertschnitt – Änderungen am Schnitt bitte im Tool, Feinheiten in Final.kdenlive.")
    _eig(mb, "xml_retain", 1)
    for pid, laenge in doc.bin:
        ET.SubElement(mb, "entry", producer=pid, **{"in": "0", "out": str(laenge - 1)})
    # main_bin vor den Spuren einhängen (nach den Producern ist auch erlaubt)
    doc.root.append(mb)

    gesamt = max([s.ende for s in ton + bild] + [1])
    schwarz = ET.SubElement(doc.root, "producer", id="black_track", **{"in": "0", "out": str(gesamt - 1)})
    for k, v in (("length", 2147483647), ("eof", "continue"), ("resource", "black"),
                 ("aspect_ratio", 1), ("mlt_service", "color"), ("mlt_image_format", "rgba"),
                 ("set.test_audio", 0)):
        _eig(schwarz, k, v)

    spuren = [(s, _spur_xml(doc, s)) for s in ton + bild]
    haupt = ET.SubElement(doc.root, "tractor", id=doc.id("tractor"), **{"in": "0", "out": str(gesamt - 1)})
    ET.SubElement(haupt, "track", producer="black_track")
    for s, tid in spuren:
        attr = {"producer": tid}
        if s.audio and s.stumm:
            attr["hide"] = "both"
        elif not s.audio and s.versteckt:
            attr["hide"] = "video"
        ET.SubElement(haupt, "track", **attr)
    for i, (s, _) in enumerate(spuren, 1):
        t = ET.SubElement(haupt, "transition", id=doc.id("transition"))
        _eig(t, "a_track", 0)
        _eig(t, "b_track", i)
        if s.audio:
            for k, v in (("mlt_service", "mix"), ("kdenlive_id", "mix"), ("internal_added", 237),
                         ("always_active", 1), ("accepts_blanks", 1), ("sum", 1)):
                _eig(t, k, v)
        else:
            for k, v in (("version", "0.1"), ("mlt_service", "frei0r.cairoblend"),
                         ("kdenlive_id", "frei0r.cairoblend"), ("internal_added", 237),
                         ("always_active", 1)):
                _eig(t, k, v)
    _interne_tonfilter(doc, haupt)
    ET.indent(doc.root, " ")
    return ET.ElementTree(doc.root)


def _guides_json(p, rohspuren):
    import json
    eintraege = []
    for m in p.marker:
        pos = m.bei if rohspuren else p.master_zu_ausgabe(m.bei)
        if pos is not None:
            eintraege.append({"comment": m.titel, "pos": int(pos), "type": 0})
    return json.dumps(eintraege, ensure_ascii=False)


def exportieren(projekt, ziel, rohspuren=False):
    ziel = Path(ziel)
    baum = dokument(projekt, rohspuren)
    tmp = ziel.with_suffix(".tmp")
    baum.write(tmp, encoding="utf-8", xml_declaration=True)
    tmp.replace(ziel)
    return ziel


# ---------------- Rendern ----------------

def melt_befehl():
    """melt aus dem Kdenlive-Flatpak (gleiche Engine wie Kdenlive) oder lokal."""
    if shutil.which("flatpak"):
        r = subprocess.run(["flatpak", "info", KDENLIVE_FLATPAK], capture_output=True)
        if r.returncode == 0:
            return ["flatpak", "run", "--command=melt", KDENLIVE_FLATPAK]
    if shutil.which("melt"):
        return ["melt"]
    raise RuntimeError("melt nicht gefunden (weder Kdenlive-Flatpak noch lokal)")


def rendern(projekt, ziel, vorschau=False, kdenlive_datei=None, meldung=print, fortschritt=None, bereich=None):
    """Projekt über eine .kdenlive-Datei mit melt rendern (H.264/AAC).
    ``bereich`` = (von, bis) in Bildern des fertigen Videos, z. B. ein Lied.
    fortschritt(anteil 0..1) wird regelmäßig aufgerufen."""
    ziel = Path(ziel).resolve()
    if kdenlive_datei is None:
        # Flatpak sieht /tmp nicht → neben das Projekt legen
        kdenlive_datei = projekt.basis / f".{ziel.stem}.render.kdenlive"
        exportieren(projekt, kdenlive_datei)
    if vorschau:
        params = ["vcodec=libx264", "preset=veryfast", "crf=30", "width=640", "height=360",
                  "acodec=aac", "ab=128k"]
    else:
        params = ["vcodec=libx264", "preset=medium", "crf=18", "acodec=aac", "ab=256k",
                  "movflags=+faststart"]
    zuschnitt = [f"in={bereich[0]}", f"out={bereich[1] - 1}"] if bereich else []
    befehl = melt_befehl() + [str(kdenlive_datei), *zuschnitt, "-progress", "-consumer", f"avformat:{ziel}",
                              "real_time=-1", "threads=0", *params]
    meldung("Rendern: " + " ".join(befehl))
    gesamt = max(1, (bereich[1] - bereich[0]) if bereich else projekt.ausgabe_frames())
    proc = subprocess.Popen(befehl, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, bufsize=1)
    rest = []
    puffer = ""
    while True:
        stueck = proc.stderr.read(256)
        if not stueck:
            break
        puffer += stueck
        *teile, puffer = puffer.replace("\r", "\n").split("\n")
        for zeile in teile:
            if zeile.startswith("Current Frame:"):
                if fortschritt:
                    try:
                        fortschritt(min(1.0, int(zeile.split(",")[0].split(":")[1]) / gesamt))
                    except ValueError:
                        pass
            elif zeile.strip():
                rest.append(zeile)
    if proc.wait():
        raise RuntimeError("melt: " + "\n".join(rest[-20:]))
    return ziel


def lieder_rendern(projekt, ordner, vorschau=False, meldung=print, fortschritt=None):
    """Jedes Lied (Marker bis nächster Marker) als eigene Datei „01 Titel.mp4“."""
    ordner = Path(ordner).resolve()
    ordner.mkdir(parents=True, exist_ok=True)
    lieder = projekt.lieder()
    if not lieder:
        raise ValueError("Keine Lied-Marker gesetzt (Taste M)")
    datei = projekt.basis / ".lieder.render.kdenlive"
    exportieren(projekt, datei)
    ziele = []
    for n, (nr, titel, von, bis) in enumerate(lieder):
        name = "".join(c if c.isalnum() or c in " -_.,()&'" else "_" for c in titel).strip() or f"Lied {nr}"
        ziel = ordner / (name if name[:2].isdigit() else f"{nr:02d} {name}")
        ziel = ziel.with_name(ziel.name + ".mp4")
        meldung(f"Lied {nr}/{len(lieder)}: {ziel.name}")
        rendern(projekt, ziel, vorschau=vorschau, kdenlive_datei=datei, meldung=lambda *_: None,
                fortschritt=(lambda a, n=n: fortschritt((n + a) / len(lieder))) if fortschritt else None,
                bereich=(von, bis))
        ziele.append(ziel)
    return ziele
