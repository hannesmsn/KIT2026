# Videoplan: 2-Minuten-Projektvideo

**Anwendung: Meetings aufnehmen.** Das Gerät steht mitten auf dem Meetingtisch. Es hört, wer spricht, dreht die Kamera zu dieser Person und schreibt mit, wer was gesagt hat. Alles läuft offline, nichts verlässt den Raum.

Vier Berater-Agenten haben zuerst einen Plan erarbeitet, jeder aus einem Blickwinkel: Story & Hook, Jury, Produktion, Technik-Showcase. Dieser Plan hat ihre Ergebnisse auf die Meeting-Anwendung umgestellt. Die Regeln für Produktion, Ehrlichkeit und Ton gelten unverändert. Die Liste „Claims we must NOT make“ aus [PITCH_PLAN.md](PITCH_PLAN.md) gilt weiter, mit den Ergänzungen für Meetings weiter unten.

**Logline:** *„Ein Meeting-Recorder, der hört, wer spricht, die Kamera hindreht und mitschreibt, wer was gesagt hat. Ohne Cloud.“*

## Was davon schon live läuft

Belege stehen in `software/voice/README.md`, `software/comms/README.md` und `software/whisper/README.md`.

- **Sprachbefehl.** *„Keksimperium, start meeting“* bzw. *„Cookie Empire, start meeting“* startet das Protokoll. *„Stop meeting“* beendet es.
- **Protokoll.** Die Datei `meeting_<Datum>_<Zeit>.md` enthält pro Zeile Uhrzeit, Sprecher, Richtung und Text. Man lädt sie über die Statusseite `http://192.168.55.1:8083/` herunter. Die Sprecher werden nach der Richtung ihrer Stimme unterschieden: Liegt eine Stimme innerhalb von 25° eines bekannten Sprechers, ist es dieser Sprecher. Sonst bekommt sie den Namen „Person N“.
- **Follow speaker.** Das Deck dreht die Kamera zu der Person, die spricht.
- **Sprechblasen pro Person.** Sie stehen auf der Kameraseite `:8080`.
- **Richtungsfilter.** Whisper bekommt die Stimme aus der Richtung des Sprechers. Andere Richtungen werden um bis zu 20 dB leiser. Bei zwei Personen gleichzeitig bekommt jede einen eigenen Stream, das funktioniert aber nur teilweise (siehe Grenzen).
- **Whisper large-v3-turbo** läuft auf der GPU des Jetson, in Deutsch, Englisch oder automatisch. YOLO findet die Personen im Bild.

## Entscheidungen

| Frage | Entscheidung | Warum |
|---|---|---|
| Hook | Das Video öffnet mitten in einem Meeting. Jemand sagt *„Cookie Empire, start meeting“*, das Deck dreht sich und die erste Sprechblase erscheint. | Der Sprachbefehl zeigt in 5 s, dass das Gerät hört, versteht und reagiert. Außerdem ist er sympathisch. |
| Problem | **Vertrauliche Meetings dürfen nicht in die Cloud.** Dazu: Ein Konferenzmikro weiß nicht, wer gesprochen hat. | Beides löst das Gerät sichtbar: Offline ist der Kern der Challenge („Pull it off the cloud“), und die Zuordnung zu Sprechern zeigen die Sprechblasen und das Protokoll. |
| Aha-Moment | **Am Ende das fertige Protokoll**, mit „Person 1 / Person 2“, Uhrzeit und Text. | Das ist das Produkt. Die Sprechblasen sind nur der Weg dorthin. |
| Mehrpersonen-Tracking (`software/tracking/`) | **Nicht zeigen.** | Läuft nur in der Simulation und ist nicht live verdrahtet. Das Protokoll unterscheidet Sprecher bereits über die Richtung. |
| Gleichzeitiges Reden | **Im Video vermeiden.** Die Leute reden nacheinander. | In der Simulation landeten nur 71 % der Wörter jeder Person in ihrem eigenen Transkript. |
| 3D, Distanz, Geräuschsuche | **Weglassen.** | Sie gehören nicht zur Meeting-Story. |
| Schnitte in der Demo | **Eine ungeschnittene Einstellung von 25–30 s** im Splitscreen: links der echte Tisch mit dem Deck, rechts die Kameraseite. | Schnitte machen Juroren misstrauisch. |

## Ablauf (2:00)

