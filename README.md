# audiopi-voice

Offline-Sprachassistent für den Raspberry Pi: Wake-Word **„computer“**,
Spracherkennung mit [Vosk](https://alphacephei.com/vosk/), Sprachausgabe mit
[Piper](https://github.com/OHF-Voice/piper1-gpl) (Rückfall: espeak-ng).
Liest BTHome-Sensoren über Shelly-BLE-Observer, schaltet Shelly-Schalter
(mit Sicherheitsrückfrage und Sperrliste), hat Timer, Wecker, Wetter, Radio,
Nachrichten, Wikipedia und ist über Skills erweiterbar.

Entwickelt auf einem Raspberry Pi Zero 2 W (512 MB RAM) mit ReSpeaker/seeed
2-Mic HAT unter Raspbian 10 (Buster, 32 Bit, Python 3.7) – alles ist auf
wenig RAM und eine schonend beschriebene microSD ausgelegt.

> **Erster Start dauert:** Vosk-Modell laden, Piper starten, Netz nach
> Shellys durchsuchen und den Sprach-Cache aufbauen braucht auf einem kleinen
> Pi eine Weile. Fertig ist er, wenn er „Initialisierung abgeschlossen, ich
> bin empfangsbereit“ sagt. Spätere Starts gehen deutlich schneller.

## Funktionen

- **Zweistufige Erkennung** wie bei Alexa: „computer“ → Signalton, blaue LED,
  6 s Zuhörfenster → Befehl. Am Stück gesprochen geht auch.
- **Tolerante Befehle**: Wortreihenfolge egal, Füllwörter am Rand werden
  ignoriert, fehlende Wörter ergänzt („temperatur garage“), bei
  Mehrdeutigkeit fragt der Assistent nach.
- **Vorrang-Befehle** wie „stopp“ greifen überall im Satz.
- **Frei-Befehle** für unbekannte Wörter („ente abspielen“): der Satz wird
  ohne Grammatik nacherkannt.
- **BTHome-Sensoren** (eigene ESP32/BME280/Metriful usw.), automatisch
  gefunden über alle Shellys im Netz, die BTHome-Geräte angelernt haben.
- **Shelly-Schalter** (Gen2+): werden automatisch gefunden und mit ihrem
  Namen aus der Shelly-App angesprochen. Schalten **immer mit
  Sicherheitsrückfrage** („Zum Einschalten sag: ja einschalten“), Zustand
  vorher und nachher wird angesagt, Leistung und Tagesverbrauch bei
  Geräten mit Strommessung. Sperrliste `switch_locks.json` pro Schalter
  (nur ein, nur aus, gesperrt). Umbenennen und neue IP-Adressen werden
  erkannt.
- **Ansagen unterbrechen**: „stopp“ beendet auch eine laufende Ansage.
- **Ruhezeit**: täglich feste Zeit (Standard 00:00–05:00) ohne Zuhören und
  Ansagen; Wecker und Timer klingeln trotzdem. Dazu „schlafe für …“.
- **Selbstschutz**: bei RAM-Knappheit oder wiederholtem Piper-Ausfall
  startet der Dienst in einer Ruhephase selbst neu.
- **Sicherung** der Konfiguration in `backup/`, Wiederherstellen per
  `tools/config-restore.sh`; `tools/sd-protect.sh` verringert
  Schreibzugriffe auf die microSD.
- **Strenge Wake-Word-Prüfung**: „computer“ gilt nur als erstes Wort,
  mit Mindestsicherheit (`wake_min_conf`) und Mindestpegel
  (`wake_min_level`); ähnlich klingende Ausweichwörter (`wake_decoys`)
  fangen Fehlerkennungen ab, Befehle brauchen `command_min_conf`. Jeder
  Kandidat steht als „Wake-Kandidat: … conf=… pegel=…“ im Log – damit
  lassen sich die Schwellen an den Raum anpassen.
- **Während Radio/Audio läuft** hört der Assistent nur auf „computer“
  (und „computer stopp“) – mit einem kleinen eigenen Erkenner statt der
  vollen Befehlsliste: weniger CPU, kein Wortsalat aus dem Lautsprecher,
  strengere Sicherheit (`playback_wake_conf`, 0,95). Das Wake-Word allein
  hält die Wiedergabe **nicht** an: Es öffnet ein stilles Fenster (LED
  blau, kein Ton, `playback_window` 5 s). Erst ein **exakter** Befehl, bei
  dem jedes Wort sicher erkannt ist (`playback_command_conf`, 0,9), hält
  sie an, wird ausgeführt, danach geht es weiter (Podcasts an derselben
  Stelle). Sonst schließt das Fenster still – ein „computer“ aus dem
  Lautsprecher unterbricht nichts. Frei-Befehle („… abspielen“, „was ist
  …“) gehen während der Wiedergabe nicht.
  Optional ein Mindestabstand zum Grundpegel der Wiedergabe
  (`playback_wake_margin`, Standard aus).
- **Wiedergabe-Diagnose**: Warnungen und Fehler von mpv stehen im Log;
  bricht eine Wiedergabe kurz nach dem Start ab, sagt der Assistent
  „Wiedergabe fehlgeschlagen.“
- **Schnelles Satzende**: eigene Erkennung – ändert sich das
  Zwischenergebnis nicht mehr und ist es `endpoint_silence` Sekunden
  (0,35) still, wird der Satz sofort abgeschlossen statt auf Vosk zu warten.
- **Selbstheilung**: kein Netz → rote LED, Neuversuch jede Minute.
- **Sprach-Cache**: feste Ansagen, Sensor-Bausteine und Messwerte werden
  vorberechnet. Messwerte („3, Grad Celsius“) werden mit kurzer Pause davor
  und etwas langsamer gesprochen (`speech_pause`, `number_pause`,
  `number_rate`).
- **Hardware-Erkennung**: Mikrofon, Lautstärkeregler und LEDs automatisch.

## Befehle (Auswahl)

| Befehl | Wirkung |
|---|---|
| `befehle listen` / `skills listen` / `sensoren listen` | Übersichten |
| `<ort> <messwert>`, z. B. `sensor garage temperatur` | Sensorwert |
| `sensoren aktualisieren` / `sensoren suchen` | Observer neu abfragen / Netz durchsuchen |
| `lauter`, `leiser`, `lautstärke eins … zehn`, `lautstärke` | Lautstärke |
| `stopp` | beendet alles, was gerade läuft – auch mitten in einer Ansage (ohne Wake-Word; `barge_in`, Mindestsicherheit `barge_in_conf` gegen das eigene Echo) |
| `liste schalter`, `liste schalter an\|aus` | Shelly-Schalter mit Zustand bzw. nur die an/aus |
| `<schalter> an\|aus\|umschalten` | schaltet nach Sicherheitsrückfrage („Zum Einschalten sag: ja einschalten“), Zustand vorher und nachher wird angesagt |
| `<schalter> status` | Zustand ansagen |
| `<schalter> leistung`, `<schalter> verbrauch` | aktuelle Leistung in Watt bzw. Verbrauch heute (nur Schalter mit Strommessung, z. B. Mini 1PM G3) |
| `schalter suchen` | Netz neu durchsuchen, neue/weggefallene Schalter ansagen |
| `wie spät ist es`, `welcher tag ist heute` | Uhrzeit, Datum |
| `timer [für] <n> minuten` (1–60), `timer status`, `timer abbrechen` | Timer; klingelt bis `stopp` (max. 60 s) |
| `wecker <stunde> uhr [<minute>]` (5er-Schritte), `wecker status`, `wecker aus` | Wecker, übersteht Neustart; optional Radio statt Klingeln (`alarm_clock.radio`) |
| `sonnenaufgang`, `sonnenuntergang` | offline berechnet für den Heimatort |
| `nachrichten` | neueste „tagesschau in 100 Sekunden“ (Feed in `news.feed`, Lautstärke in `news.volume` änderbar) |
| `programm neu starten`, `system neu starten` | nach Rückfrage („ja neustarten“): Dienst bzw. Pi neu starten |
| `hallo`, `guten morgen/tag/abend` | Begrüßung, „guten …“ passend zur Uhrzeit |
| `schlafe [für] <n> minuten` (1–60), `schlafe` (10 min) | Mikrofon für die Zeit physisch aus; früher wecken nur per Neustart (feste tägliche Zeit: siehe Ruhezeit) |
| `wetter <ort> [morgen\|übermorgen]`, z. B. `wetter dessau morgen` | Wetter (Open-Meteo), immer mit Ort |
| `radio <sender>`, `radio`, `radio aus` | Internetradio (radio.garden) |
| `<wort> abspielen` | Audiodatei aus `audio/` oder von Wikimedia Commons |
| `was ist <begriff>`, `wer ist <name>` | die ersten zwei Sätze aus der deutschen Wikipedia (Begriff frei erkannt) |
| `wer bist du`, `info` | Selbstauskunft und Systemstatus |

## Installation

```bash
sudo apt install python3-pyaudio espeak-ng mpv avahi-utils python3-spidev
pip3 install vosk requests
sudo raspi-config nonint do_spi 0        # nur für die LEDs des HAT

git clone https://github.com/raz0rsedge1975/audiopi-voice.git ~/voice
cd ~/voice
```

**Vosk-Modell** (deutsch, klein) nach `model/` entpacken:

```bash
wget https://alphacephei.com/vosk/models/vosk-model-small-de-0.15.zip
unzip vosk-model-small-de-0.15.zip && mv vosk-model-small-de-0.15 model
```

**Piper-Stimme** nach `voices/`:

```bash
mkdir -p voices && cd voices
wget https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/kerstin/low/de_DE-kerstin-low.onnx
wget https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/kerstin/low/de_DE-kerstin-low.onnx.json
cd ..
```

**Piper-Binary** nach `~/piper/`:

```bash
cd ~ && wget https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_armv7l.tar.gz
tar xzf piper_linux_armv7l.tar.gz
```

Auf **Raspbian Buster** ist die glibc zu alt für das Binary. Dann die
Bibliotheken aus Debian Bookworm nur entpacken (nicht installieren) und über
`tools/piper-run` starten:

```bash
cd ~/piper && mkdir -p glibc debs
wget -qO- http://deb.debian.org/debian/dists/bookworm/main/binary-armhf/Packages.gz | gunzip \
  | awk '/^Package: /{p=$2} /^Filename: /{if(p=="libc6"||p=="libstdc++6"||p=="libgcc-s1") print $2}' \
  | while read f; do wget -q -P debs "http://deb.debian.org/debian/$f"; done
for d in debs/*.deb; do dpkg-deb -x "$d" glibc; done
cp ~/voice/tools/piper-run ~/piper/ && chmod +x ~/piper/piper-run
```

Auf neueren Systemen kann in `config.json` stattdessen direkt
`"piper_binary": "~/piper/piper"` stehen.

**Start:**

```bash
cd ~/voice && python3 voice_commands.py
```

### Sperrliste für Schalter (`switch_locks.json`)

Wird beim ersten Start automatisch mit allen gefundenen Shelly-Schaltern
angelegt (nicht im Repository). Pro Schalter (Schlüssel = Shelly-ID +
Komponente, bleibt beim Umbenennen gleich) lässt sich festlegen, was per
Sprache erlaubt ist:

```json
{
  "_note": "mode: switchable | on_only | off_only | blocked",
  "switches": {
    "shelly1minig3-a8032ab12345/switch:0": {
      "name": "schalter heizung garage",
      "mode": "on_only"
    }
  }
}
```

| `mode` | per Sprache |
|---|---|
| `switchable` | ein und aus (Standard für neue Schalter) |
| `on_only` | nur einschalten (z. B. Geräte, die nach Stromtrennung nicht wieder ins WLAN finden) |
| `off_only` | nur ausschalten |
| `blocked` | gar nicht schalten |

Status abfragen geht immer. Änderungen gelten ohne Neustart. Unbekannter
Wert = `blocked`; ist die Datei kein gültiges JSON, wird nicht geschaltet
und die Datei nicht überschrieben.

### Sicherung der Konfiguration

`config.json`, `skills.json` und `switch_locks.json` werden beim Start und
vor jeder automatischen Änderung nach `backup/` gesichert – nur wenn sich
der Inhalt geändert hat, je Datei die letzten 10 Fassungen. Ist
`config.json` beim Start kein gültiges JSON, wird die letzte gültige
Sicherung genutzt (die Datei selbst bleibt unverändert); bei
`switch_locks.json` bewusst nicht (Schalten bleibt gesperrt).

```bash
./tools/config-restore.sh                      # Sicherungen auflisten
./tools/config-restore.sh switch_locks.json    # neueste gültige zurück
./tools/config-restore.sh config.json 2026-12-03_175712
sudo systemctl restart audiopi-voice
```

Die Sicherung liegt auf derselben microSD – sie schützt vor Bedienfehlern
und kaputten Dateien, nicht vor einer defekten Karte.

### microSD schonen (`tools/sd-protect.sh`)

Fragt jeden Schritt einzeln ab, alles mit `--undo` rückgängig zu machen;
`--status` zeigt den Zustand, `--dry-run` ändert nichts. RAM-Verbrauch ist
fest begrenzt (für ~500 MB RAM ausgelegt).

| Schritt | Wirkung | Preis |
|---|---|---|
| journald nur im RAM (max. 16 MB) | keine Journal-Schreibzugriffe | Logs weg nach Neustart |
| rsyslog aus | größter Dauerschreiber weg | Logs nur per `journalctl` |
| apt-daily/-upgrade, man-db aus | keine täglichen Paketlisten | Updates von Hand |
| `/tmp` im RAM (max. 32 MB) | auch Piper-Zwischendateien | Neustart nötig |
| `/` mit `noatime,commit=60` | Schreiben gebündelt | bis 60 s Verlust bei Stromausfall, Neustart nötig |

### Als Dienst (Autostart)

```bash
cd ~/voice && sudo ./tools/install-service.sh
```

Installiert `audiopi-voice` als systemd-Dienst und startet ihn sofort –
auch nach jedem Neustart. Benutzer, Programmordner und Python-Pfad werden
automatisch ermittelt.

```bash
sudo systemctl stop|start|restart|status audiopi-voice
sudo systemctl stop audiopi-voice && sudo systemctl disable audiopi-voice
                                               # nicht mehr laufen lassen
sudo ./tools/install-service.sh --uninstall   # Dienst ganz entfernen
```

**Ausgaben:** Als Dienst schreibt das Programm nichts ins Journal oder
Syslog (schont die microSD). Mit `"debug": true` (Standard) erscheinen die
Ausgaben auf **einem** Terminal: der zuerst angemeldeten Sitzung des
Dienst-Benutzers (tty oder SSH), innerhalb von 5 s nach der Anmeldung.
Weitere Terminals bleiben frei zum Arbeiten; wird das Log-Terminal
geschlossen, übernimmt die nächstälteste Sitzung. Also: erst ein Fenster
als Log öffnen, dann eines zum Arbeiten. Mit
`"debug": false` in `config.json` und `sudo systemctl restart
audiopi-voice` gibt es gar keine Ausgaben. Von Hand gestartet gibt es die
Ausgaben immer direkt im Terminal.

**Selbstschutz:** Sinkt der freie RAM über 60 s unter `guard_min_mb`
(30 MB) oder fällt Piper in 10 Minuten dreimal aus, startet sich der Dienst
in einer Ruhephase selbst neu (`auto_restart: false` schaltet das ab). Der
Installer legt dazu `/etc/sudoers.d/audiopi-voice` an – der Dienst-Benutzer
darf damit ohne Passwort nur `/sbin/reboot` (für „system neu starten“).

Bei einem Absturz startet der Dienst nach 10 s neu. Eine zweite Instanz
(z. B. von Hand gestartet, während der Dienst läuft) beendet sich sofort mit
einem Hinweis. Auf Systemen mit Desktop und PulseAudio kann ein Systemdienst
eventuell nicht auf den Ton zugreifen – dann die Unit als Benutzerdienst
unter `~/.config/systemd/user/` ablegen (ohne `User=`) und mit
`systemctl --user enable --now audiopi-voice` starten.

## Konfiguration

- **`config.json`** – wird beim ersten Start mit allen Standardwerten
  angelegt. Nur abweichende Werte nötig, `"auto"` = automatisch erkennen
  (Mikrofon, Soundkarte, Regler, LEDs). Neue Einstellungen aus späteren
  Versionen werden beim Start mit ihrem Standardwert ans Ende angehängt,
  eigene Werte bleiben unverändert.
- **`skills.json`** – Einstellungen der Skills (Radiosender, Wetterorte,
  Audio, Wecker, Nachrichten). `audiofile.contact` ist optional – leer
  wird die Projekt-URL als Kontakt im User-Agent für Wikimedia genutzt.

### Ruhezeit

```json
"quiet_hours": {"from": "00:00", "to": "05:00", "listen": false}
```

Täglich wiederkehrend (auch über Mitternacht, z. B. `22:00`–`06:30`),
standardmäßig 00:00–05:00. Mit `"listen": false` verhält sich der
Assistent in dieser Zeit wie im Schlaf-Modus: Mikrofon aus, LEDs aus, keine
Ansagen – Beginn und Ende ohne Ansage. **Wecker und Timer klingeln
trotzdem** (ohne „stopp“, nach 60 s Ende). Mit `"listen": true` werden
Befehle weiter beantwortet, nur Meldungen von selbst entfallen.
`"quiet_hours": null` schaltet die Ruhezeit ab.

Shelly-Geräte: BTHome-Geräte im Shelly **lokal** als Komponente anlegen und
sinnvoll benennen – der Ort kommt aus dem Gerätenamen („Sensor Garage“ →
„sensor garage“, Präfix „BLE“ wird entfernt).

## Eigene Skills

Eine Datei in `skills/` mit einer Klasse, die von `Skill` erbt (wird vom
SkillManager bereitgestellt):

```python
class HalloSkill(Skill):
    name = "hallo"           # Schlüssel in skills.json
    title = "Hallo"          # Name für "skills listen"

    def register(self, dispatcher):
        dispatcher.register("sag hallo", self.hallo)

    def hallo(self):
        self.ctx.speech.say("Hallo!")

    def help_text(self):
        return "Hallo: sag hallo"
```

Über `self.ctx` stehen bereit:

| Aufruf | Zweck |
|---|---|
| `ctx.speech.say(text)`, `ctx.speech.say_wait()`, `ctx.speech.preload(texte, low=True)` | Sprachausgabe, Warte-Ansage, Vorberechnen |
| `ctx.text` | Sprechregeln: `number_word`, `quantity`/`phrase` (grammatisch richtige Mengen), `clock`, `date`, `ordinal`, `normalize` |
| `ctx.tones`, `ctx.volume`, `ctx.player`, `ctx.cache` | Töne, Lautstärke, Audio-Player (mpv), JSON-Cache je Skill |
| `ctx.confirm(frage, "ja …", bei_ja, bei_nein)` | Sicherheitsrückfrage, nur die exakte Antwort führt aus |
| `ctx.ring(text)`, `ctx.announce(func)` | Klingeln (Timer/Wecker), Ansage aus einem Hintergrund-Thread |
| `ctx.shellys()`, `ctx.search_devices()`, `ctx.network_ok()` | gefundene Shellys, Netz neu durchsuchen, Netzstatus |
| `ctx.skill_config(name)`, `ctx.stats()`, `ctx.grammar_changed()` | Konfiguration anderer Skills, Programmdaten, Befehle neu anmelden |
| `ctx.is_service()`, `ctx.exit_program(code)` | läuft als Dienst?, geordnet beenden (Code ≠ 0: Neustart) |

Im Dispatcher: `register(phrase, func)`, `register_list("name", func)`
(„name listen“ und „liste name“), `register_free("wort", handler)` für
Frei-Befehle („… abspielen“; mit `first=True` am Satzanfang wie „was ist
…“), `add_grammar([...])` für Antworten auf Rückfragen. `poll()` wird in
Ruhephasen regelmäßig aufgerufen (z. B. für Timer). Skills mit
`devices = True` werden vor den anderen geladen.

## Verwendete Software und Datenquellen

Das Programm bindet keine fremde Software ein, die eine andere Lizenz
erzwingt: Bibliotheken mit freizügigen Lizenzen werden importiert, Programme
wie Piper, espeak-ng und mpv als eigene Prozesse aufgerufen. Modelle,
Stimmen und Binaries sind nicht Teil dieses Repositories.

| Komponente | Lizenz | Einbindung |
|---|---|---|
| [Vosk](https://alphacephei.com/vosk/) (Bibliothek) | Apache 2.0 | Python-Import |
| Vosk-Modell `vosk-model-small-de-0.15` | Apache 2.0 | Daten (separat geladen) |
| [Piper](https://github.com/rhasspy/piper) (Binary 2023.11.14-2) | MIT | eigener Prozess |
| Piper-Stimme `de_DE-kerstin-low` | siehe Model Card | Daten (separat geladen) |
| [espeak-ng](https://github.com/espeak-ng/espeak-ng) | GPL-3.0 | eigener Prozess |
| [mpv](https://mpv.io/) | GPL-2.0+ / LGPL | eigener Prozess |
| requests / PyAudio / spidev | Apache 2.0 / MIT / MIT | Python-Import |
| glibc aus Debian Bookworm (nur Buster-Workaround) | LGPL | wird lokal entpackt |

**Datenquellen zur Laufzeit:**

- **Wetterdaten: [Open-Meteo.com](https://open-meteo.com/),
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).** Die kostenlose
  API ist nur für nicht-kommerzielle Nutzung freigegeben.
- **Audiodateien: [Wikimedia Commons](https://commons.wikimedia.org/)** –
  jede Datei unter eigener Lizenz; Urheber, Lizenz und Quelle werden in einer
  `.txt` neben der Datei in `audio/` gespeichert.
- **Übersetzungen: [Wikidata](https://www.wikidata.org/)**, CC0.
- **Radio: [radio.garden](https://radio.garden/)** – inoffizielle,
  undokumentierte Schnittstelle; es gelten deren Nutzungsbedingungen.
- **Wissen: [Wikipedia](https://de.wikipedia.org/)**, Texte unter
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); die
  Quelle wird bei jeder Antwort angesagt, Antworten werden lokal
  zwischengespeichert (höchstens 50).
- **Nachrichten: [tagesschau in 100 Sekunden](https://www.tagesschau.de/)**
  (ARD-aktuell) – öffentlicher Podcast-Feed, wird nur abgespielt, nicht
  gespeichert.

## Lizenz

GPL-3.0 – siehe [LICENSE](LICENSE). Heruntergeladene Commons-Dateien stehen
unter ihren eigenen Lizenzen (Angaben jeweils in der `.txt` daneben).
