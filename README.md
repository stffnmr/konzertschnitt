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

1. **Datei › Neues Projekt** (Projektdatei, Pultton, Kameras) oder später
   **Material › Material hinzufügen …** (Strg+I). Der Import legt alles in den
   **Korb** (linke Seitenleiste). Der erste Pultton-Teil legt die Zeitachse
   fest, sonst passiert nichts automatisch.
2. **Material analysieren** (Dateien oder eine ganze Kamera im Korb wählen):
   je Datei ein Bericht – „durchgehende Aufnahme“, „enthält vermutlich 8
   Takes“, „schließt lückenlos an … an“. Die Vorschläge (zusammenfügen,
   an diesen Stellen teilen) werden angekreuzt angewendet; die Schnitte lassen
   sich vorher in der Clip-Ansicht prüfen und verschieben.
3. **Passend einfügen** (Strg+P): per Ton bis zu drei mögliche Stellen je Clip,
   gestrichelt in der Spur (rot = überlappt). Übernehmen, nächster Treffer
   (N) oder verwerfen. „Sichere Treffer sofort platzieren“ (Material-Menü) übernimmt die besten sicheren
   ohne einzelne Nachfrage.
4. **Material ausrichten** (A), nur wenn die Automatik versagt: Clip ziehen oder bildweise mit ←/→ rücken. Die Wellenform des
   Kameratons liegt orange über dem Pultton. Clips lassen sich nicht über
   Nachbarn schieben; wer einen Clip vor den Anfang zieht, schiebt das ganze
   Projekt nach hinten. Danach wird die Vorschau einmal erneuert.
5. **Pultton-Drift prüfen** (Material-Menü), sobald Kameras platziert sind:
   wandern alle Kameras gleich (z. B. Volkstheater 2010: ~230 ppm = 0,8 s pro
   Stunde), geht die Uhr des Pultrekorders falsch. „Angleichen“ spielt den
   Pultton minimal schneller/langsamer ab, skaliert alle Lagen, Schnitte und
   Marker mit und misst automatisch platzierte Clips neu ein.
6. **Schneiden** (Wiedergabespur, Multicam, Werkzeug Schneiden, T) – siehe unten.
7. **Ausgabe:** Datei › Als Kdenlive exportieren bzw. Rendern.

Im **Protokoll** (Reiter neben dem Korb, auch `<Projekt>.cache/protokoll.txt`)
steht jede Aktion in einer Zeile.

**Aufgaben laufen parallel** (Reiter „Aufgaben“, Fortschritt in der
Statuszeile), sofern sie sich nicht bedingen: Vorschau-Proxies und Export
laufen immer nebenher; Import, Analysieren, Passend einfügen und Drift messen
warten nur, solange der Pultton geschrieben wird; „Pultton angleichen“ läuft
allein. Wartende starten von selbst. Rechnende Aufgaben arbeiten an einer
Kopie und tragen ihr Ergebnis danach in den aktuellen Stand ein – du kannst
währenddessen weiter schneiden. Solange Proxies fehlen, sind diese Clips in
der Vorschau schwarz.

**Pultton in mehreren Teilen:** Weitere Teile liegen im Korb. „Passend
einfügen“ findet ihre Lage über bereits platzierte Kameras, die über sie
laufen (sonst BWF-Zeitstempel); geht beides nicht, legt man sie beim
Ausrichten von Hand ab. Die Teile werden zu `Arbeitsdateien/Pultton_<Projekt>.wav`
verschmolzen, Lücken sind still und in der Pultton-Spur schraffiert.

**Analyse – woran sie Takes erkennt:** Zeitstempel-Sprünge in der Datei
(Aufnahmepause), harte Bildwechsel und – entscheidend – Sprünge im Versatz
des Kameratons gegen den Pultton (30-s-Fenster). Bildwechsel ohne Tonsprung
gelten als Schwenk und werden nicht vorgeschlagen. Zusammengehörende Dateien
erkennt sie an lückenlosen Zeitstempeln oder daran, dass der Ton dort
weitergeht, wo die vorige Datei endet.

