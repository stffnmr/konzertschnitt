# Konzertschnitt

Schlanker Multicam-Editor für das Chorkonzertvideo: **einmal auf den Mischpult-Ton
synchronisieren, danach nur noch entscheiden, welcher Clip in der Wiedergabespur liegt.**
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

**In der Oberfläche:** Datei › Neues Projekt (Projektdatei, Pultton, Kameras) –
später jederzeit **Datei › Material hinzufügen …** (Strg+I) für weitere
Pultton-Teile, neue Kameras oder weitere Teile einer Kamera. Schnitte bleiben
dabei erhalten. Sync und Mosaik-Proxy laufen danach automatisch.

**Im Terminal:**

```bash
# 1. Projekt anlegen: jede Datei ist ein Teil und wird einzeln synchronisiert
ks neu konzert.json --master Ton/Pult_1a.wav Ton/Pult_1b.wav Ton/Pult_2.wav \
    --kamera Hand Hand/H1.ts Hand/H2.ts \
    --kamera Seite Seite/H1.MTS Seite/H2.MTS \
    --kamera Stativ Stativ/00000.MTS Stativ/00001.MTS Stativ/00002.MTS

# später ergänzen
ks hinzufuegen konzert.json --kamera Totale Totale/*.MP4 --master Ton/Zugabe.wav

# 2. Schneiden (Sync und Mosaik-Proxy starten beim ersten Öffnen automatisch)
ks gui konzert.json

# 3. Ausgabe
ks kdenlive konzert.json Schnitt.kdenlive   # Feinschliff in Kdenlive
ks render konzert.json Konzert.mp4          # oder direkt rendern
```

**Pultton in mehreren Teilen:** Jeder Kamerateil wird gegen jeden
Pultton-Teil synchronisiert. Läuft eine Kamera über eine Trennstelle, ist
deren Abstand damit auf unter 1 ms bekannt – „lückenlos“, „Lücke 3,2 s“ oder
„Überlappung“. Ohne überbrückende Kamera hilft der BWF-Zeitstempel der WAV,
sonst wird mit 2 s Pause geschätzt (dann hängt im Bild ohnehin nichts über
die Stelle zusammen). Die Teile werden zu `Arbeitsdateien/Pultton_<Projekt>.wav`
verschmolzen, Lücken sind still und in der Master-Spur schraffiert. Kommt
nachträglich Pultton *vor* den bisherigen Anfang, rückt das ganze Projekt
bildgenau nach hinten. Die Messung steht im Sync-Bericht.

**Von der Kamera gesplittete Aufnahmen** (AVCHD 00000.MTS, 00001.MTS …) einfach
alle als Teile importieren: Folgeteile werden nach dem Sync bündig gesetzt,
ohne Lücke oder Doppelbild. `ks mux` ist dafür nicht mehr nötig.

Weitere Befehle: `ks sync` (Kommandozeilen-Sync mit Bericht), `ks pruefen`
(Dateien nach externer Bearbeitung prüfen, `--uebernehmen`), `ks proxy`,
`ks kdenlive --rohspuren` (alle Kameras synchron und ungeschnitten, zum
Arbeiten wie bisher in Kdenlive).

## Bedienung (F1 im Programm)

**Wiedergabespur:** Über den Kameraspuren liegt die Wiedergabespur. Nur was dort
liegt, kommt ins Video; leere Abschnitte bleiben schwarz. Jede Kamera bleibt in
ihrer eigenen Spur, außer sie liegt gerade oben. Legt man einen Clip hoch, geht
der bisherige automatisch „nach Hause“ – nichts kann verrutschen.

**Zwei Monitore:** rechts das Programm (Inhalt der Wiedergabespur), links die
Quelle: Mosaik aller Kameras (Klick auf eine Kachel = Kamera ab hier) oder die
gewählte Spur.

**Zwei Arbeitsweisen:**

* *Multicam:* Lied abspielen und live Kameras drücken (1 … 9 oder Klick ins
  Mosaik). Jeder Wechsel setzt einen Schnitt und legt die Kamera hoch.
* *Klassisch:* beim Sichten Schnitte setzen (Strg halten + Klick oder C), dann
  die guten Clips per Ziehen/Doppelklick in die Wiedergabespur legen.

Danach mit **T** (Schnitte bearbeiten) jeden Schnitt bildgenau nachziehen.

