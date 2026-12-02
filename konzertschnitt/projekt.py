"""Projektmodell. Wahrheit ist eine JSON-Datei; .kdenlive wird daraus erzeugt.

Grundprinzip: Es gibt genau eine Zeitachse, die **Master-Zeit** (Zeit der
Mischpult-Aufnahme), gezählt in Projekt-Frames. Jeder Kamerateil hat einen
festen Versatz zum Master. Geschnitten wird nur über

* Schnitte durch alle Spuren (``schnitt``): Jeder Abschnitt zwischen zwei
  Schnitten hat höchstens eine Kamera in der **Wiedergabespur**. Nur sie kommt
  ins Video; ein Abschnitt ohne Kamera (``None``) bleibt schwarz. Alle anderen
  Kameras liegen in ihrer eigenen Spur („zu Hause“).
* ausgelassene Bereiche (``auslassungen``), an denen der Ton überblendet wird.

Clips können dadurch gar nicht aus der Synchronisation geraten. Schnitte
bleiben auch ohne Kamerawechsel stehen (Vorauswahl beim Sichten).
"""

import bisect
import json
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path

from . import medien

GLEICH = object()                # schneiden(): Kamera nicht ändern
FORMAT_VERSION = 2              # 2: Abschnitte dürfen leer sein (kamera None)


@dataclass
class Teil:
    datei: str                       # relativ zur Projektdatei (oder absolut)
    frames: int
    dauer: float
    video_start: float = 0.0
    audio_start: float | None = None
    dateigroesse: int = 0
    versatz: float | None = None     # Master-Zeit (s) des ersten Videobilds; None = noch nicht synchron
    sync: dict = field(default_factory=dict)   # Messwerte des letzten Syncs

    def versatz_frames(self, fps):
        return None if self.versatz is None else round(self.versatz * fps)

    def master_bereich(self, fps):
        """(erster, letzter+1) Master-Frame, den dieser Teil abdeckt."""
        v = self.versatz_frames(fps)
        return None if v is None else (v, v + self.frames)


@dataclass
class Kamera:
    name: str
    teile: list[Teil] = field(default_factory=list)
    sichtbar: bool = True
    ton: bool = False                # Kameraton standardmäßig stumm
    lautstaerke_db: float = 0.0


@dataclass
class Master:
    datei: str
    dauer: float
    abtastrate: int = 48000
    dateigroesse: int = 0
    lautstaerke_db: float = 0.0
    stumm: bool = False


@dataclass
class Abschnitt:
    ab: int                          # Master-Frame
    kamera: str | None               # Kamera in der Wiedergabespur; None = leer (schwarz)


@dataclass
class Auslassung:
    von: int                         # Master-Frame, einschließlich
    bis: int                         # Master-Frame, ausschließlich
    schwarz: bool = False            # Bild über Schwarz statt harter Schnitt (z. B. Halbzeit)


@dataclass
class Marker:
    bei: int
    titel: str