**Im Terminal:** `ks neu`, `ks hinzufuegen` (in den Korb), `ks sync` (= alles
automatisch einfügen), `ks kdenlive`, `ks render`, `ks pruefen`, `ks proxy`.

## Von einer externen Platte starten (anderer Rechner)

Code und Projekt dürfen auf einer USB-Platte liegen: Alle Pfade im Projekt
sind relativ zur Projektdatei, und der Vorschau-Cache (`<projekt>.cache/`)
bleibt gültig, egal wo die Platte eingehängt ist. Gestartet wird mit

```
/media/…/konzertschnitt/starten.sh "/media/…/Projekt/projekt.json"
```

Das Skript prüft die Systempakete (libmpv, ffmpeg, libxcb-cursor0,
python3-venv) und richtet beim ersten Start auf dem jeweiligen Rechner eine
Python-Umgebung unter `~/.cache/konzertschnitt-venv` ein. Eine venv auf der
Platte selbst ginge nicht, weil sie an Einhängepfad und Python-Version des
Rechners hängt. Tempo: Beim Abspielen werden nur die kleinen Proxies gelesen,
dafür reicht jede USB-3-Platte; die Originale braucht nur Sync, Analyse und
Rendern.

## Bedienung (F1 im Programm)

**Wiedergabespur:** Über den Kameraspuren liegt die Wiedergabespur. Nur was dort
liegt, kommt ins Video; leere Abschnitte bleiben schwarz. Jede Kamera bleibt in
ihrer eigenen Spur, außer sie liegt gerade oben. Legt man einen Clip hoch, geht
der bisherige automatisch „nach Hause“ – nichts kann verrutschen.

**Ein Monitor:** Er zeigt die Spur, deren Kopf angeklickt ist. Das ist entweder die
Wiedergabespur (der fertige Schnitt, mit **V** in Videozeit) oder eine Kamera.
Tab schaltet auf das Mosaik aller Kameras um; die laufende ist dort umrahmt, und
ein Klick auf eine Kachel bedeutet „Kamera ab hier“. Welche Spur gezeigt wird,
ändert nur ein Klick auf ihren Spurkopf (links); das schaltet auch vom Mosaik
zurück auf Spur. Nur wenn bei **T** (Schnitte bearbeiten) ein Schnitt gewählt ist, teilt sich der
Monitor in Aus | Ein. Ein Doppelklick ins Video öffnet das Vollbild; die
Tastenkürzel gehen weiter, und Doppelklick oder Esc führt zurück.

**Zwei Arbeitsweisen:**

* *Multicam:* Lied abspielen und live Kameras drücken (1 … 9 oder Klick ins
  Mosaik). Jeder Wechsel setzt einen Schnitt und legt die Kamera hoch.
* *Klassisch:* beim Sichten Schnitte setzen (C am Abspielkopf oder Werkzeug Schneiden), dann
  die guten Clips per Ziehen/Doppelklick in die Wiedergabespur legen.

Danach mit **T** (Schnitte bearbeiten) jeden Schnitt bildgenau nachziehen: Schnitt
anklicken (Dreieck oder Linie), dann ziehen oder ←/→; Entf löscht ihn.

Die vollständige, immer aktuelle Liste zeigt **F1** (aus den tatsächlichen
Kürzeln erzeugt). Das Wichtigste:

| Taste / Maus | Wirkung |
|---|---|
| Leertaste · J / K / L | Abspielen/Pause · 3 s zurück und weiter / Pause / schneller |
| ← / → · Umschalt · Alt · Bild↑/↓ | 1 Bild · 5 Bilder · 1 s · 10 s (Abspielkopf bzw. gewählter Schnitt/Clip) |
| ↑ / ↓ · Strg+Bild↑/↓ | vorheriger/nächster Schnitt · vorheriges/nächstes Lied |
| Umschalt+↑/↓ · Tab | Spur wählen (Wiedergabe, Kamera 1, 2 …) · Monitor Spur ↔ Mosaik |
| Doppelklick ins Video · Umschalt+F11 | Video im Vollbild (Kürzel gehen weiter), Esc zurück |
| **1 … 9 / 0**, Klick ins Mosaik | ab hier Kamera n bzw. schwarz (auch beim Abspielen) |
| Strg+1 … 9 / Strg+0, Enter | ganzer Abschnitt: Kamera n / schwarz, gewählte Spur |
| Clip in die Wiedergabespur ziehen / doppelklicken | hoch; der alte geht nach Hause (heraus = schwarz) |
| Klick/Ziehen im Zeitlineal | Abspielkopf setzen (nur dort) – ein Klick in eine Spur ändert weder Abspielkopf noch gezeigte Spur; die gestrichelte Mauslinie zeigt die Stelle unter der Maus |
| **Werkzeuge** über der Zeitleiste | ↖ Auswahl (Esc) · ⬚ Lasso (R) · ✥ Schieben (A) · ✂ Schneiden (B) · ⇤⇥ Schnitte bearbeiten (T) · 🔍 Lupe (Z) |
| **Strg halten** + Ziehen | Hand: Zeitleiste verschieben (in jedem Werkzeug) |
| C | Schnitt am Abspielkopf (auch beim Abspielen) |
| Schneiden (B) | Klick schneidet an der Mauslinie, Mausrad/←/→ = 1 Bild |
| Lupe (Z) | Klick = näher, Rechtsklick/Umschalt+Klick = weiter weg (an der Klickstelle), Ziehen = Bereich zeigen |
| Lasso (R) | Rechteck ziehen markiert Clips (Umschalt: dazu), Klick = nur dieser Clip; markierte ziehen, ←/→, Entf |
| Entf | gewählten Schnitt bzw. Schnitt genau am Abspielkopf entfernen |
| **T** | Schnitte bearbeiten: Klick auf einen Schnitt wählt ihn (Zoom bleibt), dann ziehen oder ←/→, Entf löscht, Leertaste = ansehen, Klick daneben = abwählen |
| **A** | Werkzeug Schieben (Material ausrichten): nur hier und im Lasso lassen sich Clips bewegen (ziehen, ←/→, Ränder), Entf = zurück in den Korb, Rechtsklick: neu einmessen, teilen, … |
| Clip-Rand ziehen (Doppelpfeil) | beim Ausrichten: Clip kürzen/verlängern – das Bild bleibt synchron, nicht über Dateiende oder Nachbarn |
| S | beim Ausrichten: gewählten Clip am Abspielkopf teilen |
| Umschalt+Ziehen / Umschalt+Klick in den Spuren | beim Ausrichten: mehrere Clips markieren (Rechteck bzw. dazu/heraus) – gemeinsam ziehen oder ←/→, Entf, Umschalt+Entf; Esc hebt auf |
| Umschalt+Ziehen sonst, I / O | Zeitbereich markieren – für **Auslassen** (X, mit Schwarzblende Umschalt+X) |
| Umschalt+Entf | Clip (Zeitleiste) bzw. gewählte Dateien im Korb aus dem Projekt entfernen – die Dateien bleiben |
| Rechtsklick auf Clip | beim Ausrichten: teilen, in den Korb, entfernen, **durch andere Datei ersetzen** (z. B. reparierter Pultton, gleicher Anfang) |
| Strg+P · ✓ → ✗ am Vorschlag | passend einfügen · bestätigen / nächster Treffer (N) / zurück in den Korb |
| F2 im Korb | Clip umbenennen |
| I / O, Umschalt+Ziehen · X / Umschalt+X / U | Bereich · auslassen / mit Schwarz / wiederherstellen |
| M · Rechtsklick/Doppelklick auf Marker | Lied-Marker setzen · umbenennen/verschieben/löschen |
| Umschalt+Pos1 / Umschalt+Ende | Videoanfang / Videoende hier |
| V | Schnittvorschau (Videozeit) |
| + / − · Umschalt+Z · Strg+Mausrad | Zoom · ganzes Konzert · Zoom |
| **Esc** | stufenweise zurück: Ziehen → Auswahl → Modus |
| Strg+Z / Strg+Umschalt+Z | Rückgängig / Wiederholen (mit Meldung im Protokoll) |

