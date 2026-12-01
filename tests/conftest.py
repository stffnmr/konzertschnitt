import shutil
from pathlib import Path

import pytest

from konzertschnitt import medien, sync
from konzertschnitt.projekt import Projekt

from . import testmaterial

DATEN = Path(__file__).parent.parent / ".testdaten"


@pytest.fixture(scope="session")
def material():
    wahrheit = testmaterial.erzeugen(DATEN)
    if not (DATEN / "Stativ.MTS").exists():
        medien.muxen(DATEN / "Stativ.MTS", [DATEN / d for d in wahrheit["kameras"]["Stativ"][0]["dateien"]])
    return DATEN, wahrheit


@pytest.fixture(scope="session")
def synchron(material):
    """Fertig synchronisiertes Projekt (einmal je Testlauf)."""
    ordner, _ = material
    arbeit = ordner / "arbeit"
    shutil.rmtree(arbeit, ignore_errors=True)
    arbeit.mkdir()
    p = Projekt.neu(ordner / "Mischpult.wav", {
        "Hand": [ordner / "Hand_H1.ts", ordner / "Hand_H2.ts"],
        "Seite": [ordner / "Seite_H1.mp4"],
        "Stativ": [ordner / "Stativ.MTS"],
    }, basis=arbeit)
    p.pfad = arbeit / "projekt.json"
    sync.projekt_synchronisieren(p, meldung=lambda *_: None)
    p.speichern()
    return p.pfad


@pytest.fixture
def projekt(synchron):
    return Projekt.laden(synchron)