@dataclass
class Projekt:
    fps: Fraction
    breite: int
    hoehe: int
    master: Master
    kameras: list[Kamera] = field(default_factory=list)
    schnitt: list[Abschnitt] = field(default_factory=list)
    auslassungen: list[Auslassung] = field(default_factory=list)
    marker: list[Marker] = field(default_factory=list)
    anfang: int = 0                  # Master-Frame, ab dem das Video beginnt
    ende: int | None = None          # Master-Frame (ausschließlich); None = Masterende
    ton_blende: float = 1.0          # s, Ton-Überblendung an Auslassungen
    schwarz_blende: float = 1.0      # s, Schwarzblende an Anfang/Ende/Halbzeit
    anfang_schwarz: bool = True
    ende_schwarz: bool = True
    pfad: Path | None = field(default=None, repr=False, compare=False)

    # ---------- Laden/Speichern ----------

    @classmethod
    def neu(cls, master_datei, kameras: dict, basis=None, umverpacken=True, meldung=print):
        """kameras: {Name: [Dateien]} – jede Datei wird ein eigener Teil.
        MPEG-TS-Dateien werden nach ``Arbeitsdateien/`` als MKV umverpackt
        (verlustfrei, Originale bleiben unberührt), weil Kdenlive darin nicht
        bildgenau springt."""
        basis = Path(basis or ".").resolve()
        m = medien.untersuchen(master_datei)
        if not m.hat_audio:
            raise ValueError(f"{master_datei}: keine Tonspur")
        projekt = None
        liste = []
        for name, dateien in kameras.items():
            kam = Kamera(name=name)
            for d in dateien:
                if umverpacken and medien.braucht_umverpacken(d):
                    ziel = basis / "Arbeitsdateien" / f"{name}_{Path(d).stem}.mkv"
                    if not ziel.exists():
                        meldung(f"Umverpacken: {d} → {ziel.relative_to(basis)}")
                        ziel.parent.mkdir(exist_ok=True)
                        medien.muxen(ziel, [d])
                    d = ziel
                info = medien.untersuchen(d, genau=True)
                if not info.hat_video:
                    raise ValueError(f"{d}: kein Video")
                if projekt is None:
                    projekt = (info.fps, info.breite, info.hoehe)
                elif info.fps != projekt[0]:
                    raise ValueError(f"{d}: {info.fps} fps, Projekt hat {projekt[0]} fps")
                kam.teile.append(Teil(
                    datei=_relativ(d, basis), frames=info.frames, dauer=info.dauer,
                    video_start=info.video_start or 0.0, audio_start=info.audio_start,
                    dateigroesse=info.dateigroesse))
            liste.append(kam)
        if projekt is None:
            raise ValueError("mindestens eine Kamera mit Video nötig")
        fps, b, h = projekt
        p = cls(fps=fps, breite=b, hoehe=h,
                master=Master(datei=_relativ(master_datei, basis), dauer=m.dauer,
                              abtastrate=m.abtastrate, dateigroesse=m.dateigroesse),
                kameras=liste)
        p.schnitt = [Abschnitt(0, None)]          # Wiedergabespur anfangs leer
        p.pfad = basis / "projekt.json"
        return p

    def als_dict(self):
        d = asdict(self)
        d.pop("pfad")
        d["fps"] = f"{self.fps.numerator}/{self.fps.denominator}"
        return {"format": FORMAT_VERSION, **d}

    def speichern(self, pfad=None):
        pfad = Path(pfad or self.pfad)
        tmp = pfad.with_suffix(pfad.suffix + ".tmp")
        tmp.write_text(json.dumps(self.als_dict(), indent=1, ensure_ascii=False))
        tmp.replace(pfad)
        self.pfad = pfad

    @classmethod
    def laden(cls, pfad):
        pfad = Path(pfad)
        d = json.loads(pfad.read_text())
        if d.pop("format", 1) > FORMAT_VERSION:
            raise ValueError("Projekt stammt aus einer neueren Version")
        p = cls(
            fps=Fraction(d["fps"]), breite=d["breite"], hoehe=d["hoehe"],
            master=Master(**d["master"]),
            kameras=[Kamera(**{**k, "teile": [Teil(**t) for t in k["teile"]]}) for k in d["kameras"]],
            schnitt=[Abschnitt(**a) for a in d["schnitt"]],
            auslassungen=[Auslassung(**a) for a in d["auslassungen"]],
            marker=[Marker(**m) for m in d["marker"]],
            **{k: d[k] for k in ("anfang", "ende", "ton_blende", "schwarz_blende",
                                 "anfang_schwarz", "ende_schwarz") if k in d})
        p.pfad = pfad.resolve()
        return p

    def datei(self, relativ) -> Path:
        p = Path(relativ)
        return p if p.is_absolute() else (self.basis / p).resolve()

    @property
    def basis(self):
        return self.pfad.parent if self.pfad else Path.cwd()

    # ---------- Zeit ----------

    @property
    def master_frames(self):
        return int(self.master.dauer * self.fps)

    @property
    def ende_frame(self):
        return self.master_frames if self.ende is None else min(self.ende, self.master_frames)

    def kamera(self, name) -> Kamera:
        for k in self.kameras:
            if k.name == name:
                return k
        raise KeyError(name)

    def teil_bei(self, kamera_name, frame):
        """Kamerateil, der den Master-Frame abdeckt (oder None, auch für die
        leere Wiedergabespur)."""
        if kamera_name is None:
            return None
        for t in self.kamera(kamera_name).teile:
            b = t.master_bereich(self.fps)
            if b and b[0] <= frame < b[1]:
                return t
        return None

    def behaltene_bereiche(self):
        """Liste (von, bis) der Master-Bereiche, die ins Video kommen."""
        bereiche = []
        pos = self.anfang
        for a in sorted(self.auslassungen, key=lambda a: a.von):
            if a.bis <= pos:
                continue
            if a.von >= self.ende_frame:
                break
            if a.von > pos:
                bereiche.append((pos, a.von))
            pos = max(pos, a.bis)
        if pos < self.ende_frame:
            bereiche.append((pos, self.ende_frame))
        return bereiche

    def ausgabe_frames(self):
        return sum(b - a for a, b in self.behaltene_bereiche())

    def master_zu_ausgabe(self, frame):
        """Master-Frame → Frame im fertigen Video (None, wenn ausgelassen)."""
        versatz = 0
        for a, b in self.behaltene_bereiche():
            if a <= frame < b:
                return versatz + frame - a
            versatz += b - a
        return None

    def ausgabe_zu_master(self, frame):
        """Frame im fertigen Video → Master-Frame (am Ende begrenzt)."""
        bereiche = self.behaltene_bereiche()
        if not bereiche:
            return self.anfang
        for a, b in bereiche:
            if frame < b - a:
                return a + max(0, frame)
            frame -= b - a
        return bereiche[-1][1] - 1

    def helligkeit_bei(self, frame):
        """Bildhelligkeit 0…1 durch Schwarzblenden am Master-Frame – dieselben
        Fenster wie im Kdenlive-Export (Anfang, Ende, Auslassungen mit Schwarz)."""
        o = self.master_zu_ausgabe(frame)
        if o is None:
            return 0.0
        s = max(1, int(round(self.schwarz_blende * self.fps)))
        gesamt = self.ausgabe_frames()
        wert = 1.0
        if self.anfang_schwarz and o < s:
            wert = min(wert, o / s)
        if self.ende_schwarz and o >= gesamt - s:
            wert = min(wert, (gesamt - o) / s)
        for a in self.auslassungen:
            if not a.schwarz:
                continue
            g = self.master_zu_ausgabe(a.bis)
            if g is None:
                continue
            if g - s <= o < g:
                wert = min(wert, (g - o) / s)
            elif g <= o < g + s:
                wert = min(wert, (o - g) / s)
        return max(0.0, wert)

    def ausgelassen(self, frame):
        return self.master_zu_ausgabe(frame) is None

    # ---------- Schnitt ----------

    def abschnitt_index(self, frame):
        starts = [a.ab for a in self.schnitt]
        return max(0, bisect.bisect_right(starts, frame) - 1)

    def abschnitt_ende(self, i):
        return self.schnitt[i + 1].ab if i + 1 < len(self.schnitt) else self.master_frames

    def kamera_bei(self, frame):
        return self.schnitt[self.abschnitt_index(frame)].kamera

    def schnitt_bei(self, frame):
        """Index des Schnitts genau bei ``frame`` (oder None)."""
        i = self.abschnitt_index(frame)
        return i if i > 0 and self.schnitt[i].ab == frame else None

    def schneiden(self, frame, kamera=GLEICH):
        """Schnitt bei ``frame`` einfügen (durch alle Spuren). Ohne ``kamera``
        behalten beide Hälften die bisherige Kamera. Gibt den Index des
        rechten Abschnitts zurück."""
        frame = int(frame)
        i = self.abschnitt_index(frame)
        if self.schnitt[i].ab != frame:
            self.schnitt.insert(i + 1, Abschnitt(frame, self.schnitt[i].kamera))
            i += 1
        if kamera is not GLEICH:
            self.schnitt[i].kamera = kamera
        self._ordnen()
        return self.abschnitt_index(frame)

    def umschalten(self, frame, kamera):
        """Multicam: ab ``frame`` liegt ``kamera`` in der Wiedergabespur.
        Schneidet nur, wenn sich die Kamera wirklich ändert."""
        if self.kamera_bei(frame) == kamera:
            return False
        self.schneiden(frame, kamera)
        return True

    def kamera_setzen(self, frame, kamera):
        """Kamera (oder None = zurück nach Hause) für den Abschnitt unter
        ``frame`` in die Wiedergabespur legen. Eine Kamera, die dort schon lag,
        geht dadurch automatisch zurück in ihre Spur."""
        self.schnitt[self.abschnitt_index(frame)].kamera = kamera

    def schnitt_verschieben(self, i, neu):
        """Schnittpunkt i (>0) verschieben = linken Clip verlängern, rechten
        kürzen (oder umgekehrt). Begrenzt auf die Nachbarschnitte."""
        if i <= 0 or i >= len(self.schnitt):
            return
        links = self.schnitt[i - 1].ab + 1
        rechts = self.abschnitt_ende(i) - 1
        self.schnitt[i].ab = max(links, min(rechts, int(neu)))

    def schnitt_loeschen(self, i):
        """Schnitt i entfernen; der linke Abschnitt reicht dann weiter."""
        if 0 < i < len(self.schnitt):
            del self.schnitt[i]

    def _ordnen(self):
        self.schnitt.sort(key=lambda a: a.ab)
        self.schnitt[0].ab = 0

    def auslassen(self, von, bis, schwarz=False):
        von, bis = sorted((int(von), int(bis)))
        if bis <= von:
            return
        rest = []
        for a in self.auslassungen:
            if a.bis < von or a.von > bis:
                rest.append(a)
            else:
                von, bis = min(von, a.von), max(bis, a.bis)
                schwarz = schwarz or a.schwarz
        rest.append(Auslassung(von, bis, schwarz))
        self.auslassungen = sorted(rest, key=lambda a: a.von)

    def auslassung_bei(self, frame):
        for a in self.auslassungen:
            if a.von <= frame < a.bis:
                return a
        return None

    def wiederherstellen(self, frame):
        a = self.auslassung_bei(frame)
        if a:
            self.auslassungen.remove(a)

    # ---------- Prüfungen ----------

    def luecken(self):
        """Bereiche im fertigen Video, in denen die gewählte Kamera kein
        Material hat. Liste (master_von, master_bis, kamera)."""
        ergebnis = []
        for bv, bb in self.behaltene_bereiche():
            for von, bis, kam in self.stuecke(bv, bb):
                if kam is None:
                    continue
                pos = von
                while pos < bis:
                    t = self.teil_bei(kam, pos)
                    if t:
                        pos = min(bis, t.master_bereich(self.fps)[1])
                        continue
                    start = pos
                    while pos < bis and not self.teil_bei(kam, pos):
                        pos = _naechster_teilbeginn(self, kam, pos, bis)
                    ergebnis.append((start, pos, kam))
        return ergebnis

    def stuecke(self, von, bis):
        """Zerlegt [von, bis) an Schnittpunkten → (von, bis, kamera)."""
        i = self.abschnitt_index(von)
        pos = von
        while pos < bis:
            ende = min(bis, self.abschnitt_ende(i))
            yield pos, ende, self.schnitt[i].kamera
            pos = ende
            i += 1

    def dateien_pruefen(self):
        """Externe Bearbeitung erkennen. Liefert Liste (datei, status, text);
        status: 'ok', 'geaendert' (gleiche Länge, unkritisch), 'laenge', 'fehlt'."""
        ergebnis = []
        eintraege = [(self.master.datei, None, self.master)] + [
            (t.datei, t, None) for k in self.kameras for t in k.teile]
        for datei, teil, master in eintraege:
            pfad = self.datei(datei)
            if not pfad.exists():
                ergebnis.append((datei, "fehlt", "Datei fehlt"))
                continue
            info = medien.untersuchen(pfad, genau=teil is not None)
            groesse_neu = info.dateigroesse != (teil or master).dateigroesse
            if teil:
                if info.frames != teil.frames:
                    ergebnis.append((datei, "laenge", f"{teil.frames} → {info.frames} Bilder – neu synchronisieren"))
                    continue
            elif abs(info.dauer - master.dauer) > 0.5 / float(self.fps):
                ergebnis.append((datei, "laenge", f"{master.dauer:.3f} → {info.dauer:.3f} s"))
                continue
            ergebnis.append((datei, "geaendert" if groesse_neu else "ok",
                             "bearbeitet, Länge gleich – wird übernommen" if groesse_neu else ""))
        return ergebnis

    def aenderungen_uebernehmen(self):
        """Dateigrößen nach externer Bearbeitung gleicher Länge aktualisieren
        (und Startzeiten, die sich beim Neukodieren ändern)."""
        info = medien.untersuchen(self.datei(self.master.datei))
        self.master.dateigroesse = info.dateigroesse
        for k in self.kameras:
            for t in k.teile:
                p = self.datei(t.datei)
                if p.exists():
                    i = medien.untersuchen(p, genau=True)
                    if i.frames == t.frames:
                        t.dateigroesse = i.dateigroesse
                        # Versatz bezieht sich auf das erste Bild, nicht auf
                        # Zeitstempel – neue Startzeiten sind daher egal.
                        t.video_start, t.audio_start = i.video_start or 0.0, i.audio_start


def _naechster_teilbeginn(projekt, kam, pos, bis):
    beginne = [t.master_bereich(projekt.fps)[0] for t in projekt.kamera(kam).teile
               if t.versatz is not None and t.master_bereich(projekt.fps)[0] > pos]
    return min([bis] + beginne)


def _relativ(pfad, basis):
    pfad = Path(pfad).resolve()
    try:
        return str(pfad.relative_to(basis))
    except ValueError:
        return str(pfad)