| Taste / Maus | Wirkung |
|---|---|
| Leertaste | Abspielen/Pause |
| **1 … 9**, Klick ins Mosaik | ab hier Kamera n in der Wiedergabe (Schnitt, auch beim Abspielen); dieselbe Kamera nochmal = nichts |
| 0 | ab hier schwarz (Kamera geht nach Hause) |
| Strg+1 … 9, Enter | Kamera n bzw. gewählte Spur für den ganzen Abschnitt |
| Clip in die Wiedergabespur ziehen / doppelklicken | kommt hoch, der alte geht nach Hause |
| Clip aus der Wiedergabespur ziehen / doppelklicken | nach Hause (schwarz) |
| Klick auf Spurkopf oder Clip, ↑/↓ | Spur wählen (Quellmonitor) |
| **Strg halten** | Schnittmodus, Zeiger „\|“: Klick in die Zeitleiste oder C = Schnitt am Abspielkopf |
| **Strg+Alt halten** | eigene Schnittmarke folgt der Maus bildgenau (Mausrad: 1 Bild), Monitore zeigen ihr Bild; Klick oder C = Schnitt dort. Loslassen → zurück zum Abspielkopf |
| C / Entf | Schnitt setzen / entfernen |
| **T** (Esc beendet) | Schnitte bearbeiten: Anfasser über der Wiedergabespur ziehen oder anklicken; ←/→ 1 Bild, Umschalt 5, Alt 1 s; Strg+←/→ anderer Schnitt; Leertaste spielt 2 s davor bis 2 s danach; Quelle = letztes Bild davor („Aus“), Programm = erstes danach („Ein“) |
| I, O oder Umschalt+Ziehen, dann **X** | Bereich auslassen, Ton wird übergeblendet |
| Umschalt+X | auslassen mit Schwarzblende (Halbzeit) |
| U | Auslassung wiederherstellen |
| [ / ] | Videoanfang/-ende |
| M | Lied-Marker (werden Guides in Kdenlive) |
| F2 / F3 / Tab | Quelle: Mosaik / gewählte Spur / umschalten |
| V | Schnittvorschau: Zeitleiste und Wiedergabe in der Zeit des fertigen Videos (lückenlos, Schwarzblenden) |
| Mausrad, mittlere Maustaste ziehen, Bildlaufleiste | Zeitleiste verschieben |
| Strg+Mausrad, + / −, Zoomregler, Strg+0 | Zoom, ganzes Konzert |
| ←/→, Umschalt, Alt | 1 Bild, 1 s, 10 s |
| Strg+Z / Strg+Umschalt+Z | Rückgängig/Wiederholen |

Gespeichert wird automatisch. Ansicht › Quellmonitor zeigen schaltet den
zweiten Player ab, falls der Rechner zu langsam ist.

Hinweis Cinnamon/GNOME: Alt+Ziehen verschiebt dort Fenster, Strg+Alt+←/→
wechselt die Arbeitsfläche. Die Schnittmarke wird deshalb mit Maus und Mausrad
bewegt; statt Strg+Alt+Klick geht immer auch C.

## Architektur

```
konzertschnitt/
  projekt.py    Datenmodell (JSON): Master-Zeitachse, Pultton- und Kamerateile mit festem Versatz,
                Schnittpunkte + oberste Kamera, Auslassungen, Marker
  medien.py     ffprobe/ffmpeg: Untersuchen (exakte Bildanzahl), Ton dekodieren, Muxen
  sync.py       Ton-Sync: Hüllkurve 100 Hz grob, GCC-PHAT 8 kHz fein, mehrere Fenster;
                Pultton-Teile anordnen und verschmelzen, Folgeteile bündig
  kdenlive.py   Export .kdenlive (Format 1.04) und Rendern mit melt
  proxy.py      Mosaik-Proxy (alle Kameras im quadratischen Raster + Master-Ton)
  gui/          PySide6: Hauptfenster, Zeitleiste, libmpv-Player
tests/          synthetisches Material mit bekannter Wahrheit; Render wird bildgenau geprüft
```

### Entscheidungen und Gründe

- **Eine Zeitachse, nur Schnittpunkte.** Clips lassen sich gar nicht aus der
  Synchronisation ziehen. „Verlängern“ heißt: Schnittpunkt verschieben.
  Schnitte gehen immer durch alle Spuren; je Abschnitt liegt höchstens eine
  Kamera in der Wiedergabespur (`kamera: null` = schwarz, Projektformat 2).
  Schnitte ohne Kamerawechsel bleiben stehen (Vorauswahl beim Sichten).
- **Zwei Player auf demselben Mosaik-Proxy** statt einer Multicam-Engine: Der
  Quellmonitor ist stumm und wird nachgeführt, sobald er mehr als 2 Bilder
  vom Programm abweicht.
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
  dekodiert (je Monitor einmal). Eine einzelne Kamera ist derselbe Proxy,
  gezoomt, und kann daher nicht asynchron werden.

## Bekannte Grenzen / nächste Schritte

- Mit echtem Material testen (Mixtape 10/2026): Sync-Güte mit echten
  Kameramikros, Dauer der Proxy-Erzeugung für 2 h × 4 Kameras auf dem Laptop.
- In der GUI (auch in der Schnittvorschau) hört man an Auslassungen noch einen
  harten Sprung. Die Ton-Überblendung entsteht erst im Export/Render.
- Teile ohne brauchbaren Ton lassen sich nur manuell synchronisieren
  (Sync-Bericht, Versatz bildweise).
- Titel/Abspann nach Vorlage, Einzelexport der Lieder (Marker), Ton-Vorhören
  der Überblendung.
