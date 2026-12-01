# Konzertschnitt

Schlanker Multicam-Editor für das Chorkonzertvideo: **einmal auf den Mischpult-Ton
synchronisieren, danach nur noch entscheiden, welche Kamera oben liegt.**
Ergebnis ist eine `.kdenlive`-Datei (Feinschliff in Kdenlive) oder direkt ein
gerendertes Video.

Status: **Prototyp** (Dezember 2026). Kern, Sync, Export und Proxy sind mit
synthetischem Material automatisch getestet, die GUI ist von Hand getestet.
Mit echtem Konzertmaterial wurde noch nichts ausprobiert.

## Einrichtung

```bash
sudo apt install libxcb-cursor0 libmpv1 ffmpeg     # libxcb-cursor0 braucht Qt ≥ 6.5
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e '.[test]'
```

Zum Rendern wird `melt` aus dem Kdenlive-Flatpak (`org.kde.kdenlive`) benutzt,
also dieselbe Engine wie in Kdenlive. Ein lokal installiertes `melt` geht auch.

## Ablauf

```bash
# 1. Projekt anlegen: jede Datei ist ein Teil und wird einzeln synchronisiert.
#    Von der Kamera gesplittete AVCHD-Folgedateien vorher zusammenfügen:
ks mux Stativ.mkv Stativ/00000.MTS Stativ/00001.MTS Stativ/00002.MTS
ks neu konzert.json --master Ton/Mischpult.wav \
    --kamera Hand Hand/H1.ts Hand/H2.ts \
    --kamera Seite Seite/H1.MTS Seite/H2.MTS \
    --kamera Stativ Stativ.mkv

# 2. Schneiden (Sync und Mosaik-Proxy starten beim ersten Öffnen automatisch)
ks gui konzert.json

# 3. Ausgabe
ks kdenlive konzert.json Schnitt.kdenlive   # Feinschliff in Kdenlive
ks render konzert.json Konzert.mp4          # oder direkt rendern
```

Weitere Befehle: `ks sync` (Kommandozeilen-Sync mit Bericht), `ks pruefen`
(Dateien nach externer Bearbeitung prüfen, `--uebernehmen`), `ks proxy`,
`ks kdenlive --rohspuren` (alle Kameras synchron und ungeschnitten, zum
Arbeiten wie bisher in Kdenlive).

## Bedienung (F1 im Programm)

Über der Zeitleiste liegt die Bedienleiste: Transport, Zeitanzeige,
Schnittwerkzeuge, Ansicht (Mosaik/Programm/Vorschau) und Zoom.

| Taste | Wirkung |
|---|---|
| Leertaste | Abspielen/Pause |
| **1 … 9** | ab hier Kamera n oben (Schnitt durch alle Spuren, geht auch beim Abspielen) |
| Strg+1 … 9 / Doppelklick auf Kamerazeile | Kamera für den ganzen Abschnitt |
| C / Entf | Schnitt setzen / entfernen |
| Schnittlinie ziehen | Clip verlängern/kürzen, bleibt synchron |
| I, O oder Umschalt+Ziehen, dann **X** | Bereich auslassen, Ton wird übergeblendet |
| Umschalt+X | auslassen mit Schwarzblende (Halbzeit) |
| U | Auslassung wiederherstellen |
| [ / ] | Videoanfang/-ende |
| M | Lied-Marker (werden Guides in Kdenlive) |
| F2 / F3 / V | Mosaik / Programm / **Schnittvorschau** (nur das fertige Video: Zeitleiste ohne Auslassungen, lückenlose Wiedergabe, Schwarzblenden) |
| Tab | Mosaik ↔ Programm |
| Mausrad, mittlere Maustaste ziehen, Bildlaufleiste | Zeitleiste verschieben |
| Strg+Mausrad, + / −, Zoomregler, Strg+0 | Zoom, ganzes Konzert |
| ←/→, Umschalt, Alt | 1 Bild, 1 s, 10 s |
| Strg+Z / Strg+Umschalt+Z | Rückgängig/Wiederholen |

Gespeichert wird automatisch.

## Architektur

