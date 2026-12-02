"""Kommandozeile: ks <befehl> …

  ks neu projekt.json --master Pult1.wav Pult2.wav --kamera Hand Hand/*.ts --kamera Stativ Stativ/*.MTS
  ks hinzufuegen projekt.json [--master Pult3.wav] [--kamera Seite Seite/*.MTS]
  ks mux Stativ.mkv Stativ/00000.MTS Stativ/00001.MTS
  ks sync projekt.json [--alle]
  ks pruefen projekt.json
  ks kdenlive projekt.json Schnitt.kdenlive
  ks proxy projekt.json
  ks render projekt.json Konzert.mp4
  ks gui [projekt.json]
"""

import argparse
import sys
from pathlib import Path


def _neu(a):
    from .projekt import Projekt
    ziel = Path(a.projekt)
    if ziel.exists():
        sys.exit(f"{ziel} existiert schon")
    kameras = {}
    for name, *dateien in a.kamera:
        if not dateien:
            sys.exit(f"Kamera {name}: keine Dateien")
        kameras[name] = dateien
    p = Projekt.neu(a.master, kameras, basis=ziel.resolve().parent, umverpacken=not a.original)
    p.pfad = ziel.resolve()
    p.speichern()
    print(f"{ziel}: {len(p.kameras)} Kameras, {sum(len(k.teile) for k in p.kameras)} Teile, "
          f"{p.fps} fps, {p.breite}×{p.hoehe}, Pultton {len(p.master.teile)} Teil(e)"
          + (" – werden beim Sync angeordnet und verschmolzen" if len(p.master.teile) > 1 else ""))


def _hinzufuegen(a):
    from .projekt import Projekt
    p = Projekt.laden(a.projekt)
    kameras = {name: dateien for name, *dateien in (a.kamera or [])}
    n = p.material_hinzufuegen(a.master or [], kameras, umverpacken=not a.original)
    p.speichern()
    print(f"{len(n)} neue Teile im Korb – jetzt „ks sync {a.projekt}“ (oder in der GUI einfügen)")


def _mux(a):
    from . import medien
    medien.muxen(a.ziel, a.teile)
    print(f"{a.ziel}: {medien.untersuchen(a.ziel).frames} Bilder")


def _sync(a):
    from . import sync
    from .projekt import Projekt
    p = Projekt.laden(a.projekt)
    sync.projekt_synchronisieren(p, nur_fehlende=not a.alle)
    p.speichern()


def _pruefen(a):
    from .projekt import Projekt
    p = Projekt.laden(a.projekt)
    fehler = False
    for datei, status, text in p.dateien_pruefen():
        if status != "ok":
            print(f"{status:10s} {datei}  {text}")
            fehler |= status in ("fehlt", "laenge")
    for k in p.kameras:
        for t in k.teile:
            if t.versatz is None:
                print(f"{'unsynchron':10s} {k.name}: {t.datei}")
    for von, bis, kam in p.luecken():
        print(f"{'lücke':10s} {kam} hat kein Material {von / p.fps:.2f}–{bis / p.fps:.2f} s")
    if a.uebernehmen:
        p.aenderungen_uebernehmen()
        p.speichern()
    sys.exit(1 if fehler else 0)


def _kdenlive(a):
    from . import kdenlive
    from .projekt import Projekt
    p = Projekt.laden(a.projekt)
    kdenlive.exportieren(p, a.ziel, rohspuren=a.rohspuren)
    print(f"{a.ziel} geschrieben")


def _proxy(a):
    from . import proxy
    from .projekt import Projekt
    p = Projekt.laden(a.projekt)
    if a.neu:
        for d in proxy.dateien(p):
            proxy.clip_pfad(p, d).unlink(missing_ok=True)
    neu = proxy.alle_erzeugen(p)
    print(f"{len(neu)} Vorschau-Proxy(s) erzeugt, {len(proxy.dateien(p))} vorhanden")


def _render(a):
    from . import kdenlive
    from .projekt import Projekt
    p = Projekt.laden(a.projekt)
    kdenlive.rendern(p, a.ziel, vorschau=a.vorschau)


def _gui(a):
    from .gui.hauptfenster import starten
    starten(a.projekt)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ks", description="Konzertschnitt – Multicam-Schnitt fürs Chorkonzert")
    sub = ap.add_subparsers(dest="befehl", required=True)

    s = sub.add_parser("neu", help="Projekt anlegen")
    s.add_argument("projekt")
    s.add_argument("--master", nargs="+", required=True,
                   help="Pultton, eine oder mehrere Dateien (werden angeordnet und verschmolzen)")
    s.add_argument("--kamera", nargs="+", action="append", required=True,
                   metavar=("NAME", "DATEI"), help="Kameraname und Dateien (jede Datei = ein Teil)")
    s.add_argument("--original", action="store_true",
                   help="MPEG-TS nicht nach MKV umverpacken (Kdenlive springt darin nicht bildgenau!)")
    s.set_defaults(f=_neu)

    s = sub.add_parser("hinzufuegen", help="Pultton-Teile oder Kameras/Kamerateile nachträglich hinzufügen")
    s.add_argument("projekt")
    s.add_argument("--master", nargs="+", help="weitere Pultton-Dateien")
    s.add_argument("--kamera", nargs="+", action="append", metavar=("NAME", "DATEI"),
                   help="Kameraname (neu oder vorhanden) und Dateien")
    s.add_argument("--original", action="store_true")
    s.set_defaults(f=_hinzufuegen)

    s = sub.add_parser("mux", help="Dateien einer durchgehenden Aufnahme verlustfrei zusammenfügen")
    s.add_argument("ziel")
    s.add_argument("teile", nargs="+")
    s.set_defaults(f=_mux)

    s = sub.add_parser("sync", help="Teile auf den Master synchronisieren")
    s.add_argument("projekt")
    s.add_argument("--alle", action="store_true", help="auch schon synchrone Teile neu")
    s.set_defaults(f=_sync)

    s = sub.add_parser("pruefen", help="Dateien (externe Bearbeitung), Sync und Lücken prüfen")
    s.add_argument("projekt")
    s.add_argument("--uebernehmen", action="store_true", help="geänderte Dateien gleicher Länge übernehmen")
    s.set_defaults(f=_pruefen)

    s = sub.add_parser("kdenlive", help=".kdenlive-Datei erzeugen")
    s.add_argument("projekt")
    s.add_argument("ziel")
    s.add_argument("--rohspuren", action="store_true",
                   help="statt Schnitt alle Kameras komplett und synchron auf ihre Spuren legen")
    s.set_defaults(f=_kdenlive)

    s = sub.add_parser("proxy", help="Vorschau-Proxies (einer je Kameradatei) erzeugen")
    s.add_argument("projekt")
    s.add_argument("--neu", action="store_true")
    s.set_defaults(f=_proxy)

    s = sub.add_parser("render", help="Fertiges Video rendern (melt, ohne Kdenlive-Oberfläche)")
    s.add_argument("projekt")
    s.add_argument("ziel")
    s.add_argument("--vorschau", action="store_true", help="schnell und klein")
    s.set_defaults(f=_render)

    s = sub.add_parser("gui", help="Schnittfenster öffnen")
    s.add_argument("projekt", nargs="?")
    s.set_defaults(f=_gui)

    a = ap.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