| Zeit | Bild | Ton / Voiceover (Englisch) |
|---|---|---|
| **0:00–0:08** Hook | Drei Leute am Tisch, das Deck in der Mitte. A sagt *„Cookie Empire, start meeting.“* Auf dem Bildschirm erscheint *🎤 start meeting*. B fängt an zu reden, das Deck dreht sich zu B und B's Sprechblase erscheint. | Nur der Originalton, kein Voiceover |
| **0:08–0:20** Problem | Nahaufnahme vom Deck, dann ein Laptop mit irgendeinem Cloud-Upload-Symbol (generisch, keine echte Marke) | *“AI note-takers usually send your meeting to the cloud. For confidential meetings, that's a no-go. And a single conference mic doesn't know who said what. We built a meeting recorder that does both, right on the table.”* |
| **0:20–0:26** Offline | Splitscreen: links der leere WAN-Port, rechts schlägt `ping 1.1.1.1` fehl. Danach bleibt das Badge *INTERNET: OFF* im Bild. | *“No internet. Nothing leaves the room.”* |
| **0:26–0:56** Demo, ungeschnitten | Splitscreen: links das Stativ-Handy in der Totale (Tisch, drei Personen, jeweils 90–120° auseinander), rechts `:8080` in der Demo-Ansicht. Die drei reden kurz nacheinander. Das Deck dreht sich jedes Mal mit, die Sprechblase steht über dem richtigen Kopf. | Originalton vorn, Voiceover nur am Anfang: *“Whoever speaks, the camera turns to them, and their words appear above their head.”* |
| **0:56–1:10** Das Protokoll | A sagt *„Cookie Empire, stop meeting.“* Schnitt auf die Statusseite `:8083`, die Datei öffnet sich: *10:42 · Person 1 · …*, *10:42 · Person 2 · …* | *“Stop the meeting, and the minutes are ready: who said what, and when. Stored on the device, nowhere else.”* |
| **1:10–1:35** So funktioniert's | Drei Bilder, je ca. 8 s: **(1) Hören:** CAD-Orbit (`cad/assembly/out/full_assembly.glb`), die 3 Mics leuchten auf, *3 mics, 1 clock*. **(2) Wer spricht:** die Wellenfront aus `docs/sound-detection-physics.html` kommt nacheinander bei den Mics an, dazu ein Pfeil auf die Person, *direction = speaker*. **(3) Was gesagt wird:** das Live-Bild mit YOLO-Box und Sprechblase, *Whisper + YOLO on the Jetson*. Dazwischen kurz das Deck in der Hand, mit Beschriftungen: Feather, Pi, Jetson, Servo, Aus-Schalter. | *“Three microphones on one clock hear when a voice reaches each of them. That gives its direction, and the direction tells us who's talking. The mics then listen toward that person, the servo turns the camera, and a Jetson transcribes with Whisper and puts the words on the right face.”* |
| **1:35–1:47** Ehrlichkeit | Texttafel, 6 s: **Live:** Mics, Richtung, Drehung, Kamera, YOLO, Whisper, Protokoll · **Pretrained:** Whisper large-v3-turbo, YOLO26 · **Limits:** speakers told apart by where they sit; one at a time works best | *“Everything you saw is live. The models are pretrained; running them on the device is our work.”* |
| **1:47–2:00** Abschluss | Das Team am Tisch, das Deck dreht sich zu dem, der spricht. Projektname, *Built in 48 h at KA:IGNITE*. | *“It knows who's talking, it writes down what they say, and none of it leaves the room.”* |

Das Voiceover hat ca. 180 Wörter. Die Demo ist absichtlich arm an Voiceover, damit man die Leute reden hört.

## Shotliste

| # | Shot | Wie | Länge |
|---|---|---|---|
| 1 | „Cookie Empire, start meeting“, Deck dreht sich (Hook) | Stativ, Halbtotale auf den Tisch, plus OBS von `:8080` | 8 s |
| 2 | Nahaufnahme Deck, Cloud-Symbol | Handheld + generische Grafik | 6 s |
| 3 | Offline: WAN-Port und Ping | Handy-Nahaufnahme + Terminal-Aufnahme | 6 s |
| 4 | **Meeting-Demo, ungeschnitten** | Stativ-Totale + OBS von `:8080`, synchron per Klatschen | 30 s |
| 5 | „Stop meeting“ und das Protokoll auf `:8083` | OBS, die Datei im Browser bzw. Editor, gut lesbar vergrößert | 14 s |
| 6 | Orbit ums Deck mit beschrifteten Teilen | Handheld, langsam | 8 s |
| 7 | CAD-Assembly, Explosionsansicht | Bildschirmaufnahme | 5 s |
| 8 | Wellenfront, die bei den Mics ankommt | Aufnahme von `docs/sound-detection-physics.html` | 8 s |
| 9 | Team und Abschluss | Stativ | 8 s |

**Bildschirmaufnahmen** mit OBS, 1080p30, Browser im Vollbild mit 125 % Zoom. Die Kameraseite in der Demo-Ansicht aufnehmen, nicht in `/debug`, und das Transkript in der Hauptansicht anschalten.

## Das Meeting für die Demo vorbereiten

