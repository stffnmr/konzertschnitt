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

Material liegt erst im **Korb** (``versatz`` None) und wird bewusst platziert
(``platzieren``): nie überlappend mit anderen Clips derselben Spur. Ein Kamera-
clip darf vorn über 0 hinausragen; wird er von Hand vor den Anfang geschoben
(``vorziehen``), rückt das ganze Projekt nach hinten. Pultton-Teile beginnen
nie vor 0. Die Zeitachse reicht bis zum Ende des längsten Materials.
"""

import bisect
import copy
import json
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path

from . import medien

GLEICH = object()                # schneiden(): Kamera nicht ändern
FORMAT_VERSION = 6              # 2: leere Abschnitte, 3: Pultton in Teilen, 4: Korb, Teil-Clips (beginn),
                                # 5: Pultton-Teile kürzbar (beginn/datei_dauer), Kamera-Dateilänge (gesamt),
                                # 6: eigener Name je Clip (titel)


@dataclass
class Teil:
    datei: str                       # relativ zur Projektdatei (oder absolut)
    frames: int
    dauer: float
    video_start: float = 0.0
    audio_start: float | None = None
    dateigroesse: int = 0
    versatz: float | None = None     # Master-Zeit (s) des ersten Bildes; None = liegt im Korb
    sync: dict = field(default_factory=dict)   # wie die Lage zustande kam
    quelle: str = ""                 # Originaldatei, falls umverpackt (erkennt doppelten Import)
    beginn: int = 0                  # erstes Bild in der Datei (Teil-Clip, gekürzt oder geteilt)
    gesamt: int = 0                  # Bilder der ganzen Datei (Grenze beim Verlängern; 0 = noch nicht ermittelt)
    titel: str = ""                  # eigener Name (im Korb vergeben); leer = Dateiname

    @property
    def name(self):
        if self.titel:
            return self.titel
        n = Path(self.quelle or self.datei).name
        return n if not self.beginn and not self.sync.get("abschnitt") else f"{n} [{self.sync.get('abschnitt', '')}]"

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
class MasterTeil:
    """Eine Datei des Pulttons. Mehrere Teile werden zu einer Datei verschmolzen
    (``Master.datei``); ``versatz`` ist die Lage im verschmolzenen Ton."""
    datei: str
    dauer: float                     # benutzte Länge (s, Dateizeit) – kürzer als die Datei, wenn gekürzt
    abtastrate: int = 48000
    dateigroesse: int = 0
    versatz: float | None = None     # Master-Zeit (s) der ersten benutzten Probe; None = noch nicht angeordnet
    messung: dict = field(default_factory=dict)   # wie die Lage bestimmt wurde
    beginn: float = 0.0              # erste benutzte Stelle in der Datei (s) – gekürzt oder geteilt
    datei_dauer: float = 0.0         # Länge der ganzen Datei (s); 0 = wie ``dauer`` (ältere Projekte)
    titel: str = ""                  # eigener Name (im Korb vergeben); leer = Dateiname

    @property
    def getrimmt(self):
        return bool(self.beginn) or (self.datei_dauer and abs(self.datei_dauer - self.dauer) > 1e-6)


@dataclass
class Master:
    datei: str                       # die Datei, mit der gearbeitet wird (bei mehreren Teilen verschmolzen)
    dauer: float
    abtastrate: int = 48000
    dateigroesse: int = 0
    lautstaerke_db: float = 0.0
    stumm: bool = False
    teile: list[MasterTeil] = field(default_factory=list)
    geschrieben: str = ""            # Stand der Teile, aus dem ``datei`` erzeugt wurde
    tempo: float = 1.0               # Pultton-Geschwindigkeit nach Drift-Angleich (1 = unverändert)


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
    verschoben: float = field(default=0.0, repr=False, compare=False)   # Laufzeit: Summe aller Verschiebungen (s)

    # ---------- Laden/Speichern ----------

    @classmethod
    def neu(cls, master_dateien, kameras: dict, basis=None, umverpacken=True, meldung=print):
        """master_dateien: eine Datei oder eine Liste (Pultton in Teilen).
        kameras: {Name: [Dateien]} – jede Datei wird ein eigener Teil.
        MPEG-TS-Dateien werden nach ``Arbeitsdateien/`` als MKV umverpackt
        (verlustfrei, Originale bleiben unberührt), weil Kdenlive darin nicht
        bildgenau springt. Der erste Pultton-Teil legt die Zeitachse fest,
        alles andere liegt danach im Korb und wird platziert."""
        if isinstance(master_dateien, (str, Path)):
            master_dateien = [master_dateien]
        basis = Path(basis or ".").resolve()
        erste = next((d for dateien in kameras.values() for d in dateien), None)
        if erste is None:
            raise ValueError("mindestens eine Kamera mit Video nötig")
        info = medien.untersuchen(erste)
        if not info.hat_video:
            raise ValueError(f"{erste}: kein Video")
        p = cls(fps=info.fps, breite=info.breite, hoehe=info.hoehe, master=Master(datei="", dauer=0.0))
        p.pfad = basis / "projekt.json"
        p.schnitt = [Abschnitt(0, None)]          # Wiedergabespur anfangs leer
        p.material_hinzufuegen(master_dateien, kameras, umverpacken=umverpacken, meldung=meldung)
        # Ausgabeformat: die größte Kamera, nicht zufällig die erste (SD neben HD)
        p.breite, p.hoehe = max(p.aufloesungen(), key=lambda bh: bh[0] * bh[1])
        meldung(f"Ausgabeformat {p.breite}×{p.hoehe} (größte Kamera, änderbar in den Projekteinstellungen)")
        return p

    def aufloesungen(self):
        """Bildgrößen der Kameradateien, größte zuerst."""
        groessen = set()
        for d in dict.fromkeys(t.datei for k in self.kameras for t in k.teile):
            info = medien.untersuchen(self.datei(d))
            if info.hat_video:
                groessen.add((info.breite, info.hoehe))
        return sorted(groessen, key=lambda bh: -bh[0] * bh[1])

    def material_hinzufuegen(self, master_dateien=(), kameras=None, umverpacken=True, meldung=print):
        """Pultton-Teile und Kamerateile hinzufügen (auch in ein bestehendes
        Projekt). Neue Teile liegen im Korb (``versatz`` None). Gibt die neuen
        Teile zurück: [(Kameraname oder None für Pultton, Teil)]."""
        basis = self.basis
        neu = []
        bekannt = {self.datei(t.datei) for t in self.master.teile}
        for d in master_dateien:
            pfad = Path(d).resolve()
            if pfad in bekannt:
                meldung(f"Schon im Projekt: {pfad.name}")
                continue
            m = medien.untersuchen(pfad)
            if not m.hat_audio:
                raise ValueError(f"{d}: keine Tonspur")
            mt = MasterTeil(datei=_relativ(pfad, basis), dauer=m.dauer, datei_dauer=m.dauer,
                            abtastrate=m.abtastrate, dateigroesse=m.dateigroesse)
            self.master.teile.append(mt)
            bekannt.add(pfad)
            neu.append((None, mt))
        if self.master.teile and all(t.versatz is None for t in self.master.teile):
            # Der erste Pultton-Teil legt die Zeitachse fest; weitere Teile liegen im Korb.
            t = self.master.teile[0]
            t.versatz, t.messung = 0.0, {"methode": "bezug"}
            meldung(f"Zeitachse: {Path(t.datei).name} beginnt bei 0")
            self.master_aktualisieren()
        bekannt = {self.datei(t.quelle or t.datei) for k in self.kameras for t in k.teile}
        for name, dateien in (kameras or {}).items():
            try:
                kam = self.kamera(name)
            except KeyError:
                kam = Kamera(name=name)
                self.kameras.append(kam)
            for d in sorted(dateien, key=lambda x: Path(x).name):
                quelle = Path(d).resolve()
                if quelle in bekannt:
                    meldung(f"Schon im Projekt: {quelle.name}")
                    continue
                d = quelle
                if umverpacken and medien.braucht_umverpacken(d):
                    ziel = basis / "Arbeitsdateien" / f"{name}_{quelle.stem}.mkv"
                    if not ziel.exists():
                        meldung(f"Umverpacken: {quelle.name} → {ziel.relative_to(basis)}")
                        ziel.parent.mkdir(exist_ok=True)
                        medien.muxen(ziel, [d])
                    d = ziel
                info = medien.untersuchen(d, genau=True)
                if not info.hat_video:
                    raise ValueError(f"{quelle}: kein Video")
                if info.fps != self.fps:
                    raise ValueError(f"{quelle.name}: {info.fps} fps, Projekt hat {self.fps} fps")
                if info.breite * info.hoehe > self.breite * self.hoehe and self.master.teile:
                    meldung(f"Hinweis: {quelle.name} ist {info.breite}×{info.hoehe}, das Projekt gibt "
                            f"{self.breite}×{self.hoehe} aus – ggf. in den Projekteinstellungen umstellen")
                t = Teil(datei=_relativ(d, basis), frames=info.frames, dauer=info.dauer,
                         video_start=info.video_start or 0.0, audio_start=info.audio_start,
                         dateigroesse=info.dateigroesse, quelle=_relativ(quelle, basis) if d != quelle else "",
                         gesamt=info.frames)
                kam.teile.append(t)
                bekannt.add(quelle)
                neu.append((name, t))
        return neu

    def verschieben(self, frames):
        """Ganzes Projekt um ``frames`` nach hinten schieben (wenn vorn Material
        dazukommt). Alle Lagen rücken um genau dieselbe Zeit mit."""
        if not frames:
            return
        sek = frames / self.fps
        self.verschoben += float(sek)
        for k in self.kameras:
            for t in k.teile:
                if t.versatz is not None:
                    t.versatz = float(t.versatz + sek)
        for t in self.master.teile:
            if t.versatz is not None:
                t.versatz = float(t.versatz + sek)
        for a in self.schnitt[1:]:
            a.ab += frames
        for a in self.auslassungen:
            a.von += frames
            a.bis += frames
        for m in self.marker:
            m.bei += frames
        if self.anfang:
            self.anfang += frames
        if self.ende is not None:
            self.ende += frames
        self.master_aktualisieren()

    # ---------- Platzieren (Korb ↔ Zeitachse) ----------

    def spur_von(self, teil):
        """Kamera (oder None für einen Pultton-Teil), zu der ein Teil gehört."""
        for k in self.kameras:
            if any(t is teil for t in k.teile):
                return k
        if any(t is teil for t in self.master.teile):
            return None
        raise KeyError(teil)

    def _nachbarn(self, teil):
        """Bereiche (von, bis) in Frames der anderen platzierten Clips derselben Spur."""
        k = self.spur_von(teil)
        andere = k.teile if k else self.master.teile
        aus = []
        for t in andere:
            if t is teil or t.versatz is None:
                continue
            v = round(t.versatz * self.fps)
            aus.append((v, v + _laenge(t, self.fps, self.master.tempo)))
        return sorted(aus)

    def platz_frei(self, teil, versatz_frames):
        n = _laenge(teil, self.fps, self.master.tempo)
        return all(versatz_frames + n <= von or versatz_frames >= bis for von, bis in self._nachbarn(teil))

    def spielraum(self, teil):
        """(frühester, spätester) Start in Frames, ohne einen Nachbarn zu
        überlappen, ausgehend von der aktuellen Lage. None = unbegrenzt
        (vorn heißt das: das Projekt darf nach hinten rücken)."""
        v = round(teil.versatz * self.fps)
        n = _laenge(teil, self.fps, self.master.tempo)
        links = max((bis for von, bis in self._nachbarn(teil) if bis <= v), default=None)
        rechts = min((von for von, bis in self._nachbarn(teil) if von >= v + n), default=None)
        return links, None if rechts is None else rechts - n

    def platzieren(self, teil, versatz, sync=None, vorziehen=False):
        """Teil an Master-Zeit ``versatz`` (s) legen bzw. mit None zurück in den
        Korb. Überlappt er einen Clip derselben Spur, passiert nichts und es
        kommt ValueError. Beginnt ein Pultton-Teil vor 0 – oder ein Kameraclip
        mit ``vorziehen`` (von Hand vor den Anfang geschoben) –, rückt das
        Projekt nach hinten. Gibt die Zahl dieser Bilder zurück."""
        if versatz is None:
            teil.versatz = None
            if isinstance(teil, MasterTeil):
                self.master_aktualisieren()
            return 0
        vf = round(versatz * self.fps)
        if not self.platz_frei(teil, vf):
            raise ValueError("Dort liegt in dieser Spur schon etwas")
        teil.versatz = float(versatz)
        if sync is not None:
            if isinstance(teil, MasterTeil):
                teil.messung = sync
            else:
                teil.sync = sync
        vorn = -vf if vf < 0 and (vorziehen or isinstance(teil, MasterTeil)) else 0
        self.verschieben(vorn)
        if isinstance(teil, MasterTeil):
            self.master_aktualisieren()
        return vorn

    # ---------- Clips bearbeiten (Material ausrichten) ----------

    def _lage(self, teil):
        """(Start, Länge) eines platzierten Clips in Frames."""
        return round(teil.versatz * self.fps), _laenge(teil, self.fps, self.master.tempo)

    def _beginn_frames(self, teil):
        """Wie viele Projekt-Frames der Clip in seiner Datei hinter deren Anfang beginnt."""
        return teil.beginn if isinstance(teil, Teil) else int(round(teil.beginn / self.master.tempo * self.fps))

    def datei_frames(self, teil):
        """Länge der ganzen Datei in Projekt-Frames – weiter lässt sich ein Clip nicht verlängern."""
        if isinstance(teil, Teil):
            if not teil.gesamt:
                # ältere Projekte: schnelle Schätzung (ganze Datei durchzählen dauert bei HD zu lange)
                teil.gesamt = max(teil.beginn + teil.frames, medien.untersuchen(self.datei(teil.datei)).frames)
            return teil.gesamt
        dauer = teil.datei_dauer or (teil.beginn + teil.dauer)
        return int(round(dauer / self.master.tempo * self.fps))

    def trim_grenzen(self, teil, seite):
        """Erlaubter Bereich (min, max) für den Anfang bzw. das Ende eines Clips
        in Master-Frames: nicht über die Datei hinaus, nicht über einen Nachbarn,
        mindestens ein Bild lang. Pultton-Teile beginnen nie vor 0."""
        v, n = self._lage(teil)
        dateianfang = v - self._beginn_frames(teil)
        nachbarn = self._nachbarn(teil)
        if seite == "anfang":
            lo = max([dateianfang] + [bis for von, bis in nachbarn if bis <= v])
            if isinstance(teil, MasterTeil):
                lo = max(lo, 0)
            return min(lo, v), v + n - 1
        hi = min([dateianfang + self.datei_frames(teil)] + [von for von, bis in nachbarn if von >= v + n])
        return v + 1, max(hi, v + n)

    def trimmen(self, teil, seite, rand):
        """Anfang oder Ende eines platzierten Clips auf Master-Frame ``rand``
        legen (begrenzt). Das Bild bleibt dabei synchron: Der Clip zeigt an jeder
        Stelle dasselbe wie vorher, nur kürzer oder länger. Gibt die Änderung
        in Frames zurück."""
        lo, hi = self.trim_grenzen(teil, seite)
        rand = max(lo, min(hi, int(rand)))
        v, n = self._lage(teil)
        tempo = self.master.tempo
        if seite == "anfang":
            d = rand - v
            if d:
                s = float(Fraction(d) / self.fps)
                if isinstance(teil, Teil):
                    teil.beginn += d
                    teil.frames -= d
                else:
                    teil.beginn = max(0.0, teil.beginn + s * tempo)
                    teil.dauer -= s * tempo
                teil.versatz = float(teil.versatz + s)
        else:
            d = rand - (v + n)
            if d:
                if isinstance(teil, Teil):
                    teil.frames += d
                else:
                    teil.dauer += float(Fraction(d) / self.fps) * tempo
                    if teil.datei_dauer:
                        teil.dauer = min(teil.dauer, teil.datei_dauer - teil.beginn)
        if d and isinstance(teil, MasterTeil):
            self.master_aktualisieren()
        return d

    # ---------- Wo darf ein Clip überhaupt liegen? ----------

    def suchfenster(self, teil):
        """Wo ein Kameraclip im Korb nur liegen kann, gemessen an schon
        platzierten Clips derselben Kamera – eine Kamera nimmt der Reihe nach auf:

        * Stücke derselben Datei: nach dem Vorgänger, vor dem Nachfolger
          (Abstand ≥ 0 – dazwischen war die Kamera höchstens angehalten),
        * andere Dateien: nach dem Ende früherer, vor dem Anfang späterer Dateien
          (Reihenfolge nach Dateiname).

        Nur bestätigte Clips zählen – ein vorläufiger Vorschlag (vielleicht
        falsch) schränkt nichts ein. Gibt (frühester, spätester Start in Frames
        – je None = offen, [Anschluss-Lagen]) zurück; Anschluss = nahtlos an ein
        Nachbarstück derselben Datei. None, wenn nichts einschränkt oder die
        platzierten Clips sich widersprechen (siehe ``reihenfolge_fehler``)."""
        if not isinstance(teil, Teil):
            return None
        k = self.spur_von(teil)
        name = Path(teil.quelle or teil.datei).name
        lo = hi = None
        anschluss = []
        for x in k.teile:
            if x is teil or x.versatz is None or x.sync.get("vorlaeufig"):
                continue
            s0, n = self._lage(x)
            x_name = Path(x.quelle or x.datei).name
            if x.datei == teil.datei:
                anker = s0 - x.beginn + teil.beginn        # Lage, wenn ohne Pause aufgenommen
                if x.beginn < teil.beginn:
                    lo = anker if lo is None else max(lo, anker)
                    if x.beginn + x.frames == teil.beginn:
                        anschluss.append(anker)
                else:
                    hi = anker if hi is None else min(hi, anker)
                    if teil.beginn + teil.frames == x.beginn:
                        anschluss.append(anker)
            elif x_name < name:                            # frühere Datei: lief bis zu ihrem Dateiende
                ende = s0 - x.beginn + self.datei_frames(x)
                lo = ende + teil.beginn if lo is None else max(lo, ende + teil.beginn)
            else:                                          # spätere Datei: unsere Datei endete vorher
                grenze = s0 - x.beginn - self.datei_frames(teil) + teil.beginn
                hi = grenze if hi is None else min(hi, grenze)
        if lo is None and hi is None:
            return None
        if lo is not None and hi is not None and lo > hi:
            return None                                    # Widerspruch: lieber ohne Fenster suchen
        return lo, hi, sorted(set(a for a in anschluss if (lo is None or a >= lo) and (hi is None or a <= hi)))

    def reihenfolge_fehler(self, kamera):
        """Bestätigt platzierte Clips einer Kamera, deren Lage der Aufnahme-
        Reihenfolge widerspricht: [(früher aufgenommen, liegt aber dahinter)]."""
        def schluessel(t):
            return Path(t.quelle or t.datei).name, t.beginn
        teile = sorted((t for t in kamera.teile if t.versatz is not None and not t.sync.get("vorlaeufig")),
                       key=schluessel)
        fehler = []
        for a, b in zip(teile, teile[1:]):
            sa, sb = self._lage(a)[0], self._lage(b)[0]
            mindest = (b.beginn - a.beginn) if a.datei == b.datei else a.frames
            if sb < sa + mindest:
                fehler.append((a, b))
        return fehler

    # ---------- Pause verlängern (Platz schaffen) ----------

    def _ueberlapp(self, a, b):
        return max(0, min(a[1], b[1]) - max(a[0], b[0]))

    def anhang(self, mt):
        """Was an Pultton-Teil ``mt`` und den Pultton-Teilen danach hängt: diese
        Pultton-Teile und die Kameraclips, die überwiegend über ihnen liegen
        (bzw. ganz dahinter). Ein Clip, der vorn über den Pultton-Anfang ragt,
        gehört trotzdem dazu."""
        v0 = self._lage(mt)[0]
        hinten = [t for t in self.master.teile if t.versatz is not None and self._lage(t)[0] >= v0]
        vorn = [t for t in self.master.teile if t.versatz is not None and self._lage(t)[0] < v0]
        hb = [(lambda v, n: (v, v + n))(*self._lage(t)) for t in hinten]
        vb = [(lambda v, n: (v, v + n))(*self._lage(t)) for t in vorn]
        kams = []
        for k in self.kameras:
            for t in k.teile:
                if t.versatz is None:
                    continue
                v, n = self._lage(t)
                h = sum(self._ueberlapp((v, v + n), b) for b in hb)
                w = sum(self._ueberlapp((v, v + n), b) for b in vb)
                if h > w or (h == w == 0 and v >= v0):
                    kams.append(t)
        return hinten, kams

    def pultton_nach_hinten(self, mt, frames):
        """Pultton-Teil ``mt`` und alles, was daran hängt, um ``frames`` nach
        hinten schieben – z. B. wenn die Pause länger war als angenommen.
        Schnitte, Auslassungen und Marker ab seinem Anfang rücken mit."""
        frames = int(frames)
        if frames <= 0:
            return [], []
        v0 = self._lage(mt)[0]
        hinten, kams = self.anhang(mt)
        s = float(Fraction(frames) / self.fps)
        for t in hinten + kams:
            t.versatz = float(t.versatz + s)
        for a in self.schnitt[1:]:
            if a.ab >= v0:
                a.ab += frames
        for a in self.auslassungen:
            if a.von >= v0:
                a.von += frames
                a.bis += frames
            elif a.bis > v0:
                a.bis += frames                    # Auslassung über die Pause wächst mit
        for m in self.marker:
            if m.bei >= v0:
                m.bei += frames
        if self.ende is not None and self.ende >= v0:
            self.ende += frames
        self.master_aktualisieren()
        return hinten, kams

    def platz_fuer(self, teil, v):
        """Ein Kameraclip soll bei Frame ``v`` liegen, überlappt dort aber einen
        Clip derselben Kamera. Dieselbe Kamera kann nicht zweimal gleichzeitig
        aufnehmen – meist ist die Pause zwischen zwei Pultton-Teilen zu kurz
        angesetzt. Gibt (Pultton-Teil, Frames) zurück: um so viel muss dieser
        Teil samt Anhang mindestens nach hinten, damit der Clip direkt hinter
        der früheren Aufnahme liegt – oder None, wenn das nicht hilft."""
        if not isinstance(teil, Teil):
            return None
        k = self.spur_von(teil)
        n = _laenge(teil, self.fps)
        im_weg = [x for x in k.teile if x is not teil and x.versatz is not None
                  and self._ueberlapp((v, v + n), (lambda a, b: (a, a + b))(*self._lage(x))) > 0]
        if not im_weg or any(self._lage(x)[0] >= v for x in im_weg):
            return None                             # ein Hindernis liegt dahinter – nach hinten hilft nicht
        # Die frühere Aufnahme lief bis zum Ende ihrer Datei – auch wenn der Clip gekürzt ist
        ende = max(self._lage(x)[0] - x.beginn + self.datei_frames(x) for x in im_weg)
        traeger = max((t for t in self.master.teile if t.versatz is not None),
                      key=lambda t: self._ueberlapp((v, v + n), (lambda a, b: (a, a + b))(*self._lage(t))),
                      default=None)
        if traeger is None or self._ueberlapp((v, v + n), (lambda a, b: (a, a + b))(*self._lage(traeger))) == 0:
            return None
        if any(x in self.anhang(traeger)[1] for x in im_weg):
            return None                             # das Hindernis hängt selbst am selben Pultton-Teil
        return traeger, ende - v

    def gruppen_spielraum(self, teile):
        """(kleinste, größte) Verschiebung in Frames, um die sich mehrere
        platzierte Clips gemeinsam bewegen lassen: keiner überlappt einen nicht
        mitbewegten Nachbarn, Pultton-Teile bleiben ab 0. Kameraclips dürfen –
        wie beim Platzieren – vorn über 0 hinausragen (das Projekt rückt dabei
        nicht nach). None = unbegrenzt."""
        ids = {id(t) for t in teile}
        lo, hi = None, None
        for t in teile:
            k = self.spur_von(t)
            andere = [x for x in (k.teile if k else self.master.teile)
                      if id(x) not in ids and x.versatz is not None]
            v, n = self._lage(t)
            belegt = [self._lage(x) for x in andere]
            grenzen = [b0 + bn for b0, bn in belegt if b0 + bn <= v] + ([min(0, v)] if isinstance(t, MasterTeil) else [])
            rechts = min((b0 for b0, _ in belegt if b0 >= v + n), default=None)
            if grenzen:
                links = max(grenzen)
                lo = links - v if lo is None else max(lo, links - v)
            if rechts is not None:
                hi = rechts - (v + n) if hi is None else min(hi, rechts - (v + n))
        return lo, hi

    def gruppe_verschieben(self, teile, d):
        """Clips gemeinsam um ``d`` Frames verschieben (begrenzt). Gibt die
        tatsächliche Verschiebung zurück."""
        lo, hi = self.gruppen_spielraum(teile)
        if lo is not None:
            d = max(d, lo)
        if hi is not None:
            d = min(d, hi)
        if d:
            s = float(Fraction(int(d)) / self.fps)
            for t in teile:
                t.versatz = float(t.versatz + s)
            if any(isinstance(t, MasterTeil) for t in teile):
                self.master_aktualisieren()
        return int(d)

    def teilen(self, teil, frame):
        """Clip bei Master-Frame ``frame`` in zwei Clips teilen, die sich danach
        einzeln verschieben lassen. Gibt den rechten (neuen) Clip zurück."""
        v, n = self._lage(teil)
        k = int(frame) - v
        if not 0 < k < n:
            raise ValueError("Der Abspielkopf steht nicht in diesem Clip")
        neu = copy.deepcopy(teil)
        s = float(Fraction(k) / self.fps)
        if isinstance(teil, Teil):
            teil.frames, neu.frames, neu.beginn = k, n - k, teil.beginn + k
            name = teil.sync.get("abschnitt", "")
            teil.sync["abschnitt"], neu.sync["abschnitt"] = (name + "a").strip(), (name + "b").strip()
            liste = self.spur_von(teil).teile
        else:
            tempo = self.master.tempo
            neu.beginn = teil.beginn + s * tempo
            neu.dauer = teil.dauer - s * tempo
            teil.dauer = s * tempo
            if not teil.datei_dauer:
                teil.datei_dauer = neu.datei_dauer = neu.beginn + neu.dauer
            neu.messung = {"methode": "geteilt"}
            liste = self.master.teile
        neu.versatz = float(teil.versatz + s)
        liste.insert(next(i for i, t in enumerate(liste) if t is teil) + 1, neu)
        if isinstance(teil, MasterTeil):
            self.master_aktualisieren()
        return neu

    def entfernen(self, teil):
        """Clip ganz aus dem Projekt nehmen (die Datei bleibt, wo sie ist)."""
        k = self.spur_von(teil)
        liste = k.teile if k else self.master.teile
        liste[:] = [t for t in liste if t is not teil]
        if k is None:
            self.master_aktualisieren()

    def ersetzen(self, alt, neu):
        """``neu`` (gerade hinzugefügt, im Korb) an die Stelle von ``alt``:
        gleicher Dateianfang – gedacht für eine bearbeitete Fassung derselben
        Aufnahme. ``alt`` wird entfernt. ValueError, wenn ``neu`` dort einen
        anderen Clip derselben Spur überlappen würde."""
        if alt.versatz is None:
            raise ValueError("Der alte Clip liegt nicht in der Zeitleiste")
        start = alt.versatz - (float(Fraction(alt.beginn) / self.fps) if isinstance(alt, Teil)
                               else alt.beginn / self.master.tempo)
        alter_versatz, alt.versatz = alt.versatz, None
        try:
            if not self.platz_frei(neu, round(start * self.fps)):
                raise ValueError("Die neue Datei ist länger und würde einen Nachbarn überlappen – "
                                 "den Nachbarn erst entfernen oder kürzen")
        except ValueError:
            alt.versatz = alter_versatz
            raise
        neu.versatz = float(start)
        info = {"methode": "ersetzt", "statt": Path(alt.datei).name}
        if isinstance(neu, Teil):
            neu.sync = info
        else:
            # der Bezugsteil der Zeitachse bleibt Bezug
            neu.messung = {**info, "methode": "bezug"} if alt.messung.get("methode") == "bezug" else info
        self.entfernen(alt)
        if isinstance(neu, MasterTeil):
            self.master_aktualisieren()

    def im_korb(self):
        """Alle Teile, die noch nicht platziert sind: [(kamera oder None, teil)]."""
        return [(None, t) for t in self.master.teile if t.versatz is None] + \
            [(k, t) for k in self.kameras for t in k.teile if t.versatz is None]

    # ---------- Pultton ----------

    def master_stand(self):
        """Kennung der platzierten Pultton-Teile – ändert sie sich, muss die
        verschmolzene Datei neu geschrieben werden."""
        def kennung(t):
            k = f"{t.datei}@{t.versatz:.6f}"
            return k + (f"[{t.beginn:.6f}+{t.dauer:.6f}]" if t.getrimmt else "")
        return f"tempo={self.master.tempo:.9f};" + ";".join(kennung(t) for t in sorted(
            (t for t in self.master.teile if t.versatz is not None), key=lambda t: t.versatz))

    def master_einfach(self):
        """Ein einziger Pultton-Teil bei 0, ohne Tempo-Angleich → keine eigene Datei nötig."""
        teile = [t for t in self.master.teile if t.versatz is not None]
        return len(teile) == 1 and abs(teile[0].versatz) < 1e-9 and self.master.tempo == 1.0 \
            and not teile[0].getrimmt

    def tempo_angleichen(self, drift):
        """Pultton-Uhr weicht um ``drift`` (z. B. 230e-6) von den Kameras ab:
        Pultton wird um diesen Faktor schneller abgespielt, alle Lagen und
        Positionen auf der Zeitachse werden mitskaliert."""
        s = 1.0 / (1.0 + drift)
        for k in self.kameras:
            for t in k.teile:
                if t.versatz is not None:
                    t.versatz = float(t.versatz * s)
        for t in self.master.teile:
            if t.versatz is not None:
                t.versatz = float(t.versatz * s)
        f = lambda x: int(round(x * s))                    # noqa: E731
        for a in self.schnitt[1:]:
            a.ab = f(a.ab)
        for a in self.auslassungen:
            a.von, a.bis = f(a.von), f(a.bis)
        for m in self.marker:
            m.bei = f(m.bei)
        self.anfang = f(self.anfang)
        if self.ende is not None:
            self.ende = f(self.ende)
        self.master.tempo *= (1.0 + drift)
        self.master_aktualisieren()

    def master_aktualisieren(self):
        """Nach Änderungen an Pultton-Lagen: einfacher Fall direkt, sonst merkt
        ``master_veraltet`` vor, dass ``sync.master_schreiben`` laufen muss."""
        if self.master_einfach():
            t = next(t for t in self.master.teile if t.versatz is not None)
            m = self.master
            m.datei, m.dauer, m.abtastrate, m.dateigroesse = t.datei, t.dauer, t.abtastrate, t.dateigroesse
            m.geschrieben = self.master_stand()

    @property
    def master_veraltet(self):
        return self.master_stand() != self.master.geschrieben

    def master_uebergaenge(self):
        """Übergänge zwischen Pultton-Teilen: Liste (master_frame, lücke_s,
        methode). lücke_s < 0 = Überlappung, ≈ 0 = lückenlos."""
        teile = sorted((t for t in self.master.teile if t.versatz is not None), key=lambda t: t.versatz)
        return [(int(round(b.versatz * self.fps)), b.versatz - (a.versatz + a.dauer / self.master.tempo),
                 b.messung.get("methode", "?")) for a, b in zip(teile, teile[1:])]

    def master_luecken(self):
        """Master-Bereiche (von, bis, methode) in Frames ohne Pultton – dort ist
        der verschmolzene Ton still."""
        aus = []
        for f, luecke, methode in self.master_uebergaenge():
            if luecke > 0.5 / float(self.fps):
                aus.append((f - int(round(luecke * self.fps)), f, methode))
        return aus

    def als_dict(self):
        d = asdict(self)
        d.pop("pfad")
        d.pop("verschoben")
        d["fps"] = f"{self.fps.numerator}/{self.fps.denominator}"
        return {"format": FORMAT_VERSION, **d}

    def sicherung(self, behalten=30):
        """Kopie der gespeicherten Projektdatei in <Projekt>.cache/sicherungen/
        (beim Öffnen und höchstens alle 10 Minuten beim Speichern)."""
        import shutil
        import time
        if not self.pfad or not self.pfad.exists():
            return None
        ordner = self.basis / (self.pfad.stem + ".cache") / "sicherungen"
        ordner.mkdir(parents=True, exist_ok=True)
        alle = sorted(ordner.glob(f"{self.pfad.stem}_*.json"))
        if alle and time.time() - alle[-1].stat().st_mtime < 600:
            return None
        ziel = ordner / f"{self.pfad.stem}_{time.strftime('%Y%m%d-%H%M%S')}.json"
        shutil.copy2(self.pfad, ziel)
        for alt in sorted(ordner.glob(f"{self.pfad.stem}_*.json"))[:-behalten]:
            alt.unlink()
        return ziel

    def speichern(self, pfad=None):
        pfad = Path(pfad or self.pfad)
        if pfad == self.pfad:
            self.sicherung()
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
            master=Master(**{**d["master"], "teile": [MasterTeil(**t) for t in d["master"].get("teile", [])]}),
            kameras=[Kamera(**{**k, "teile": [Teil(**t) for t in k["teile"]]}) for k in d["kameras"]],
            schnitt=[Abschnitt(**a) for a in d["schnitt"]],
            auslassungen=[Auslassung(**a) for a in d["auslassungen"]],
            marker=[Marker(**m) for m in d["marker"]],
            **{k: d[k] for k in ("anfang", "ende", "ton_blende", "schwarz_blende",
                                 "anfang_schwarz", "ende_schwarz") if k in d})
        p.pfad = pfad.resolve()
        if not p.master.teile:                   # Format < 3: ein einziger Pultton
            m = p.master
            m.teile = [MasterTeil(datei=m.datei, dauer=m.dauer, abtastrate=m.abtastrate,
                                  dateigroesse=m.dateigroesse, versatz=0.0, messung={"methode": "einzig"})]
        if not p.master.geschrieben and p.datei(p.master.datei).exists() and \
                all(t.versatz is not None for t in p.master.teile):
            p.master.geschrieben = p.master_stand()      # Format < 4: Datei passt zu den Teilen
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
        """Länge der Zeitachse in Frames: bis zum Ende des längsten Materials
        (Pultton oder platzierte Kamera)."""
        enden = [int(self.master.dauer * self.fps)]
        for t in self.master.teile:
            if t.versatz is not None:
                enden.append(int((t.versatz + t.dauer / self.master.tempo) * self.fps))
        for k in self.kameras:
            for t in k.teile:
                if t.versatz is not None:
                    enden.append(round(t.versatz * self.fps) + t.frames)
        return max(enden)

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

    def ausgabe_bis(self, frame):
        """Wie viele Bilder des fertigen Videos liegen vor dem Master-Frame."""
        return sum(max(0, min(b, frame) - a) for a, b in self.behaltene_bereiche())

    def lieder(self):
        """Lieder aus den Markern: [(nr, titel, ausgabe_von, ausgabe_bis)] – je
        Lied vom eigenen Marker bis zum nächsten bzw. bis zum Videoende,
        ohne Ausgelassenes."""
        marker = sorted(self.marker, key=lambda m: m.bei)
        aus = []
        for i, m in enumerate(marker):
            ende = marker[i + 1].bei if i + 1 < len(marker) else self.ende_frame
            von, bis = self.ausgabe_bis(m.bei), self.ausgabe_bis(ende)
            if bis > von:
                aus.append((i + 1, m.titel, von, bis))
        return aus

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


def _laenge(teil, fps, tempo=1.0):
    """Länge eines Kamera- oder Pultton-Teils in Frames."""
    return teil.frames if isinstance(teil, Teil) else int(round(teil.dauer / tempo * fps))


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
