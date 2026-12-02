"""Hintergrundaufgaben, die parallel laufen dürfen, sofern sie sich nicht bedingen.

Jede Aufgabe hat eine Art. Was worauf warten muss:

==========  =====================================================  ==========================
Art         Beispiele                                              wartet auf
==========  =====================================================  ==========================
proxy       Vorschau-Proxies erzeugen                              andere proxy (eine ffmpeg)
export      Kdenlive-Export, Rendern (arbeiten an einer Kopie)     pultton
lesen       Import vorbereiten, analysieren, passend einfügen,     aendern, pultton
            Drift messen, Analyse anwenden (rechnen an Kopien,
            Ergebnis wird danach in den aktuellen Stand
            eingetragen)
pultton     Pultton neu schreiben                                  aendern, pultton
aendern     Pultton angleichen (skaliert alle Positionen)          aendern, lesen, pultton
==========  =====================================================  ==========================

Wartende Aufgaben starten der Reihe nach, sobald nichts mehr im Weg ist;
eine Aufgabe überholt keine frühere wartende, auf die sie warten müsste.
"""

import traceback

from PySide6.QtCore import QObject, QThread, Signal, Slot

WARTET_AUF = {
    "proxy": {"proxy"},
    "export": {"pultton"},
    "lesen": {"aendern", "pultton"},
    "pultton": {"aendern", "pultton"},
    "aendern": {"aendern", "lesen", "pultton"},
}


class _Arbeiter(QObject):
    """Führt eine Aufgabe im Hintergrund aus."""
    meldung = Signal(str)
    fortschritt = Signal(float)
    zwischen = Signal(object)          # Zwischenergebnis (z. B. ein fertiger Proxy)
    fertig = Signal(object)
    fehler = Signal(str)

    def __init__(self, aufgabe):
        super().__init__()
        self.aufgabe = aufgabe
        self.daten = None              # aus ``vorbereiten`` (beim Start im GUI-Thread erzeugt)

    def los(self):
        try:
            self.fertig.emit(self.aufgabe(self))
        except Exception as e:                      # noqa: BLE001 – Fehler gehen an die GUI
            traceback.print_exc()
            self.fehler.emit(str(e))


class Aufgabe(QObject):
    """Lebt im GUI-Thread und reicht die Signale des Arbeiters dorthin weiter."""

    def __init__(self, verwaltung, titel, art, aufgabe, danach, zwischen, fehler, vorbereiten):
        super().__init__(verwaltung)
        self.v = verwaltung
        self.titel, self.art = titel, art
        self.aufgabe, self.danach, self.bei_zwischen, self.bei_fehler = aufgabe, danach, zwischen, fehler
        self.vorbereiten = vorbereiten
        self.anteil = 0.0
        self.text = "wartet"
        self.thread = None
        self.arb = None

    def starten(self):
        self.text = "läuft"
        self.thread = QThread(self)
        self.arb = _Arbeiter(self.aufgabe)
        # Stand erst beim Start festhalten – eine wartende Aufgabe rechnet mit dem dann aktuellen Projekt
        self.arb.daten = self.vorbereiten() if self.vorbereiten else None
        self.arb.moveToThread(self.thread)
        self.thread.started.connect(self.arb.los)
        self.arb.meldung.connect(self._meldung)
        self.arb.fortschritt.connect(self._fortschritt)
        self.arb.zwischen.connect(self._zwischen)
        self.arb.fertig.connect(self._fertig)
        self.arb.fehler.connect(self._fehler)
        self.thread.start()

    def _stopp(self):
        self.thread.quit()
        self.thread.wait()

    @Slot(str)
    def _meldung(self, text):
        self.text = text
        self.v.meldung.emit(text)
        self.v.geaendert.emit()

    @Slot(float)
    def _fortschritt(self, anteil):
        self.anteil = anteil
        self.v.geaendert.emit()

    @Slot(object)
    def _zwischen(self, wert):
        if self.bei_zwischen:
            self.bei_zwischen(wert)

    @Slot(object)
    def _fertig(self, ergebnis):
        self._stopp()
        self.v._beendet(self)
        self.v.meldung.emit(f"{self.titel}: fertig")
        if self.danach:
            self.danach(ergebnis)

    @Slot(str)
    def _fehler(self, text):
        self._stopp()
        self.v._beendet(self)
        self.v.meldung.emit(f"{self.titel}: Fehler – {text}")
        if self.bei_fehler:
            self.bei_fehler(self.titel, text)


class Aufgabenverwaltung(QObject):
    geaendert = Signal()               # Anzeige erneuern
    meldung = Signal(str)              # für Statuszeile/Protokoll

    def __init__(self, parent=None):
        super().__init__(parent)
        self.laufend = []
        self.wartend = []

    def starten(self, titel, art, aufgabe, danach=None, zwischen=None, fehler=None, vorbereiten=None):
        assert art in WARTET_AUF, art
        a = Aufgabe(self, titel, art, aufgabe, danach, zwischen, fehler, vorbereiten)
        self.wartend.append(a)
        self._weiter()
        if a in self.wartend:
            hindernis = sorted({x.titel for x in self.laufend + self.wartend[:self.wartend.index(a)]
                                if x.art in WARTET_AUF[art]})
            a.text = "wartet auf: " + ", ".join(hindernis)
            self.meldung.emit(f"{titel}: {a.text}")
        self.geaendert.emit()
        return a

    def hat(self, art):
        return any(a.art == art for a in self.laufend + self.wartend)

    @property
    def aktiv(self):
        return bool(self.laufend or self.wartend)

    def _weiter(self):
        for i, a in enumerate(list(self.wartend)):
            davor = self.wartend[:self.wartend.index(a)]
            if any(x.art in WARTET_AUF[a.art] for x in self.laufend + davor):
                continue
            self.wartend.remove(a)
            self.laufend.append(a)
            a.starten()
        self.geaendert.emit()

    def _beendet(self, a):
        if a in self.laufend:
            self.laufend.remove(a)
        self._weiter()

    def alle_beenden(self):
        """Beim Schließen: auf laufende Aufgaben warten, wartende verwerfen."""
        self.wartend.clear()
        for a in list(self.laufend):
            a._stopp()