Ein farbiges Band über der Zeitleiste zeigt, welcher Modus gerade gilt.
Gespeichert wird automatisch.

Hinweis Cinnamon/GNOME: Alt+Klick bzw. Alt+Ziehen gehört dort dem
Fenstermanager (Fenster verschieben). Die Lupe zoomt deshalb auch mit
Rechtsklick oder Umschalt+Klick heraus.

## Architektur

```
konzertschnitt/
  projekt.py    Datenmodell (JSON): Master-Zeitachse, Pultton- und Kamerateile mit festem Versatz,
                Schnittpunkte + oberste Kamera, Auslassungen, Marker
  medien.py     ffprobe/ffmpeg: Untersuchen (exakte Bildanzahl), Ton dekodieren, Muxen
  sync.py       Ton-Sync: Hüllkurve 100 Hz grob, GCC-PHAT 8 kHz fein, mehrere Fenster;
                Pultton-Teile anordnen und verschmelzen, Folgeteile bündig
  kdenlive.py   Export .kdenlive (Format 1.04) und Rendern mit melt
  proxy.py      Clip-Proxies je Datei und mpv-Schnittliste (Spuren live im Raster)
  gui/          PySide6: Hauptfenster, Zeitleiste, libmpv-Player
tests/          synthetisches Material mit bekannter Wahrheit; Render wird bildgenau geprüft
```

### Entscheidungen und Gründe

- **Eine Zeitachse, nur Schnittpunkte.** Clips lassen sich gar nicht aus der
  Synchronisation ziehen. „Verlängern“ heißt: Schnittpunkt verschieben.
  Schnitte gehen immer durch alle Spuren; je Abschnitt liegt höchstens eine
  Kamera in der Wiedergabespur (`kamera: null` = schwarz, Projektformat 2).
  Schnitte ohne Kamerawechsel bleiben stehen (Vorauswahl beim Sichten).
- **Ein Player auf dem Mosaik-Proxy** statt einer Multicam-Engine: Spur,
  Wiedergabe und Mosaik sind dasselbe Bild, gezoomt oder nicht. Nur beim
  Schnitte-Bearbeiten läuft ein zweiter, stummer Player für „Aus“ mit, der
  nachgeführt wird, sobald er mehr als 2 Bilder abweicht.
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
- **Ein kleiner Proxy je Datei, zusammengesetzt beim Abspielen:** Jede
  Kameradatei wird einmal klein gerechnet (480×270, Bild i = Datei-Bild i).
  mpv bekommt eine Schnittliste mit parallelen Spuren (Pultton, je Kamera
  Proxy-Stücke an ihren Lagen, Lücken schwarz) und setzt sie live im Raster
  zusammen. Platzieren, Verschieben und Teilen ändern nur die Schnittliste –
  keine Neuberechnung. Die Programmansicht ist dasselbe Bild, gezoomt, und
  kann daher nicht asynchron werden.
- Mit echtem Material testen (Mixtape 10/2026): Sync-Güte mit echten
  Kameramikros, Dauer der Proxy-Erzeugung für 2 h × 4 Kameras auf dem Laptop.
- In der GUI (auch in der Schnittvorschau) hört man an Auslassungen noch einen
  harten Sprung. Die Ton-Überblendung entsteht erst im Export/Render.
- Teile ohne brauchbaren Ton lassen sich nur manuell synchronisieren
  (Sync-Bericht, Versatz bildweise).
- Titel/Abspann nach Vorlage, Einzelexport der Lieder (Marker), Ton-Vorhören
  der Überblendung.