```
konzertschnitt/
  projekt.py    Datenmodell (JSON): Master-Zeitachse, Teile mit festem Versatz,
                Schnittpunkte + oberste Kamera, Auslassungen, Marker
  medien.py     ffprobe/ffmpeg: Untersuchen (exakte Bildanzahl), Ton dekodieren, Muxen
  sync.py       Ton-Sync: Hüllkurve 100 Hz grob, GCC-PHAT 8 kHz fein, mehrere Fenster
  kdenlive.py   Export .kdenlive (Format 1.04) und Rendern mit melt
  proxy.py      Mosaik-Proxy (alle Kameras im quadratischen Raster + Master-Ton)
  gui/          PySide6: Hauptfenster, Zeitleiste, libmpv-Player
tests/          synthetisches Material mit bekannter Wahrheit; Render wird bildgenau geprüft
```

### Entscheidungen und Gründe

- **Eine Zeitachse, nur Schnittpunkte.** Clips lassen sich gar nicht aus der
  Synchronisation ziehen. „Verlängern“ heißt: Schnittpunkt verschieben.
  Ein Verschieben gegen den Ton (Slip) gibt es nicht, weil es praktisch nie
  vorkommt. Falls doch, kann es später als Versatz pro Abschnitt dazukommen.
- **JSON ist die Wahrheit, `.kdenlive` wird erzeugt.** Empfehlung: Feinschliff
  (Titel, Abspann, Grading) in einer eigenen `Final.kdenlive`, in die
  `Schnitt.kdenlive` als Clip eingebunden wird. Dann überlebt der
  Feinschliff ein erneutes Exportieren, solange die Länge gleich bleibt.
- **Kdenlive-Format 1.04** statt 1.1: einfacher (keine Sequenzen). Kdenlives
  eigene Testsuite enthält 1.04-Dateien, und Kdenlive 25.08 öffnet und rendert
  die erzeugten Dateien (getestet).
- **MPEG-TS wird nach MKV umverpackt** (verlustfrei, in `Arbeitsdateien/`,
  Originale bleiben unberührt). MLT/Kdenlive springt in `.ts`/`.MTS` nicht
  bildgenau: Im Test landeten Schnitte bis zu 9 Bilder zu spät. Abschalten
  mit `ks neu --original`.
- **Bildanzahl wird gezählt**, nicht aus der Dauer geschätzt. Die Schätzung
  lag im Test um 1 Bild daneben.
- **Master-Ton schachbrettartig auf zwei Spuren** (Master A/B) mit
  fadein/fadeout-Effekten. So gibt es an jeder Auslassung eine echte
  Überblendung, die in Kdenlive sichtbar und änderbar bleibt.
- **Kameraton standardmäßig stumm.** Er läuft durchgehend auf eigener Spur und
  lässt sich pro Kamera einschalten (Lautsprecher im Spurkopf), z. B. für
  Applaus. Lautstärke in den Projekteinstellungen.
- **Ton wird extern gemischt:** Die gemischte WAV ersetzt den Master. Bei
  gleicher Länge wird sie übernommen (`ks pruefen --uebernehmen` bzw.
  Sync › Dateien prüfen). Dasselbe gilt für extern bearbeitete Kameradateien
  mit gleicher Bildanzahl. Der Versatz bezieht sich auf das erste Bild, nicht
  auf Zeitstempel, deshalb stört Neukodieren nicht.
- **Mosaik-Proxy statt Multicam-Ansicht:** Es wird nur ein kleines Video
  dekodiert. Die Programmansicht ist derselbe Proxy, gezoomt, und kann daher
  nicht asynchron werden.

## Bekannte Grenzen / nächste Schritte

- Mit echtem Material testen (Mixtape 10/2026): Sync-Güte mit echten
  Kameramikros, Dauer der Proxy-Erzeugung für 2 h × 4 Kameras auf dem Laptop.
- In der GUI (auch in der Schnittvorschau) hört man an Auslassungen noch einen
  harten Sprung. Die Ton-Überblendung entsteht erst im Export/Render.
- Teile ohne brauchbaren Ton lassen sich nur manuell synchronisieren
  (Sync-Bericht, Versatz bildweise).
- Titel/Abspann nach Vorlage, Einzelexport der Lieder (Marker), Ton-Vorhören
  der Überblendung.