- **Sitzordnung:** drei Personen, jeweils 90–120° auseinander und 1–1,5 m vom Deck. Das Gerät unterscheidet Sprecher nach Richtung, also nie zwei Personen nebeneinander (< 25°).
- **Skript:** ein kurzes, echtes Thema, z. B. die Planung des nächsten Sprints. Jede Person sagt 1–2 Sätze, klar und nacheinander, ohne sich ins Wort zu fallen. Die Sätze vorher einmal laut proben, damit Whisper sie sauber erkennt.
- **Sprache:** Whisper vorher auf die Sprache des Meetings stellen (*„Cookie Empire, english“* bzw. *„german“*), statt `auto` zu nutzen. Bei kurzen Sätzen liegt `auto` manchmal falsch.
- **Ruhe:** Außer den drei Darstellern spricht niemand im Raum, sonst dreht sich das Deck zu dieser Person.
- **Vor dem Dreh** einmal „start meeting“ → 3 Sätze → „stop meeting“ durchspielen und prüfen, dass die Datei auf `:8083` die richtigen „Person 1/2/3“ zeigt.

## Ton

- **Voiceover getrennt aufnehmen**, nach dem Dreh: ruhige Ecke, Handy ca. 15 cm vor dem Mund.
- **Originalton der Demo voll behalten.** Hier ist das Gespräch der Inhalt. Das Voiceover nur in die Pausen legen.
- Musik höchstens im Schnitt, lizenzfrei und leise. Nie im Raum.

## Zeitplan (≤ 60 min Dreh, ≤ 60 min Schnitt)

| Min | Dreh |
|---|---|
| 0–10 | Stativ aufstellen, Sitzordnung festlegen, einen Probedurchlauf machen, OBS starten |
| 10–35 | **Shots 1, 4 und 5 als ein durchgehender Take** (start → Meeting → stop → Protokoll), 2–3 Takes |
| 35–50 | B-Roll: Shots 2, 3, 6, 7, 8 |
| 50–60 | Shot 9 und das Voiceover |

**Schnitt** in DaVinci Resolve oder CapCut: zuerst das Voiceover auf die Timeline legen, dann die Bilder darauf, dann die Splitscreens per Klatschen synchronisieren, dann Texttafeln.

**Rollen:** A dreht und bedient OBS. B und C sitzen mit einer dritten Person im Meeting. Wer frei ist, schneidet die B-Roll vor.

## Backup, falls die Demo vor der Kamera hakt

- **Ein Satz landet bei der falschen Person:** neu drehen, nicht wegschneiden.
- **Das Drehen hakt:** „no turns“ sagen und das Meeting mit stehendem Deck zeigen. Die Sprechblasen und das Protokoll funktionieren trotzdem, solange alle im Bild sitzen. Dazu die Einblendung *static*.
- **Whisper erkennt schlecht:** lauter und langsamer sprechen, die Sprache fest einstellen und den Take wiederholen.
- **Geht live gar nichts:** ein Protokoll aus einem früheren Test zeigen, mit der gut sichtbaren Einblendung *RECORDED Sa xx:xx*.

## Bloß nicht

Ergänzt zur Liste aus PITCH_PLAN:

- **„Erkennt Personen“ oder „Stimmerkennung“.** Das Gerät unterscheidet Sprecher nur nach der Richtung, aus der ihre Stimme kommt. Es weiß nicht, wer jemand ist, und kennt auch keine Namen.
- **„Trennt Leute, die gleichzeitig reden“.** Das gelingt nur teilweise.
- **„DSGVO-konform“ oder andere Rechtsaussagen.** Stattdessen: „nichts verlässt den Raum“.
- **„Echtzeit“**, solange die Latenz nicht gemessen ist.
- **Fremde im Bild.** Alle, deren Gesicht und Text im Video zu sehen sind, sind einverstanden.
- **Eine Feature-Parade.** Übersetzung, Heatmap-Einstellungen und `/debug` lenken ab. Eine Story: Meeting rein, Protokoll raus.

## Offen, das Team entscheidet

- [ ] **Sprache:** Voiceover und Meeting auf Englisch oder auf Deutsch? Das Voiceover ist auf Englisch entworfen.
- [ ] **Übersetzung zeigen?** Die Sprechblasen könnten das deutsche Meeting auf Englisch zeigen. Das ist ein starkes Bild, aber der Browser-Übersetzer läuft auf dem Laptop, nicht auf dem Jetson. Wenn ihr es zeigt, sagt das dazu.
- [ ] **PITCH_PLAN.md** ist noch auf die Geräuschsuche ausgelegt und schließt dort „mehrere Sprecher“ aus. Er muss an die Meeting-Story angepasst werden, damit Video und Live-Pitch dasselbe erzählen.
- [ ] **Abgabe:** Plattform, Deadline, Format und Länge bei den Organisatoren erfragen.
