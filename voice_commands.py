#!/usr/bin/env python3
import audioop
import collections
import array
import atexit
import decimal
import fcntl
import hashlib
import importlib.util
import ipaddress
import itertools
import json
import math
import os
import pwd
import queue
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor

import pyaudio
import requests
from vosk import Model, KaldiRecognizer, SetLogLevel

# -1: keine LOG-Zeilen, aber Warnungen (z. B. "Ignoring word missing in
# vocabulary") werden weiterhin ausgegeben.
SetLogLevel(-1)


class SpokenText:
    """Gemeinsame Regeln für sprechbare Namen und Zahlen.

    Wird von Sensoren, Skills (über ctx.text) usw. genutzt, damit überall
    dieselben Namen herauskommen.
    """

    NUMBERS = ["zwei", "drei", "vier", "fünf", "sechs"]

    DIGIT_WORDS = ("null eins zwei drei vier fünf sechs sieben acht neun "
                   "zehn elf zwölf dreizehn vierzehn fünfzehn sechzehn "
                   "siebzehn achtzehn neunzehn zwanzig").split()

    TENS = {2: "zwanzig", 3: "dreißig", 4: "vierzig", 5: "fünfzig",
            6: "sechzig", 7: "siebzig", 8: "achtzig", 9: "neunzig"}

    @classmethod
    def number_word(cls, n):
        """Zahlwort für 0..99: 21 -> "einundzwanzig", 45 ->
        "fünfundvierzig" (für Grammatik-Befehle, Vosk kennt keine Ziffern)."""
        n = int(n)
        if n < len(cls.DIGIT_WORDS):
            return cls.DIGIT_WORDS[n]
        tens, ones = divmod(n, 10)
        if not ones:
            return cls.TENS[tens]
        unit = "ein" if ones == 1 else cls.DIGIT_WORDS[ones]
        return "{}und{}".format(unit, cls.TENS[tens])

    ORDINAL_SPECIAL = {1: "erste", 3: "dritte", 7: "siebte", 8: "achte"}
    WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag",
                "Samstag", "Sonntag")
    MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
              "August", "September", "Oktober", "November", "Dezember")

    @classmethod
    def ordinal(cls, n):
        """Ordnungszahl (Nominativ, mit Artikel "der"): 3 -> "dritte",
        21 -> "einundzwanzigste"."""
        n = int(n)
        if n in cls.ORDINAL_SPECIAL:
            return cls.ORDINAL_SPECIAL[n]
        return cls.number_word(n) + ("te" if n < 20 else "ste")

    @classmethod
    def clock(cls, hour, minute=0):
        """Uhrzeit gesprochen: (8, 15) -> "acht Uhr fünfzehn",
        (1, 0) -> "ein Uhr"."""
        h = "ein" if int(hour) == 1 else cls.number_word(int(hour))
        text = "{} Uhr".format(h)
        if minute:
            text += " " + cls.number_word(int(minute))
        return text

    @classmethod
    def date(cls, t=None):
        """ "Donnerstag, der dritte Dezember" für time.struct_time."""
        t = t or time.localtime()
        return "{}, der {} {}".format(cls.WEEKDAYS[t.tm_wday],
                                      cls.ordinal(t.tm_mday),
                                      cls.MONTHS[t.tm_mon - 1])

    @classmethod
    def digits_to_words(cls, text):
        """Freistehende Zahlen als Wörter (Vosk kennt keine Ziffern):
        "pavillon 1" -> "pavillon eins"; 0-20 als Wort, größere Zahlen
        Ziffer für Ziffer ("21" -> "zwei eins"). "1live" bleibt."""
        def word(m):
            n = m.group(0)
            if int(n) < len(cls.DIGIT_WORDS) and n == str(int(n)):
                return cls.DIGIT_WORDS[int(n)]
            return " ".join(cls.DIGIT_WORDS[int(d)] for d in n)
        return re.sub(r"\b\d+\b", word, text)

    @classmethod
    def normalize(cls, name):
        """ "Halle (Saale)" -> "halle", "Bitterfeld-Wolfen" -> "bitterfeld
        wolfen", "hund_bellt" -> "hund bellt", "Pavillon 2" ->
        "pavillon zwei"."""
        text = re.sub(r"\(.*?\)", " ", (name or "").lower())
        text = re.sub(r"[-_/]", " ", text)
        text = re.sub(r"[^\w\s]", " ", text)
        return " ".join(cls.digits_to_words(text).split())

    @staticmethod
    def strip_prefixes(text, prefixes):
        """Führende Vorsilben entfernen ("ble garage" -> "garage")."""
        words = text.split()
        prefixes = {p.lower() for p in prefixes}
        while len(words) > 1 and words[0] in prefixes:
            words = words[1:]
        return " ".join(words)

    @classmethod
    def unique(cls, name, existing):
        """Name oder durchnummeriert ("temperatur zwei"); None = zu viele."""
        if name not in existing:
            return name
        for n in cls.NUMBERS:
            candidate = "{} {}".format(name, n)
            if candidate not in existing:
                return candidate
        return None

    # Einheit/Hauptwort -> (Genus, Einzahl, Mehrzahl, Mehrzahl im Dativ)
    UNITS = {
        "Grad Celsius": ("m", "Grad Celsius", "Grad Celsius", "Grad Celsius"),
        "Grad": ("m", "Grad", "Grad", "Grad"),
        "Prozent": ("n", "Prozent", "Prozent", "Prozent"),
        "Lux": ("n", "Lux", "Lux", "Lux"),
        "Hektopascal": ("n", "Hektopascal", "Hektopascal", "Hektopascal"),
        "Volt": ("n", "Volt", "Volt", "Volt"),
        "Dezibel": ("n", "Dezibel", "Dezibel", "Dezibel"),
        "Punkt": ("m", "Punkt", "Punkte", "Punkten"),
        "Partikel pro Million": ("n", "Partikel pro Million",
                                 "Partikel pro Million",
                                 "Partikeln pro Million"),
        "Mikrogramm pro Kubikmeter": ("n", "Mikrogramm pro Kubikmeter",
                                      "Mikrogramm pro Kubikmeter",
                                      "Mikrogramm pro Kubikmeter"),
        "Sekunde": ("f", "Sekunde", "Sekunden", "Sekunden"),
        "Minute": ("f", "Minute", "Minuten", "Minuten"),
        "Stunde": ("f", "Stunde", "Stunden", "Stunden"),
        "Tag": ("m", "Tag", "Tage", "Tagen"),
        "Uhr": ("n", "Uhr", "Uhr", "Uhr"),          # "ein Uhr"
        "Sensor": ("m", "Sensor", "Sensoren", "Sensoren"),
        "BLE-Observer": ("m", "BLE-Observer", "BLE-Observer",
                         "BLE-Observern"),
        "Skill": ("m", "Skill", "Skills", "Skills"),
        "Gateway": ("n", "Gateway", "Gateways", "Gateways"),
        "Befehl": ("m", "Befehl", "Befehle", "Befehlen"),
        "Ort": ("m", "Ort", "Orte", "Orten"),
        "Sender": ("m", "Sender", "Sender", "Sendern"),
        "Schalter": ("m", "Schalter", "Schalter", "Schaltern"),
        "Watt": ("n", "Watt", "Watt", "Watt"),
        "Wattstunde": ("f", "Wattstunde", "Wattstunden", "Wattstunden"),
        "Kilowattstunde": ("f", "Kilowattstunde", "Kilowattstunden",
                           "Kilowattstunden"),
    }
    ARTICLE = {
        ("m", "nom"): "ein", ("n", "nom"): "ein", ("f", "nom"): "eine",
        ("m", "akk"): "einen", ("n", "akk"): "ein", ("f", "akk"): "eine",
        ("m", "dat"): "einem", ("n", "dat"): "einem", ("f", "dat"): "einer",
    }

    @classmethod
    def _unit_info(cls, unit):
        """Eintrag zu einer Einheit – egal ob Ein- oder Mehrzahl genannt."""
        if unit in cls.UNITS:
            return cls.UNITS[unit]
        return next((info for info in cls.UNITS.values() if unit in info[1:]),
                    None)

    @staticmethod
    def rounded(value, decimals=0):
        """Kaufmännisch runden (2,5 -> 3; Python round() gäbe 2)."""
        step = decimal.Decimal(1).scaleb(-decimals)
        result = decimal.Decimal(str(value)).quantize(
            step, rounding=decimal.ROUND_HALF_UP)
        if result == result.to_integral_value():         # 1,0 -> 1
            result = result.quantize(decimal.Decimal(1))
        return result if result != 0 else abs(result)    # kein "minus 0"

    @classmethod
    def number(cls, value, decimals=0):
        """Zahl sprechbar: -2.4 -> "minus 2", 21.45 (1 Stelle) -> "21 Komma 5"."""
        n = cls.rounded(value, decimals)
        text = "{:f}".format(abs(n)).replace(".", " Komma ")
        return "minus {}".format(text) if n < 0 else text

    @classmethod
    def quantity(cls, value, unit, case="nom", decimals=0):
        """(Zahlwort, Einheit) grammatisch passend:
        1 Grad -> ("ein", "Grad Celsius"), 1 Punkte -> ("ein", "Punkt"),
        seit 1 Tag (case="dat") -> ("einem", "Tag"), 3 Tage dat -> "Tagen".
        case: "nom", "akk" oder "dat"."""
        n = cls.rounded(value, decimals)
        info = cls._unit_info(unit) if unit else None
        if abs(n) == 1 and unit:                       # ohne Einheit: "eins"
            genus = info[0] if info else "n"
            word = cls.ARTICLE[(genus, case)]
            return ("minus " + word if n < 0 else word,
                    info[1] if info else unit)
        if info:
            unit = info[3] if case == "dat" else info[2]
        return cls.number(value, decimals), unit

    @classmethod
    def phrase(cls, value, unit, case="nom", decimals=0):
        """Wie quantity(), aber als Text: "ein Grad Celsius"."""
        return " ".join(p for p in cls.quantity(value, unit, case, decimals)
                        if p)


class SpeechLexicon:
    """Aussprache-Korrekturen – wirkt nur auf die Sprachausgabe, nicht auf
    die Befehle. Einträge ganze Wörter, Groß-/Kleinschreibung beachtet:
    {"BLE": "B L E", "WLAN": "W-LAN"} (in config.json: "pronunciation")."""

    def __init__(self, entries=None):
        self.rules = [(re.compile(r"(?<!\w){}(?!\w)".format(re.escape(k))), v)
                      for k, v in sorted((entries or {}).items(),
                                         key=lambda e: -len(e[0]))]

    def apply(self, text):
        for pattern, replacement in self.rules:
            text = pattern.sub(replacement, text)
        return text


class AudioHardware:
    """Erkennt Mikrofon, Lautstärkeregler und LEDs automatisch.

    Jeder Wert kann "auto" sein oder fest vorgegeben werden:
    mic:           Teil des Gerätenamens, z. B. "seeed" / "USB"
    sound_card / mixer_control: z. B. "seeed2micvoicec" / "Speaker"
    leds:          "auto", "aus" oder {"num": 3, "bus": 0, "device": 1}
    """

    MIXER_CONTROLS = ("Speaker", "Master", "PCM", "Headphone", "Playback")
    LED_BOARDS = {"seeed2mic": {"num": 3, "bus": 0, "device": 1}}

    def __init__(self, mic="auto", sound_card="auto", mixer_control="auto",
                 leds="auto"):
        self.mic_hint, self.card_cfg = mic, sound_card
        self.control_cfg, self.leds_cfg = mixer_control, leds
        self.mic = (None, 1, "?")        # (geräteindex, kanäle, name)
        self.mixer = None                # (karte, regler)
        self.leds = None                 # dict für LedIndicator

    @staticmethod
    def _run(args):
        try:
            return subprocess.run(args, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,
                                  universal_newlines=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def cards(self):
        """Kurznamen aller Wiedergabe-Karten aus "aplay -l"."""
        return re.findall(r"^\S+ \d+: (\S+) \[", self._run(["aplay", "-l"]),
                          re.M)

    # --- Mikrofon --------------------------------------------------------
    def _detect_mic(self):
        pa = pyaudio.PyAudio()
        try:
            inputs = [pa.get_device_info_by_index(i)
                      for i in range(pa.get_device_count())]
            inputs = [d for d in inputs if d.get("maxInputChannels", 0) > 0]
            chosen = None
            if self.mic_hint not in (None, "", "auto"):
                chosen = next((d for d in inputs if self.mic_hint.lower()
                               in d["name"].lower()), None)
                if not chosen:
                    print("  Mikrofon '{}' nicht gefunden, nehme Standard"
                          .format(self.mic_hint))
            hardware = [d for d in inputs if "(hw:" in d["name"]]
            if not chosen and len(hardware) == 1:
                chosen = hardware[0]       # genau ein echtes Mikrofon
            if not chosen:
                try:
                    chosen = pa.get_default_input_device_info()
                except (IOError, OSError):
                    chosen = inputs[0] if inputs else None
            if not chosen:
                return None, 1, "kein Aufnahmegerät"
            channels = 2 if chosen.get("maxInputChannels", 1) >= 2 else 1
            return chosen["index"], channels, chosen["name"]
        finally:
            pa.terminate()

    # --- Lautstärke ------------------------------------------------------
    def _has_volume(self, card, control):
        out = self._run(["amixer", "-c", card, "sget", control])
        return "Playback" in out and "%" in out

    def _detect_mixer(self):
        cards = self.cards() if self.card_cfg in (None, "", "auto") \
            else [self.card_cfg]
        controls = self.MIXER_CONTROLS \
            if self.control_cfg in (None, "", "auto") else [self.control_cfg]
        available = {card: re.findall(r"'([^']+)'", self._run(
            ["amixer", "-c", card, "scontrols"])) for card in cards}
        for control in controls:           # Regler-Priorität vor Karte
            for card in cards:
                if control in available[card] and \
                        self._has_volume(card, control):
                    return card, control
        return None

    # --- LEDs ------------------------------------------------------------
    def _detect_leds(self):
        cfg = self.leds_cfg
        if isinstance(cfg, dict):
            return cfg
        if cfg in ("aus", "off", False, None):
            return None
        for card in self.cards():
            for board, params in self.LED_BOARDS.items():
                spi = "/dev/spidev{}.{}".format(params["bus"],
                                                params["device"])
                if board in card.lower() and os.path.exists(spi):
                    return dict(params)
        return None

    def detect(self):
        self.mic = self._detect_mic()
        self.mixer = self._detect_mixer()
        self.leds = self._detect_leds()
        index, channels, name = self.mic
        print("Hardware:")
        print("  Mikrofon:   {} (Gerät {}, {} {})".format(
            name, index, channels, "Kanal" if channels == 1 else "Kanäle"))
        print("  Lautstärke: {}".format(
            "{} / {}".format(*self.mixer) if self.mixer else "nicht gefunden"))
        print("  LEDs:       {}".format(
            "APA102 x{num} (SPI {bus}.{device})".format(**self.leds)
            if self.leds else "keine"))
        return self


class AudioInput:
    """Mikrofon-Aufnahme; Stereo wird zu Mono gemischt.

    device_index/channels kommen aus AudioHardware.
    """

    ECHO_TAIL = 0.1      # s, Nachhall von Ton/Ansage nach dem Leeren

    def __init__(self, device_index=None, channels=1, rate=16000,
                 chunk=4000):
        self.chunk, self.channels, self.rate = chunk, channels, rate
        self.pa = pyaudio.PyAudio()
        self.stream = self.pa.open(
            format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
            input_device_index=device_index, frames_per_buffer=chunk)

    def read(self):
        data = self.stream.read(self.chunk, exception_on_overflow=False)
        if self.channels == 2:
            return audioop.tomono(data, 2, 0.5, 0.5)
        return data

    paused = False

    def pause(self):
        """Mikrofon physisch anhalten (Schlaf-Modus)."""
        if not self.paused:
            self.stream.stop_stream()
            self.paused = True

    def resume(self):
        if self.paused:
            self.stream.start_stream()
            self.paused = False

    def flush(self):
        """Gepuffertes Audio (z. B. Signalton, eigene Ansage) verwerfen,
        dazu den Nachhall – sonst erkennt Vosk den Ton als Wort."""
        if self.paused:
            return
        avail = self.stream.get_read_available()
        if avail:
            self.stream.read(avail, exception_on_overflow=False)
        tail = int(self.rate * self.ECHO_TAIL)
        if tail:
            self.stream.read(tail, exception_on_overflow=False)

    def close(self):
        self.stream.stop_stream()
        self.stream.close()
        self.pa.terminate()


class Vocabulary:
    """Passt Phrasen an den Wortschatz des Vosk-Modells an.

    Unbekannte Wörter werden mit Umschreibungen probiert (ss->ß, ae->ä,
    oe->ö, ue->ü); klappt keine, gilt die Phrase als nicht erkennbar.
    Wortprüfung, je nach Vosk-Version:
      1. model.find_word()             (neuere Python-Wrapper)
      2. _c.vosk_model_find_word()     (C-Bibliothek, z. B. Vosk 0.3.45)
      3. Probe: Test-Recognizer bauen, Vosk-Warnungen auf stderr auswerten
    """

    PAIRS = {"ss": "ß", "ae": "ä", "oe": "ö", "ue": "ü"}
    PATTERN = re.compile("(ss|ae|oe|ue)")
    MISSING = re.compile(r"missing in vocabulary: '([^']*)'")

    def __init__(self, model, rate=16000):
        self.model, self.rate = model, rate
        self.cache = {}
        self.find = self._find_function()

    def _find_function(self):
        if hasattr(self.model, "find_word"):
            print("Wortprüfung: model.find_word()")
            return self.model.find_word
        try:
            from vosk import _c
            handle = self.model._handle
            _c.vosk_model_find_word(handle, b"test")
            print("Wortprüfung: vosk_model_find_word (C)")
            return lambda w: _c.vosk_model_find_word(handle, w.encode("utf-8"))
        except (ImportError, AttributeError):
            print("Wortprüfung: Probe über Test-Recognizer")
            return None

    def _probe(self, words):
        """Menge der Wörter, die Vosk beim Grammatikaufbau verwirft."""
        grammar = json.dumps(words + ["[unk]"], ensure_ascii=False)
        sys.stderr.flush()
        saved = os.dup(2)
        with tempfile.TemporaryFile() as tmp:
            os.dup2(tmp.fileno(), 2)
            try:
                KaldiRecognizer(self.model, self.rate, grammar)
            finally:
                os.dup2(saved, 2)
                os.close(saved)
            tmp.seek(0)
            log = tmp.read().decode("utf-8", errors="ignore")
        return set(self.MISSING.findall(log))

    def _variants(self, word):
        parts = self.PATTERN.split(word)
        options = [[p, self.PAIRS[p]] if i % 2 else [p]
                   for i, p in enumerate(parts)]
        combos = ["".join(c) for c in itertools.product(*options)]
        return sorted(combos[1:], key=lambda w: len(word) - len(w))

    def word(self, word):
        """Bekanntes Wort oder Variante zurückgeben, sonst None."""
        if word not in self.cache:
            candidates = [word] + self._variants(word)
            if self.find:
                known = [c for c in candidates if self.find(c) >= 0]
            else:
                missing = self._probe(candidates)
                known = [c for c in candidates if c not in missing]
            self.cache[word] = known[0] if known else None
        return self.cache[word]

    def adapt(self, phrase):
        """(angepasste Phrase, None) oder (None, unbekanntes Wort)."""
        words = []
        for w in phrase.split():
            found = self.word(w)
            if found is None:
                return None, w
            words.append(found)
        return " ".join(words), None


class CommandRecognizer:
    """Erkennt nur Phrasen aus der vorgegebenen Kommandoliste."""

    def __init__(self, model, phrases, rate=16000, decoys=()):
        grammar = json.dumps(phrases + ["[unk]"], ensure_ascii=False)
        self.rec = KaldiRecognizer(model, rate, grammar)
        self.rec.SetWords(True)              # Sicherheit je Wort
        self.ignore = {"[unk]"} | set(decoys)

    def _clean(self, text):
        """Ohne [unk] und Ausweichwörter (die lösen nie etwas aus)."""
        return " ".join(w for w in text.split() if w not in self.ignore)

    def feed(self, data):
        """Finaler Text (ohne [unk]) oder None, solange noch gesprochen wird.
        Der Rohtext mit [unk] (= unbekanntes Wort) steht in self.raw,
        die Wörter mit Sicherheit (0..1) in self.words."""
        if self.rec.AcceptWaveform(data):
            return self._take(self.rec.Result())
        return None

    def finish(self):
        """Satz sofort abschließen (eigene Satzende-Erkennung) – liefert
        das fertige Ergebnis mit Sicherheit je Wort wie feed()."""
        return self._take(self.rec.FinalResult())

    def _take(self, result_json):
        result = json.loads(result_json)
        self.raw = result.get("text", "")
        self.words = [(w.get("word", ""), float(w.get("conf", 1.0)))
                      for w in result.get("result", [])]
        return self._clean(self.raw)

    raw = ""
    words = []

    def partial(self):
        """Zwischenergebnis: nicht leer, solange gerade jemand spricht."""
        return self._clean(
            json.loads(self.rec.PartialResult()).get("partial", ""))

    def reset(self):
        self.rec.Reset()


class Utterance:
    """Ein erkannter Satz: Text, Rohtext (mit [unk]) und Audio."""

    def __init__(self, text, raw="", audio=b"", words=None, rate=16000):
        self.text, self.raw, self.audio = text, raw, audio
        self.words = list(words or [])     # [(wort, sicherheit)] inkl. [unk]
        self.rate = rate
        self._level = None

    @property
    def has_unknown(self):
        return "[unk]" in self.raw.split()

    @property
    def level(self):
        """Pegel des lautesten 50-ms-Abschnitts in dBFS (0 = Maximum,
        -90 = Stille)."""
        if self._level is None:
            step = int(self.rate * 0.05) * 2
            peak = max((audioop.rms(self.audio[i:i + step], 2)
                        for i in range(0, len(self.audio) - 1, step)),
                       default=0)
            self._level = 20 * math.log10(peak / 32768.0) if peak else -90.0
        return self._level


class AmbientLevel:
    """Grundpegel am Mikrofon während einer Wiedergabe: Median der letzten
    ~3 s (eine kurze eigene Äußerung verschiebt ihn kaum)."""

    def __init__(self, seconds=3.0, chunk_seconds=0.1):
        self.levels = collections.deque(
            maxlen=max(5, int(seconds / chunk_seconds)))

    def reset(self):
        self.levels.clear()

    def update(self, chunk):
        self.levels.append(EndpointDetector.level(chunk))

    def baseline(self):
        if len(self.levels) < 5:
            return None
        ordered = sorted(self.levels)
        return ordered[len(ordered) // 2]


class WakeGate:
    """Prüft, ob ein Satz wirklich das Wake-Word enthält und ob Befehle
    sicher genug erkannt wurden (gegen Fehlauslösungen).

    Wake-Word gilt nur, wenn es das erste Wort ist, die Sicherheit
    mindestens min_conf beträgt und der Satz laut genug ist (min_level dBFS).
    Befehlswörter brauchen im Mittel command_conf; ergänzt/tolerant
    gedeutet wird nur, wenn jedes Wort sicher ist."""

    def __init__(self, wake, min_conf=0.9, min_level=-50.0,
                 command_conf=0.7, playback_conf=0.95, playback_margin=0.0):
        self.wake, self.min_conf = wake, min_conf
        self.min_level, self.command_conf = min_level, command_conf
        self.playback_conf, self.playback_margin = playback_conf, \
            playback_margin
        self.playback = None   # Aufruf -> Grundpegel (dB) bei Wiedergabe

    def playback_base(self):
        """Grundpegel, solange eine Wiedergabe läuft, sonst None."""
        return self.playback() if self.playback else None

    def wake_ok(self, utterance):
        """True/False; schreibt eine Diagnose-Zeile."""
        if utterance is None or not utterance.words:
            return True                    # keine Angaben -> wie bisher
        word, conf = utterance.words[0]
        level = utterance.level
        base = self.playback_base()
        min_conf = self.min_conf if base is None else \
            max(self.min_conf, self.playback_conf)
        reason = None
        if word != self.wake:
            reason = "nicht am Satzanfang"
            conf = dict(utterance.words).get(self.wake, 0.0)
        elif conf < min_conf:
            reason = "Sicherheit < {:.2f}".format(min_conf)
        elif level < self.min_level:
            reason = "zu leise < {:.0f} dB".format(self.min_level)
        elif base is not None and self.playback_margin > 0 and \
                level < base + self.playback_margin:
            reason = "nicht {:.0f} dB über Wiedergabe".format(
                self.playback_margin)
        print("Wake-Kandidat: {} conf={:.2f} pegel={:.0f} dB{} -> {}".format(
            self.wake, conf, level,
            "" if base is None else " (Wiedergabe, Grundpegel {:.0f} dB)"
            .format(base),
            "angenommen" if not reason else "verworfen ({})".format(reason)))
        return reason is None

    def confirm_ok(self, utterance, min_conf):
        """Bestätigung: jedes Wort mindestens min_conf sicher."""
        if utterance is None or not utterance.words:
            return True
        low = [(w, c) for w, c in utterance.words
               if w != "[unk]" and c < min_conf]
        if low:
            print("  Bestätigung unsicher: {} (< {:.2f})".format(
                ", ".join("{}={:.2f}".format(w, c) for w, c in low),
                min_conf))
        return not low

    def command_check(self, utterance):
        """(ok, tolerant): ok = mittlere Sicherheit reicht, tolerant = jedes
        Wort sicher (sonst nur exakte Befehle). Ohne Angaben: (True, True)."""
        if utterance is None:
            return True, True
        confs = [c for w, c in utterance.words
                 if w not in ("[unk]", self.wake)]
        if not confs:
            return True, True
        mean = sum(confs) / len(confs)
        if mean < self.command_conf:
            print("  verworfen: {} (Sicherheit {:.2f} < {:.2f})".format(
                utterance.text, mean, self.command_conf))
            return False, False
        return True, min(confs) >= self.command_conf


class EndpointDetector:
    """Schnelleres Satzende als Vosk: ändert sich das Zwischenergebnis
    nicht mehr und ist es seit `silence` Sekunden still (Pegel mindestens
    `drop` dB unter dem lautesten Abschnitt des Satzes), wird der Satz
    abgeschlossen."""

    def __init__(self, silence=0.35, drop=15.0, rate=16000):
        self.silence, self.drop, self.rate = silence, drop, rate
        self.reset()

    def reset(self):
        self.last, self.peak, self.quiet = "", -90.0, 0.0

    @staticmethod
    def level(chunk):
        rms = audioop.rms(chunk, 2) if chunk else 0
        return 20 * math.log10(rms / 32768.0) if rms else -90.0

    def update(self, chunk, partial):
        """True = jetzt abschließen."""
        if not partial:
            self.reset()
            return False
        level = self.level(chunk)
        if partial != self.last:            # es wird noch gesprochen
            self.last, self.quiet = partial, 0.0
        self.peak = max(self.peak, level)
        if level < self.peak - self.drop:
            self.quiet += len(chunk) / 2.0 / self.rate
        else:
            self.quiet = 0.0
        return self.quiet >= self.silence


class UtteranceBuffer:
    """Hält das Audio des aktuellen Satzes (für die freie Nacherkennung).

    max_seconds begrenzt den Speicher; ältere Teile fallen heraus.
    """

    def __init__(self, rate=16000, max_seconds=12):
        self.max_bytes = rate * 2 * max_seconds
        self.data = bytearray()

    def append(self, chunk):
        self.data.extend(chunk)
        if len(self.data) > self.max_bytes:
            del self.data[:len(self.data) - self.max_bytes]

    def take(self):
        """Audio seit dem letzten take()/clear() holen und leeren."""
        audio, self.data = bytes(self.data), bytearray()
        return audio

    def clear(self):
        self.data = bytearray()


class FreeTranscriber:
    """Erkennt gepuffertes Audio frei – mit dem vollen Wortschatz des
    Modells, ohne Grammatik. Läuft nur auf Abruf (1–2 s auf dem Pi)."""

    def __init__(self, model, rate=16000):
        self.model, self.rate = model, rate

    def transcribe(self, audio):
        if not audio:
            return ""
        rec = KaldiRecognizer(self.model, self.rate)
        rec.AcceptWaveform(audio)
        return json.loads(rec.FinalResult()).get("text", "")


class Paced(str):
    """Ansage-Baustein, der langsamer gesprochen wird (z. B. Messwerte).
    Verhält sich sonst wie ein normaler Text."""


def keep_pace(original, text):
    """Text nach einer Umwandlung wieder als Paced markieren, falls das
    Original langsam gesprochen werden sollte."""
    return Paced(text) if isinstance(original, Paced) else text


class BargeIn:
    """Ansage unterbrechen: Während eine Ansage läuft, hört ein kleiner
    zweiter Erkenner (nur "stopp"/"stop", auch mit Wake-Word) am Mikrofon
    mit. Wird "stopp" mit Sicherheit >= min_conf erkannt (gegen das eigene
    Echo aus dem Lautsprecher), endet die Ansage sofort und on_stop läuft
    (wie "stopp": alles beenden)."""

    WORDS = ("stopp", "stop")

    def __init__(self, model, wake="computer", min_conf=0.9, rate=16000):
        phrases = list(self.WORDS) + ["{} {}".format(wake, w)
                                      for w in self.WORDS] + ["[unk]"]
        self.rec = KaldiRecognizer(model, rate, json.dumps(phrases))
        self.rec.SetWords(True)
        self.min_conf = min_conf
        self.audio, self.on_stop = None, None

    def _hit(self, result):
        return any(w in result.split() for w in self.WORDS)

    def watch(self, proc):
        """Bis proc (aplay) endet mithören. True = per "stopp" beendet."""
        audio = self.audio
        if audio is None or audio.paused or \
                threading.current_thread() is not threading.main_thread():
            proc.wait()
            return False
        self.rec.Reset()
        while proc.poll() is None:
            data = audio.read()
            if self.rec.AcceptWaveform(data):
                result = json.loads(self.rec.Result())
            else:
                partial = json.loads(self.rec.PartialResult())
                if not self._hit(partial.get("partial", "")):
                    continue
                result = json.loads(self.rec.FinalResult())
            if not self._hit(result.get("text", "")):
                continue
            conf = max([w.get("conf", 0.0) for w in result.get("result", [])
                        if w.get("word") in self.WORDS] or [0.0])
            if conf < self.min_conf:
                print("  stopp während Ansage verworfen (conf={:.2f})".format(
                    conf))
                self.rec.Reset()
                continue
            print("  Ansage unterbrochen (stopp, conf={:.2f})".format(conf))
            if proc.poll() is None:
                proc.terminate()
            if self.on_stop:
                self.on_stop()
            return True
        return False


class SpeechCommon:
    """Gemeinsames aller Sprachausgaben: Warte-Ansage und Schutz für
    Einzelwörter (Piper spricht ein nacktes "Hallo"/"Moment" unverständlich
    schnell – mit "!" klingt es sauber)."""

    wait_text = "Einen Moment, bitte."
    END = (".", "!", "?", ":", ";", ",")
    barge = None                     # BargeIn: Ansage per "stopp" beenden

    def set_barge_in(self, barge):
        self.barge = barge
        fallback = getattr(self, "fallback", None)
        if fallback is not None and fallback is not self:
            fallback.barge = barge

    def _wait_play(self, proc):
        """Auf aplay warten – mit Mithören auf "stopp", falls aktiv.
        True = unterbrochen."""
        if self.barge:
            return self.barge.watch(proc)
        proc.wait()
        return False

    def set_wait_text(self, text):
        self.wait_text = text or self.wait_text

    def say_wait(self):
        """Kurze Ansage, dass gleich etwas kommt."""
        self.say(self.wait_text)

    @classmethod
    def complete(cls, sentence):
        """Ein Wort ohne Satzzeichen am Ende bekommt ein "!"."""
        text = sentence.strip()
        if len(text.split()) == 1 and not text.endswith(cls.END):
            return keep_pace(sentence, text + "!")
        return sentence


class SpeechOutput(SpeechCommon):
    """Spricht Antworten über den Speaker (offline, espeak-ng).

    Der Text geht über stdin an espeak-ng, damit z. B. "-2 Grad" nicht als
    Kommandozeilenoption interpretiert wird.
    """

    def __init__(self, voice="de", speed=150, device="default"):
        self.voice, self.speed, self.device = voice, str(speed), device
        self.spoken_count = 0          # zählt Ansagen (für den Ende-Ton)
        self.lexicon = SpeechLexicon()

    def say(self, text, echo=True):
        if echo:
            print("  sagt:", text)
        self.spoken_count += 1
        text = self.lexicon.apply(text)
        tts = subprocess.Popen(
            ["espeak-ng", "-v", self.voice, "-s", self.speed,
             "--stdin", "--stdout"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        play = subprocess.Popen(["aplay", "-q", "-D", self.device],
                                stdin=tts.stdout)
        tts.stdout.close()
        tts.stdin.write(text.encode("utf-8"))
        tts.stdin.close()
        if self._wait_play(play) and tts.poll() is None:
            tts.terminate()
        tts.wait()

    def say_parts(self, parts):
        self.say(" ".join(p for p in parts if p))

    def preload(self, texts, low=False):
        pass

    def set_lexicon(self, lexicon):
        self.lexicon = lexicon

    def stop(self):
        return None


class PiperProcess:
    """Der eine laufende Piper-Prozess (RAM-schonend: nie zwei zugleich).

    rate: --length_scale (1.0 = normal, größer = langsamer). Piper kennt
          das Tempo nur beim Start, ein Wechsel startet den Prozess neu.
    """

    def __init__(self, binary, model, outdir, rate=1.0):
        self.binary, self.model, self.rate = binary, model, rate
        self.outdir = outdir
        os.makedirs(outdir, exist_ok=True)
        self.proc = None
        self.start()

    def start(self):
        cmd = [self.binary, "--model", self.model,
               "--output_dir", self.outdir]
        if self.rate != 1.0:
            cmd += ["--length_scale", str(self.rate)]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, universal_newlines=True, bufsize=1)

    def stop(self):
        if not self.proc:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        for pipe in (self.proc.stdin, self.proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        self.proc = None

    def restart(self):
        self.stop()
        self.start()

    def set_rate(self, rate):
        """Tempo wechseln (Neustart, nur wenn nötig)."""
        if rate == self.rate and self.proc and self.proc.poll() is None:
            return
        self.rate = rate
        self.restart()

    def send(self, sentence):
        if not self.proc or self.proc.poll() is not None:
            self.start()
        self.proc.stdin.write(sentence + "\n")
        self.proc.stdin.flush()

    def receive(self):
        """Pfad der nächsten fertigen WAV."""
        path = self.proc.stdout.readline().strip()
        if not path:
            raise RuntimeError("Piper hat keine Datei geliefert")
        return path


class PiperSpeech(SpeechCommon):
    """Neuronale Sprachausgabe mit dem Piper-Binary als Dauerprozess.

    - Satzweise: Texte werden in Sätze zerlegt; der erste Satz wird
      abgespielt, während Piper die nächsten berechnet.
    - Cache: jeder Satz landet als WAV in cache_dir und wird beim nächsten
      Mal sofort abgespielt (LRU, begrenzt auf cache_mb).
    - preload(texts): rechnet Texte im Hintergrund vor; echte Ansagen
      haben dabei Vorrang.

    binary:   Startskript für Piper (z. B. ~/piper/piper-run)
    model:    Pfad zur .onnx-Stimme (die .onnx.json muss daneben liegen)
    device:   ALSA-Ausgabegerät für aplay
    fallback: Sprachausgabe, wenn Piper ausfällt (z. B. SpeechOutput)
    """

    SENTENCE = re.compile(r"(?<=[.!?])\s+")
    GAP = 0.08                       # s zwischen normalen Bausteinen

    def __init__(self, binary, model, device="default", fallback=None,
                 cache_dir=None, cache_mb=100, idle_after=30,
                 number_rate=1.2, number_gap=0.25):
        self.binary, self.model = binary, model
        self.number_rate, self.number_gap = number_rate, number_gap
        self.device, self.fallback = device, fallback
        self.voice = os.path.basename(model)
        self.outdir = tempfile.mkdtemp(prefix="piper-")
        self.cache_dir = cache_dir or os.path.join(self.outdir, "cache")
        os.makedirs(self.cache_dir, exist_ok=True)
        self.cache_bytes = cache_mb * 1024 * 1024
        self.lock = threading.Lock()
        self.pending = 0                 # wartende echte Ansagen
        self.low_queue = queue.Queue()   # nur in Ruhephasen vorladen
        self.idle_after = idle_after
        self.last_say = time.time()
        self.spoken_count = 0            # zählt Ansagen (für den Ende-Ton)
        self.play_proc = None            # laufendes aplay
        self.abort = False
        self.lexicon = SpeechLexicon()
        self.queue = queue.Queue()
        self.paced_queue = queue.Queue()  # Messwerte, langsam, in Ruhephasen
        self.live_count = 0
        self.piper = PiperProcess(binary, model,
                                  os.path.join(self.outdir, "out"))
        self._prune()
        threading.Thread(target=self._preloader, daemon=True).start()

    # --- Piper-Prozess -------------------------------------------------
    failures = ()                        # Zeitpunkte der Piper-Ausfälle

    def _restart(self):
        print("Piper ausgefallen, starte neu ...")
        self.failures = tuple(t for t in self.failures
                              if time.time() - t < 600) + (time.time(),)
        self.piper.restart()

    def _live(self):
        """Echte Ansage: immer im normalen Tempo (kein Warten auf einen
        Neustart, außer der Vorlader rechnet gerade Messwerte)."""
        self.piper.set_rate(1.0)

    def _cacheable(self, sentence):
        """Langsame Bausteine nur cachen, wenn sie langsam berechnet
        wurden; sonst einmalig normal sprechen und später nachrechnen."""
        if not isinstance(sentence, Paced):
            return self.piper.rate == 1.0
        return self.piper.rate == self.number_rate

    def _send(self, sentence):
        self.piper.send(str(sentence))

    def _receive(self, sentence):
        """Nächste fertige WAV in den Cache legen (bzw. als Einmal-Datei,
        wenn ein Messwert gerade nur im normalen Tempo berechnet wurde)."""
        path = self.piper.receive()
        if self._cacheable(sentence):
            target = self._cache_path(sentence)
        else:
            self.live_count += 1
            target = os.path.join(self.outdir, "live-{}.wav".format(
                self.live_count % 8))
            self.paced_queue.put(sentence)      # später langsam nachrechnen
        shutil.move(path, target)
        return target

    # --- Cache ---------------------------------------------------------
    def _cache_path(self, sentence):
        voice = self.voice
        if isinstance(sentence, Paced):
            voice = "{}@{}".format(voice, self.number_rate)
        key = hashlib.sha1("{}|{}".format(voice, sentence)
                           .encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, key + ".wav")

    def _cached(self, sentence):
        path = self._cache_path(sentence)
        if os.path.isfile(path):
            os.utime(path, None)          # für LRU als "benutzt" markieren
            return path
        return None

    def _prune(self):
        try:
            files = [os.path.join(self.cache_dir, f)
                     for f in os.listdir(self.cache_dir) if f.endswith(".wav")]
            files.sort(key=os.path.getmtime, reverse=True)
            total = 0
            for f in files:
                total += os.path.getsize(f)
                if total > self.cache_bytes:
                    os.remove(f)
        except OSError:
            pass

    # --- Ausgabe -------------------------------------------------------
    def set_lexicon(self, lexicon):
        self.lexicon = lexicon
        if self.fallback:
            self.fallback.set_lexicon(lexicon)

    def split(self, text):
        clean = " ".join(self.lexicon.apply(text).split())
        if isinstance(text, Paced):          # Baustein nicht zerlegen
            return [self.complete(Paced(clean))] if clean else []
        return [self.complete(p) for p in self.SENTENCE.split(clean) if p]

    def _play(self, path):
        if self.abort:
            return
        self.play_proc = subprocess.Popen(["aplay", "-q", "-D", self.device,
                                           path])
        if self._wait_play(self.play_proc):
            self.abort = True            # restliche Sätze überspringen
        self.play_proc = None

    def stop(self):
        """Laufende Ansage abbrechen (für StopController)."""
        proc = self.play_proc
        if proc and proc.poll() is None:
            self.abort = True
            proc.terminate()
            return "Sprachausgabe"
        return None

    def say(self, text):
        sentences = self.split(text)
        if not sentences:
            return
        print("  sagt:", text)
        self.spoken_count += 1
        self.pending += 1
        self.abort = False
        try:
            with self.lock:
                self._say_locked(sentences)
        finally:
            self.pending -= 1
            self.last_say = time.time()

    # --- Ansage aus Teilen (Bausteine aus dem Cache) --------------------
    @staticmethod
    def _trim(samples, rate, threshold=400, margin=0.05):
        """Stille am Anfang/Ende abschneiden (mit kleinem Rand)."""
        n = len(samples)
        start = next((i for i in range(n) if abs(samples[i]) > threshold), 0)
        end = next((i for i in range(n - 1, -1, -1)
                    if abs(samples[i]) > threshold), n - 1)
        pad = int(rate * margin)
        return samples[max(0, start - pad):min(n, end + 1 + pad)]

    def _join(self, paths, gaps):
        """WAV-Bausteine getrimmt mit Pausen (gaps[i] vor Baustein i) zu
        einer Datei."""
        out, params = array.array("h"), None
        for path, gap in zip(paths, gaps):
            with wave.open(path, "rb") as w:
                params = params or w.getparams()
                samples = array.array("h", w.readframes(w.getnframes()))
            if out:
                out.extend([0] * int(params.framerate * gap))
            out.extend(self._trim(samples, params.framerate))
        target = os.path.join(self.outdir, "parts.wav")
        with wave.open(target, "wb") as w:
            w.setnchannels(params.nchannels)
            w.setsampwidth(params.sampwidth)
            w.setframerate(params.framerate)
            w.writeframes(out.tobytes())
        return target

    def say_parts(self, parts):
        """Ansage aus Teilen, z. B. ["Garage: Temperatur", "5", "Grad
        Celsius"]: feste Teile kommen aus dem Cache, nur Fehlendes wird
        berechnet; alles wird als eine Datei abgespielt."""
        parts = [self.complete(keep_pace(
                     p, " ".join(self.lexicon.apply(p).split())))
                 for p in parts if p and p.strip()]
        if not parts:
            return
        print("  sagt:", " | ".join(parts))
        self.spoken_count += 1
        self.pending += 1
        self.abort = False
        try:
            with self.lock:
                try:
                    paths = {p: self._cached(p) for p in parts}
                    todo = [p for p in paths if not paths[p]]
                    if todo:
                        self._live()
                    for p in todo:
                        self._send(p)
                    for p in todo:
                        paths[p] = self._receive(p)
                    gaps = [self.number_gap if isinstance(p, Paced)
                            else self.GAP for p in parts]
                    self._play(self._join([paths[p] for p in parts], gaps))
                except (OSError, RuntimeError, ValueError, wave.Error,
                        EOFError):
                    self._restart()
                    if self.fallback:
                        self.fallback.say(" ".join(parts), echo=False)
        finally:
            self.pending -= 1
            self.last_say = time.time()

    def _say_locked(self, sentences):
        for attempt in (1, 2):
            try:
                todo = []
                for s in sentences:              # ungecachte, ohne Doppelte
                    if s not in todo and not self._cached(s):
                        todo.append(s)
                if todo:
                    self._live()
                for sentence in todo:            # alles an Piper geben ...
                    self._send(sentence)
                for sentence in sentences:       # ... und abspielen, sobald
                    path = self._cached(sentence)   # der Satz fertig ist
                    if not path:
                        path = self._receive(sentence)
                    self._play(path)
                return
            except (OSError, RuntimeError, ValueError):
                if attempt == 1:
                    self._restart()
                else:
                    print("Piper nicht verfügbar, nutze Fallback")
                    if self.fallback:
                        self.fallback.say(" ".join(sentences), echo=False)

    # --- Vorladen ------------------------------------------------------
    def preload(self, texts, low=False):
        """Texte im Hintergrund vorberechnen (blockiert nicht).

        low=True: nur in Ruhephasen (idle_after Sekunden ohne Ansage), damit
        Vosk beim Start nicht ausgebremst wird – z. B. für Zahlen.
        """
        target = self.low_queue if low else self.queue
        for text in texts:
            for sentence in self.split(text):
                if isinstance(sentence, Paced):   # gebündelt, langsam
                    self.paced_queue.put(sentence)
                else:
                    target.put(sentence)

    def _next(self):
        """Nächster Vorlade-Satz: normale Queue zuerst, in Ruhephasen dann
        die übrigen; Messwerte am Stück (nur ein Tempowechsel)."""
        while True:
            idle = time.time() - self.last_say >= self.idle_after
            order = [self.queue]
            if idle:
                order = ([self.paced_queue, self.queue, self.low_queue]
                         if self.piper.rate != 1.0 else
                         [self.queue, self.low_queue, self.paced_queue])
            for q in order:
                try:
                    return q.get_nowait()
                except queue.Empty:
                    pass
            try:
                return self.queue.get(timeout=0.5)
            except queue.Empty:
                pass

    def _preloader(self):
        done = 0
        while True:
            sentence = self._next()
            if sentence is None:
                return
            while self.pending:                  # echte Ansagen zuerst
                time.sleep(0.2)
            with self.lock:
                if self._cached(sentence):
                    continue
                try:
                    self.piper.set_rate(self.number_rate if isinstance(
                        sentence, Paced) else 1.0)
                    self._send(sentence)
                    self._receive(sentence)
                    done += 1
                except (OSError, RuntimeError, ValueError):
                    self._restart()
                if self.piper.rate != 1.0 and self.paced_queue.empty():
                    self.piper.set_rate(1.0)     # Messwerte fertig
            if self.queue.empty() and self.low_queue.empty() and \
                    self.paced_queue.empty() and done:
                print("Sprach-Cache: {} Sätze vorberechnet".format(done))
                done = 0

    def close(self):
        self.queue.put(None)
        self.piper.stop()
        shutil.rmtree(self.outdir, ignore_errors=True)


class SpeechFactory:
    """Wählt Piper als Standard, espeak-ng (R2D2) als Fallback."""

    @staticmethod
    def create(binary, model, device="default", cache_dir=None,
               number_rate=1.2, number_gap=0.25):
        fallback = SpeechOutput(device=device)
        missing = [f for f in (binary, model, model + ".json")
                   if not os.path.isfile(f)]
        if missing:
            print("Piper unvollständig ({}), nutze espeak-ng"
                  .format(", ".join(missing)))
            return fallback
        print("Sprachausgabe: Piper ({})".format(os.path.basename(model)))
        return PiperSpeech(binary, model, device, fallback,
                           cache_dir=cache_dir, number_rate=number_rate,
                           number_gap=number_gap)


class ToneFeedback:
    """Erzeugt kurze Signaltöne beim Start und spielt sie per aplay ab."""

    TONES = {
        "start": [(880, 0.09), (1320, 0.12)],   # aufsteigend: hört zu
        "stop": [(660, 0.09), (440, 0.14)],     # absteigend: Fenster zu
        "alarm": [(988, 0.15), (0, 0.08), (988, 0.15), (0, 0.08),
                  (988, 0.15)],                  # dreifach: Timer/Wecker
    }

    def __init__(self, device="default", volume=0.4, rate=16000):
        self.device = device
        self.dir = tempfile.mkdtemp(prefix="tones-")
        self.files = {name: self._write(name, seq, volume, rate)
                      for name, seq in self.TONES.items()}

    def _write(self, name, sequence, volume, rate):
        path = os.path.join(self.dir, name + ".wav")
        frames = bytearray()
        fade = int(rate * 0.01)
        for freq, dur in sequence:
            n = int(rate * dur)
            for i in range(n):
                env = min(1.0, i / fade, (n - i) / fade)
                sample = volume * env * math.sin(2 * math.pi * freq * i / rate)
                frames += struct.pack("<h", int(sample * 32767))
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(frames))
        return path

    def play(self, name):
        subprocess.run(["aplay", "-q", "-D", self.device, self.files[name]])

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class NullLeds:
    """Ersatz, wenn keine LEDs ansteuerbar sind."""

    def show(self, state):
        pass

    def close(self):
        pass


class LedIndicator:
    """APA102-LEDs des ReSpeaker 2-Mic HAT per SPI (spidev).

    num:        Anzahl LEDs (2-Mic HAT: 3)
    bus/device: SPI-Bus und Chip-Select (2-Mic HAT: 0/1)
    brightness: Helligkeit 0..31
    """

    COLORS = {
        "off": (0, 0, 0),
        "listen": (0, 0, 255),
        "busy": (0, 255, 0),
        "error": (255, 0, 0),
    }

    def __init__(self, num=3, bus=0, device=1, brightness=6):
        import spidev
        self.num, self.brightness = num, max(0, min(31, brightness))
        self.spi = spidev.SpiDev()
        self.spi.open(bus, device)
        self.spi.max_speed_hz = 8000000
        self.show("off")

    @staticmethod
    def create(**kwargs):
        try:
            leds = LedIndicator(**kwargs)
        except (ImportError, OSError) as e:
            print("LEDs nicht verfügbar ({}), weiter ohne LEDs".format(e))
            return NullLeds()
        print("LEDs: APA102 über SPI")
        return leds

    def show(self, state):
        r, g, b = self.COLORS.get(state, (0, 0, 0))
        frame = [0x00] * 4
        frame += [0xE0 | self.brightness, b, g, r] * self.num
        frame += [0xFF] * 4
        self.spi.xfer2(frame)

    def close(self):
        self.show("off")
        self.spi.close()


class SystemStatus:
    """Zustand der Geräteumgebung: ok / keine Shellys / kein Netz.

    led_idle: LED-Zustand im Ruhezustand (nur bei Netzwerkfehler rot)
    message:  Ansage nach dem Wake-Word, solange ein Fehler besteht
    """

    OK, NO_DEVICES, NO_NETWORK = "ok", "keine_observer", "kein_netz"
    MESSAGES = {
        NO_NETWORK: "Keine Netzwerkumgebung erkannt",
        NO_DEVICES: "Keine BLE-Observer gefunden",
    }
    DETAILS = {
        NO_NETWORK: "keine aktiven IPv4-Interfaces",
        NO_DEVICES: "kein Shelly mit BTHome-Geräten erreichbar",
    }

    def __init__(self, retry_interval=60):
        self.state, self.retry_interval = None, retry_interval
        self.changed = False

    @property
    def degraded(self):
        return self.state not in (None, self.OK)

    @property
    def message(self):
        return self.MESSAGES.get(self.state)

    @property
    def led_idle(self):
        return "error" if self.state == self.NO_NETWORK else "off"

    def evaluate(self, networks, reachable):
        """Neuen Zustand bestimmen; gibt den vorherigen zurück."""
        new = self.NO_NETWORK if not networks else \
            self.NO_DEVICES if not reachable else self.OK
        previous = self.state
        if new != previous:
            self.state, self.changed = new, True
            if new == self.OK:
                if previous is not None:
                    print(">>> Netzwerkumgebung wieder in Ordnung")
            else:
                print("!!! {} ({})".format(self.MESSAGES[new],
                                           self.DETAILS[new]))
                print("!!! Neuer Versuch alle {} s".format(
                    self.retry_interval))
        return previous

    def take_changed(self):
        changed, self.changed = self.changed, False
        return changed


class Feedback:
    """Bündelt LED- und Tonrückmeldung für die Zustände der WakeSession."""

    UNKNOWN = "Befehl unbekannt"

    def __init__(self, leds, tones, speech=None, status=None):
        self.leds, self.tones, self.speech = leds, tones, speech
        self.status = status

    def listening(self):
        self.leds.show("listen")
        self.tones.play("start")

    def busy(self):
        self.leds.show("busy")

    def unknown(self, announce=False):
        """Rot; mit announce zusätzlich Ansage und neuer Startton."""
        self.leds.show("error")
        if announce and self.speech:
            self.speech.say(self.UNKNOWN)
            self.leds.show("listen")
            self.tones.play("start")
        else:
            time.sleep(0.3)
            self.leds.show("listen")

    def timeout(self):
        self.idle()
        self.tones.play("stop")

    def warn(self):
        """Fehlerzustand nach dem Wake-Word ansagen."""
        if self.status and self.status.message and self.speech:
            self.speech.say(self.status.message)

    def spoken_count(self):
        return getattr(self.speech, "spoken_count", 0)

    def done(self):
        """Ende-Ton nach einem Befehl mit Sprachausgabe."""
        self.tones.play("stop")

    def idle(self):
        self.leds.show(self.status.led_idle if self.status else "off")

    def close(self):
        self.leds.close()
        self.tones.close()


class VolumeControl:
    """Lautstärke der Ausgabe über den ALSA-Mixer (amixer -M, dB-gerecht).

    card/control:    Soundkarte und Mixer-Regler (aus AudioHardware)
    step:            Schrittweite für lauter/leiser in Prozent
    minimum/maximum: Grenzen in Prozent (minimum > 0: nie ganz stumm)
    state_file:      hier wird die Lautstärke für den nächsten Start gemerkt
    """

    NUMBERS = ["eins", "zwei", "drei", "vier", "fünf",
               "sechs", "sieben", "acht", "neun", "zehn"]

    def __init__(self, speech, tones, card=None, control=None,
                 step=10, minimum=10, maximum=100,
                 state_file="~/.voice_volume"):
        self.speech, self.tones = speech, tones
        self.card, self.control = card, control
        self.step, self.minimum, self.maximum = step, minimum, maximum
        self.state_file = os.path.expanduser(state_file)

    def _amixer(self, *args):
        return subprocess.run(
            ["amixer", "-M", "-c", self.card] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, check=True).stdout

    def get(self):
        match = re.search(r"\[(\d+)%\]", self._amixer("sget", self.control))
        if not match:
            raise ValueError("keine Prozentangabe von amixer")
        return int(match.group(1))

    def set(self, percent):
        percent = max(self.minimum, min(self.maximum, int(percent)))
        self._amixer("sset", self.control, "{}%".format(percent))
        try:
            with open(self.state_file, "w") as f:
                f.write(str(percent))
        except OSError:
            pass
        return percent

    def available(self):
        if not (self.card and self.control):
            print("Lautstärke-Regelung nicht verfügbar: kein Mixer-Regler")
            return False
        try:
            print("Lautstärke: {} {} % ({})".format(
                self.control, self.get(), self.card))
            return True
        except (OSError, subprocess.CalledProcessError, ValueError) as e:
            print("Lautstärke-Regelung nicht verfügbar: {}".format(e))
            return False

    def restore(self):
        try:
            with open(self.state_file) as f:
                percent = int(f.read().strip())
        except (OSError, ValueError):
            return
        print("Lautstärke wiederhergestellt: {} %".format(self.set(percent)))

    def _change(self, direction):
        try:
            current = self.get()
            if direction > 0:
                if current >= self.maximum:
                    self.speech.say("Maximale Lautstärke")
                    return
                target = (current // self.step + 1) * self.step
            else:
                if current <= self.minimum:
                    self.speech.say("Minimale Lautstärke")
                    return
                target = (-(-current // self.step) - 1) * self.step
            print("  Lautstärke {} % -> {} %".format(current, self.set(target)))
        except (OSError, subprocess.CalledProcessError, ValueError) as e:
            print("  Lautstärke-Fehler: {}".format(e))
            return
        self.tones.play("start")

    def louder(self):
        self._change(+1)

    def quieter(self):
        self._change(-1)

    def level(self, n):
        try:
            print("  Lautstärke -> {} %".format(self.set(n * 10)))
        except (OSError, subprocess.CalledProcessError, ValueError) as e:
            print("  Lautstärke-Fehler: {}".format(e))
            return
        self.tones.play("start")

    def announce(self):
        try:
            self.speech.say("Lautstärke {}".format(
                SpokenText.phrase(self.get(), "Prozent")))
        except (OSError, subprocess.CalledProcessError, ValueError):
            self.speech.say("Lautstärke nicht lesbar")

    def register(self, dispatcher):
        self.ok = self.available()
        if not self.ok:
            return
        self.restore()
        dispatcher.register("lauter", self.louder, listed=False)
        dispatcher.register("leiser", self.quieter, listed=False)
        dispatcher.register("lautstärke", self.announce, listed=False)
        for n, word in enumerate(self.NUMBERS, start=1):
            dispatcher.register("lautstärke {}".format(word),
                                lambda n=n: self.level(n), listed=False,
                                group="lautstärke")
        dispatcher.describe_group("lautstärke", "lautstärke eins … zehn")

    def help_text(self):
        if not getattr(self, "ok", False):
            return ""
        return "Lautstärke: lauter, leiser, oder Lautstärke eins bis zehn"


class AudioPlayer:
    """Spielt Dateien und Streams mit mpv im Hintergrund ab.

    Für das Wake-Word wird die Wiedergabe "suspendiert": mpv wird beendet
    (gibt das Audiogerät frei, damit Töne/Sprache sicher hörbar sind) und
    danach neu gestartet – bei Dateien an der gemerkten Position.

    audio_device: mpv-Ausgabegerät, z. B. "alsa/default"; None = mpv-Standard
    volume:       Wiedergabelautstärke in % der Mixer-Lautstärke (mpv)
    """

    TAG = "voice-mpv-"             # Kennung eigener mpv-Prozesse

    def __init__(self, audio_device=None, volume=40):
        self.audio_device, self.volume = audio_device, volume
        self.sock_path = os.path.join(tempfile.gettempdir(),
                                      "{}{}.sock".format(self.TAG,
                                                         os.getpid()))
        self.proc = None
        self.current = None        # {"source", "file", "title"}
        self.suspended = None      # Startposition bei Fortsetzung
        self.started = 0.0         # Startzeit des laufenden mpv
        self.output = collections.deque(maxlen=12)   # letzte mpv-Zeilen
        self.on_fail = None        # Aufruf(titel) bei Abbruch kurz nach Start
        n = self.kill_orphans()
        if n:
            print("  {} verwaiste Wiedergabe{} beendet".format(
                n, "" if n == 1 else "n"))
        atexit.register(self.close)

    def kill_orphans(self):
        """Alle mpv-Prozesse dieses Programms beenden, die nicht der
        aktuelle sind (z. B. nach einem Absturz übrig geblieben)."""
        own = self.proc.pid if self.proc else None
        killed = 0
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open("/proc/{}/cmdline".format(pid), "rb") as f:
                    args = f.read().split(b"\0")
            except OSError:
                continue
            if int(pid) == own or not args or \
                    not os.path.basename(args[0]).startswith(b"mpv"):
                continue
            if any(self.TAG.encode() in a for a in args):
                try:
                    os.kill(int(pid), signal.SIGTERM)
                    killed += 1
                except OSError:
                    pass
        return killed

    def available(self):
        return shutil.which("mpv") is not None

    def _spawn(self, start=0):
        cmd = ["mpv", "--no-video", "--quiet", "--msg-level=all=warn",
               "--volume={}".format(self.current.get("volume")
                                    or self.volume),
               "--input-ipc-server=" + self.sock_path]
        if self.audio_device:
            cmd.append("--audio-device=" + self.audio_device)
        if start:
            cmd.append("--start={:.1f}".format(start))
        cmd.append(self.current["source"])
        self.output.clear()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT,
                                     universal_newlines=True,
                                     errors="replace")
        self.started = time.time()
        threading.Thread(target=self._collect, args=(self.proc,),
                         daemon=True).start()

    def _collect(self, proc):
        """mpv-Warnungen und -Fehler sofort ins Log (z. B. Audiogerät
        belegt: mpv spielt dann stumm weiter) und für die Diagnose puffern."""
        try:
            for line in proc.stdout:
                line = line.strip()
                if line:
                    self.output.append(line)
                    print("   mpv: " + line)
        except (OSError, ValueError):
            pass

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def _position(self):
        """Aktuelle Abspielposition (Sekunden) per mpv-IPC, sonst 0."""
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(1)
            s.connect(self.sock_path)
            s.sendall(b'{"command": ["get_property", "time-pos"]}\n')
            data = b""
            while b"\n" not in data:
                data += s.recv(4096)
            s.close()
            for line in data.decode("utf-8", "ignore").splitlines():
                msg = json.loads(line)
                if "data" in msg and msg["data"] is not None:
                    return float(msg["data"])
        except (OSError, ValueError):
            pass
        return 0

    def play(self, source, is_file=False, title=None, volume=None):
        """is_file: Position beim Anhalten merken und dort fortsetzen
        (Dateien, auch Podcast-Folgen im Netz); False = Live-Stream.
        volume: mpv-Lautstärke in % für diese Wiedergabe (z. B. leise
        abgemischte Podcasts lauter); None = Standard (music_volume).
        mpv rechnet kubisch: 40 % sind nur etwa -24 dB."""
        self.stop()
        if not self.available():
            print("  mpv fehlt (sudo apt install mpv)")
            return False
        self.current = {"source": source, "file": is_file,
                        "title": title or source, "volume": volume}
        print("  spiele:", self.current["title"])
        self._spawn()
        return True

    def playing(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        """Wiedergabe beenden (auch angehaltene). Rückgabe: was lief."""
        was = self.current["title"] if self.current else None
        self._kill()
        self.current, self.suspended = None, None
        if self.kill_orphans() and not was:
            was = "verwaiste Wiedergabe"
        return was

    def suspend(self):
        """Vor dem Zuhören: Wiedergabe anhalten und Gerät freigeben."""
        if self.playing():
            pos = self._position() if self.current["file"] else 0
            self._kill()
            self.suspended = pos

    def resume(self):
        """Nach dem Befehl: angehaltene Wiedergabe fortsetzen."""
        if self.suspended is not None and self.current:
            start, self.suspended = self.suspended, None
            self._spawn(start)

    FAIL_WINDOW = 5.0              # s: Ende so kurz nach Start = Fehler

    def poll(self):
        """Dateiende erkennen und aufräumen; endet mpv kurz nach dem Start
        von selbst, ist etwas schiefgegangen -> Meldungen ins Log."""
        if self.proc and self.proc.poll() is not None \
                and self.suspended is None:
            code, title = self.proc.returncode, (self.current or {}).get(
                "title", "?")
            early = time.time() - self.started < self.FAIL_WINDOW
            self.proc, self.current = None, None
            if early:
                time.sleep(0.1)                  # Lese-Thread aufholen lassen
                print("!! Wiedergabe '{}' nach {:.1f} s beendet (mpv-Code "
                      "{}{})".format(title, time.time() - self.started, code,
                                     "" if self.output else
                                     ", keine Meldung von mpv"))
                if self.on_fail:
                    self.on_fail(title)

    def close(self):
        self.stop()
        try:
            os.remove(self.sock_path)
        except OSError:
            pass


class NoticeQueue:
    """Ansagen aus Hintergrund-Threads (Timer, Wecker, ...) – ausgeführt in
    der Hauptschleife, wenn gerade niemand spricht und kein Fenster offen
    ist. So kollidieren sie nie mit anderen Ansagen; laufende Wiedergabe
    wird dafür kurz angehalten."""

    def __init__(self, player=None, quiet=None):
        self.player, self.quiet = player, quiet
        self.items = queue.Queue()

    def add(self, func):
        self.items.put(func)

    def run_pending(self):
        """Hauptthread. True = es wurde etwas angesagt."""
        ran = False
        while True:
            try:
                func = self.items.get_nowait()
            except queue.Empty:
                return ran
            if self.quiet and self.quiet.active():
                print("  Ansage in der Ruhezeit unterdrückt")
                continue
            if self.player:
                self.player.suspend()
            try:
                func()
            except Exception as e:
                print("  Ansage fehlgeschlagen: {}".format(e))
            finally:
                if self.player:
                    self.player.resume()
            ran = True


class AlarmBell:
    """Klingeln für Timer und Wecker: Dreifachton, alle paar Sekunden, mit
    Ansage (erste und jede dritte Runde). Endet mit "stopp" oder nach
    max_seconds – im Schlaf-Modus hört das Mikrofon nichts, dann endet es
    von selbst."""

    INTERVAL = 4.0                   # s zwischen zwei Runden

    def __init__(self, tones, speech, player=None):
        self.tones, self.speech, self.player = tones, speech, player
        self.text, self.until, self.next, self.round = None, 0, 0, 0
        self.on_end = None

    @property
    def ringing(self):
        return self.text is not None

    def start(self, text, max_seconds=60, on_end=None):
        if self.player:
            self.player.suspend()
        self.text, self.on_end = text, on_end
        self.until = time.time() + max_seconds
        self.next, self.round = 0, 0
        print("  Alarm: {} (max. {} s)".format(text, max_seconds))

    def step(self):
        """Hauptthread, jede Runde der Hauptschleife. True = Ton gespielt."""
        if not self.ringing:
            return False
        now = time.time()
        if now >= self.until:
            print("  Alarm beendet (Zeit abgelaufen)")
            self._end()
            return False
        if now < self.next:
            return False
        self.tones.play("alarm")
        if self.round % 3 == 0:
            self.speech.say(self.text)
        self.round += 1
        self.next = time.time() + self.INTERVAL
        return True

    def stop(self):
        """Für StopController: Name, wenn geklingelt wurde."""
        if not self.ringing:
            return None
        self._end(quiet=True)
        return "Alarm"

    def _end(self, quiet=False):
        """quiet (per "stopp"): kein Nachlauf, Wiedergabe bleibt aus."""
        on_end, self.on_end, self.text = self.on_end, None, None
        if quiet:
            return
        if on_end:
            try:
                on_end()
                return
            except Exception as e:
                print("  Alarm-Nachlauf fehlgeschlagen: {}".format(e))
        if self.player:
            self.player.resume()


class StopController:
    """Zentrales "stopp": beendet alles, was gerade läuft.

    Komponenten melden sich mit register(name, funktion) an. Die Funktion
    beendet ihre Aktion und gibt zurück, was lief (Text) – oder None.
    """

    def __init__(self):
        self.targets = []

    def register(self, name, func):
        self.targets.append((name, func))

    def stop_all(self):
        stopped = []
        for name, func in self.targets:
            try:
                result = func()
            except Exception as e:
                print("  stopp {}: {}".format(name, e))
                continue
            if result:
                stopped.extend(result if isinstance(result, list)
                               else ["{} ({})".format(name, result)
                                     if isinstance(result, str)
                                     and result != name else name])
        print("  stopp: {}".format(", ".join(stopped) or "nichts lief"))
        return stopped


class SkillCache:
    """Kleiner JSON-Speicher für Skills (z. B. aufgelöste Radio-IDs)."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def get(self, skill, key, default=None):
        return self.data.get(skill, {}).get(key, default)

    def set(self, skill, key, value):
        with self.lock:
            self.data.setdefault(skill, {})[key] = value
            try:
                with open(self.path, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
            except OSError as e:
                print("  Cache nicht speicherbar: {}".format(e))


class SkillContext:
    """Was ein Skill nutzen darf: Sprache, Töne, Lautstärke, Player, Cache."""

    def __init__(self, speech, tones, volume, player, cache, base_dir,
                 stats=None, shellys=None, sleep=None, settings=None,
                 search=None, confirm=None, grammar_changed=None,
                 network_ok=None, notices=None, alarm=None,
                 request_exit=None):
        self.sleep, self.settings = sleep, settings
        self._search = search
        self._confirm, self._grammar_changed = confirm, grammar_changed
        self._network_ok = network_ok
        self._notices, self._alarm = notices, alarm
        self._request_exit = request_exit
        self.vocabulary = None          # Wortschatz (für Namensprüfungen)
        self.backup = getattr(settings, "backup", None)
        self.speech, self.tones, self.volume = speech, tones, volume
        self.player, self.cache, self.base_dir = player, cache, base_dir
        self._stats = stats
        self._shellys = shellys

    _skill_configs = None

    def is_service(self):
        """True, wenn das Programm als systemd-Dienst läuft."""
        return ServiceConsole.is_service()

    def exit_program(self, code=0):
        """Programm nach dem laufenden Befehl geordnet beenden; Code != 0
        lässt systemd den Dienst neu starten."""
        if self._request_exit:
            self._request_exit(code)

    def skill_config(self, name):
        """Konfiguration eines anderen Skills aus skills.json (nur lesen),
        z. B. die Koordinaten des Heimatorts aus "weather"."""
        return dict((self._skill_configs or {}).get(name) or {})

    def announce(self, func):
        """Ansage aus einem Hintergrund-Thread anmelden; func läuft in der
        Hauptschleife, sobald Ruhe ist (z. B. lambda: speech.say(...))."""
        if self._notices:
            self._notices.add(func)

    def ring(self, text, max_seconds=60, on_end=None):
        """Klingeln starten (Timer/Wecker) – aus der Hauptschleife oder per
        announce(lambda: ctx.ring(...)). on_end läuft danach (z. B. Radio)."""
        if self._alarm:
            self._alarm.start(text, max_seconds, on_end)

    def network_ok(self):
        """False, wenn das System gerade kein Netz hat (rote LED)."""
        return self._network_ok() if self._network_ok else True

    def confirm(self, question, accept, on_yes, on_no=None, timeout=8.0):
        """Sicherheitsrückfrage: question sagen, nur die Antwort `accept`
        (z. B. "ja einschalten") führt on_yes aus, sonst on_no."""
        if not self._confirm:
            return False
        self._confirm(question, accept, on_yes, on_no, timeout)
        return True

    def grammar_changed(self):
        """Befehle wurden geändert -> Erkennung im Ruhezustand neu bauen."""
        if self._grammar_changed:
            self._grammar_changed()

    def search_devices(self):
        """Ganzes Netz neu nach Shellys durchsuchen (dauert einige
        Sekunden); danach liefert shellys() die neue Liste."""
        if self._search:
            self._search()

    def shellys(self):
        """(generation, [{id, host, name, model, gen}]) aller Gen2+-Shellys
        der letzten Netzsuche; generation steigt mit jeder neuen Suche."""
        if not self._shellys:
            return 0, []
        return self._shellys()

    def stats(self):
        """Programmdaten für Skills: Sensoren, Observer, Skills, Laufzeit…"""
        return self._stats() if self._stats else {}

    def path(self, name):
        """Relativer Pfad bezogen auf den Programmordner."""
        return name if os.path.isabs(name) else \
            os.path.join(self.base_dir, name)

    text = SpokenText               # Namens-/Zahlenregeln für Skills

    @staticmethod
    def number(value):
        """Zahl sprechbar machen: -2.4 -> "minus 2"."""
        return SpokenText.number(value)


class Skill:
    """Basisklasse für Skills im Ordner skills/.

    name:   Schlüssel in skills.json (dort u. a. "enabled": false möglich)
    title:  sprechbarer Name für "liste skills" (Standard: name)
    config: Abschnitt aus skills.json als dict

    Überschreibbar: setup(), register(dispatcher), help_text(), poll(),
    close(). setup() darf Netzwerkzugriffe machen (läuft einmal beim Start).
    """

    name = "skill"
    title = None
    devices = False     # True: liefert Geräte -> zuerst laden, Liste vorab

    def __init__(self, ctx, config):
        self.ctx, self.config = ctx, config

    def setup(self):
        pass

    def register(self, dispatcher):
        pass

    def help_text(self):
        return ""

    def poll(self):
        pass

    def stop(self):
        """Bei "stopp": laufende Aktion beenden; Rückgabe was lief/None."""
        return None

    def close(self):
        pass


class SkillManager:
    """Lädt alle Skills aus skills/*.py und konfiguriert sie per skills.json.

    In den Skill-Dateien stehen Skill und SkillContext ohne Import bereit.
    """

    def __init__(self, ctx, skills_dir, config_path):
        self.ctx, self.skills_dir = ctx, skills_dir
        self.config = self._read_config(config_path)
        ctx._skill_configs = self.config
        self.skills = []
        self.disabled = []          # Namen
        self.failed = []            # (Name, Grund)

    @staticmethod
    def _read_config(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except OSError:
            print("Hinweis: {} fehlt, Skills ohne Konfiguration".format(path))
        except ValueError as e:
            print("Fehler in {}: {}".format(path, e))
        return {}

    def _load_module(self, path):
        name = "skill_" + os.path.splitext(os.path.basename(path))[0]
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        module.Skill, module.SkillContext = Skill, SkillContext
        spec.loader.exec_module(module)
        return [obj for obj in vars(module).values()
                if isinstance(obj, type) and issubclass(obj, Skill)
                and obj is not Skill]

    def load(self):
        """Geräte-Skills (devices=True) zuerst – ihre Gerätelisten stehen
        damit direkt hinter den Sensoren –, danach "Lade Skills ..." und
        alle übrigen."""
        classes = self._collect()
        first = [c for c in classes if getattr(c, "devices", False)]
        rest = [c for c in classes if c not in first]
        started = [cls.name for cls in first if self._start(cls, quiet=True)]
        print("Lade Skills ...")
        for name in started:
            print("Skill geladen: {}".format(name))
        for cls in rest:
            self._start(cls)

    def _collect(self):
        """Skill-Klassen aller Dateien in skills/ (alphabetisch)."""
        if not os.path.isdir(self.skills_dir):
            print("Kein Skill-Ordner {}".format(self.skills_dir))
            return []
        classes = []
        for fname in sorted(os.listdir(self.skills_dir)):
            if not fname.endswith(".py") or fname.startswith("_"):
                continue
            path = os.path.join(self.skills_dir, fname)
            try:
                classes.extend(self._load_module(path))
            except Exception as e:
                reason = self._reason(e)
                print("Skill-Datei {} fehlerhaft: {}".format(fname, reason))
                self.failed.append((os.path.splitext(fname)[0], reason))
        return classes

    def _start(self, cls, quiet=False):
        cfg = self.config.get(cls.name, {})
        if cfg.get("enabled", True) is False:
            print("Skill {} deaktiviert".format(cls.name))
            self.disabled.append(cls.name)
            return False
        try:
            skill = cls(self.ctx, cfg)
            skill.setup()
        except Exception as e:
            reason = self._reason(e)
            print("Skill {} nicht gestartet: {}".format(cls.name, reason))
            self.failed.append((cls.name, reason))
            return False
        self.skills.append(skill)
        if not quiet:
            print("Skill geladen: {}".format(cls.name))
        return True

    @staticmethod
    def _reason(error):
        if isinstance(error, SyntaxError):
            return "SyntaxError in Zeile {}".format(error.lineno)
        return "{}: {}".format(type(error).__name__, error)

    @staticmethod
    def title(skill):
        return skill.title or skill.name

    def register(self, dispatcher):
        for skill in self.skills:
            try:
                skill.register(dispatcher)
            except Exception as e:
                print("Skill {}: Registrierung fehlgeschlagen: {}"
                      .format(skill.name, e))
        dispatcher.register_list("skills", self.announce)
        dispatcher.register_list("fähigkeiten", self.announce, listed=False)

    def announce(self):
        """Gibt alle Skills mit Status aus (Konsole) und sagt sie an."""
        print("Skills:")
        for skill in self.skills:
            print("  {:<12} {:<12} ({})".format("aktiv", skill.name,
                                               self.title(skill)))
        for name in self.disabled:
            print("  {:<12} {}".format("deaktiviert", name))
        for name, reason in self.failed:
            print("  {:<12} {:<12} – {}".format("fehlerhaft", name, reason))

        self.ctx.speech.say(self.text())

    def text(self):
        """Gesprochene Skill-Liste (auch zum Vorladen)."""
        titles = sorted(self.title(s) for s in self.skills)
        parts = ["Aktive Skills: {}".format(", ".join(titles)) if titles
                 else "Keine Skills aktiv"]
        extra = []
        for count, word in ((len(self.disabled), "deaktiviert"),
                            (len(self.failed), "fehlerhaft")):
            if count:
                extra.append("{} {} {}".format(
                    count, "Skill" if count == 1 else "Skills", word))
        if extra:
            parts.append(", ".join(extra))
        return ". ".join(parts) + "."

    def poll(self):
        for skill in self.skills:
            try:
                skill.poll()
            except Exception as e:
                print("Skill {}: {}".format(skill.name, e))

    def stop(self):
        """Alle Skills stoppen; Liste der Skills, die etwas beendet haben."""
        stopped = []
        for skill in self.skills:
            try:
                if skill.stop():
                    stopped.append(self.title(skill))
            except Exception as e:
                print("Skill {}: {}".format(skill.name, e))
        return stopped

    def close(self):
        for skill in self.skills:
            try:
                skill.close()
            except Exception:
                pass


class SensorCatalog:
    """BTHome-Objekt-IDs (https://bthome.io/format/) -> Messgröße + Einheit."""

    OBJ_IDS = {
        1: "batterie",
        2: "temperatur", 69: "temperatur", 87: "temperatur", 88: "temperatur",
        3: "luftfeuchtigkeit", 46: "luftfeuchtigkeit",
        4: "luftdruck",
        5: "helligkeit",
        8: "taupunkt",
        12: "spannung", 74: "spannung",
        13: "feinstaub fein",   # PM2.5
        14: "feinstaub grob",   # PM10
        18: "kohlendioxid",
        19: "voc",
        20: "bodenfeuchte", 47: "bodenfeuchte",
    }

    UNITS = {
        "batterie": "Prozent",
        "temperatur": "Grad Celsius",
        "luftfeuchtigkeit": "Prozent",
        "luftdruck": "Hektopascal",
        "helligkeit": "Lux",
        "taupunkt": "Grad Celsius",
        "spannung": "Volt",
        "feinstaub fein": "Mikrogramm pro Kubikmeter",
        "feinstaub grob": "Mikrogramm pro Kubikmeter",
        "kohlendioxid": "Partikel pro Million",
        "voc": "Mikrogramm pro Kubikmeter",
        "bodenfeuchte": "Prozent",
        # Werte ohne Standard-ID: Namen im Shelly vergeben
        "luftqualität": "Punkte",
        "schallpegel": "Dezibel",
    }

    # Englische Shelly-Standardnamen -> deutsche Messgröße
    ENGLISH = {
        "temperature": "temperatur", "temp": "temperatur",
        "humidity": "luftfeuchtigkeit", "pressure": "luftdruck",
        "illuminance": "helligkeit", "illumination": "helligkeit",
        "lux": "helligkeit", "co2": "kohlendioxid",
        "carbon dioxide": "kohlendioxid", "battery": "batterie",
        "voltage": "spannung", "dewpoint": "taupunkt",
        "dew point": "taupunkt", "moisture": "bodenfeuchte",
        "soil moisture": "bodenfeuchte", "tvoc": "voc",
        "pm2.5": "feinstaub fein", "pm10": "feinstaub grob",
        "air quality": "luftqualität", "sound level": "schallpegel",
    }

    def measure(self, name, obj_id):
        """Sensorname (ggf. übersetzt) hat Vorrang, sonst obj_id-Tabelle."""
        if name:
            raw = " ".join(name.lower().split())
            return self.ENGLISH.get(raw) or SpokenText.normalize(raw) or None
        return self.OBJ_IDS.get(obj_id)

    def fallback(self, obj_id):
        """Messgröße allein aus der obj_id (für unsprechbare Namen)."""
        return self.OBJ_IDS.get(obj_id)

    # Wortteile -> Einheit, für frei vergebene Namen (Reihenfolge zählt)
    KEYWORDS = [
        ("taupunkt", "Grad Celsius"), ("temp", "Grad Celsius"),
        ("feucht", "Prozent"), ("druck", "Hektopascal"),
        ("hell", "Lux"), ("licht", "Lux"), ("lux", "Lux"),
        ("kohlendioxid", "Partikel pro Million"),
        ("co2", "Partikel pro Million"),
        ("feinstaub", "Mikrogramm pro Kubikmeter"),
        ("voc", "Mikrogramm pro Kubikmeter"),
        ("batterie", "Prozent"), ("akku", "Prozent"),
        ("spannung", "Volt"), ("schall", "Dezibel"), ("lärm", "Dezibel"),
        ("qualität", "Punkte"),
    ]

    def unit(self, *measures):
        """Einheit zur ersten passenden Messgröße.

        Aufruf mit (obj_id-Messgröße, Name, ...): die obj_id-Messgröße ist
        eindeutig und hat Vorrang; frei vergebene Namen werden über
        Wortteile erkannt (z. B. "luftfeuchte" -> Prozent).
        """
        for measure in measures:
            if measure and measure in self.UNITS:
                return self.UNITS[measure]
        for measure in measures:
            for key, unit in self.KEYWORDS:
                if measure and key in measure:
                    return unit
        return ""


class GatewayError(requests.RequestException):
    """Gateway nicht erreichbar oder fehlerhafte Antwort (lesbare Meldung)."""


class ShellyGateway:
    """RPC-Zugriff auf ein Shelly mit BTHome-Komponenten.

    connect_timeout: Sekunden für den Verbindungsaufbau (schwaches WLAN!)
    read_timeout:    Sekunden für die Antwort
    retries:         Wiederholungen bei Timeout/Verbindungsfehler
    pause:           Sekunden Pause zwischen den Versuchen
    """

    def __init__(self, host, connect_timeout=8, read_timeout=10,
                 retries=3, pause=1, name=None):
        self.host, self.name = host, name or host
        self.timeout = (connect_timeout, read_timeout)
        self.retries, self.pause = retries, pause
        self.url = "http://{}/rpc".format(host)

    @staticmethod
    def _describe(error):
        if isinstance(error, requests.ConnectTimeout):
            return "Zeitüberschreitung beim Verbinden"
        if isinstance(error, requests.ReadTimeout):
            return "keine Antwort"
        return "Verbindung fehlgeschlagen"

    def _call(self, method, params):
        payload = {"id": 1, "method": method, "params": params}
        for attempt in range(self.retries + 1):
            try:
                r = requests.post(self.url, json=payload,
                                  timeout=self.timeout)
                break
            except (requests.ConnectionError, requests.Timeout) as e:
                if attempt == self.retries:
                    raise GatewayError("Gateway {}: {} ({} Versuche)".format(
                        self.host, self._describe(e), attempt + 1))
                time.sleep(self.pause)
        try:
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            raise GatewayError("Gateway {}: ungültige Antwort ({})"
                               .format(self.host, e))
        if "error" in data:
            raise GatewayError("Gateway {}: RPC-Fehler {}"
                               .format(self.host, data["error"]))
        return data["result"]

    def call(self, method, params=None):
        """Beliebiger RPC-Aufruf (z. B. Switch.Set)."""
        return self._call(method, params or {})

    def components(self, dynamic_only=True):
        """Komponenten; dynamic_only=True liefert u. a. BTHome-Geräte und
        -Sensoren (klein und schnell)."""
        items, offset = [], 0
        while True:
            res = self._call("Shelly.GetComponents",
                             {"offset": offset, "dynamic_only": dynamic_only})
            items.extend(res.get("components", []))
            offset = len(items)
            if not res.get("components") or offset >= res.get("total", 0):
                return items

    def read(self, sensor_id):
        data = self._call("BTHomeSensor.GetStatus", {"id": sensor_id})
        ts = data.get("last_updated_ts")
        age = time.time() - ts if ts else None
        return data.get("value"), age


class NetworkInfo:
    """Erkennt die eigenen IPv4-Netze (alle aktiven Interfaces).

    Übersprungen werden Loopback, Container-/VPN-Interfaces und link-local.
    max_prefix: größere Netze als /max_prefix werden nur im /24 um die
                eigene Adresse gescannt (Schutz vor Riesen-Scans)
    """

    SKIP = ("lo", "docker", "br-", "veth", "virbr", "tun", "tap", "wg",
            "zt", "tailscale")

    def __init__(self, max_prefix=22):
        self.max_prefix = max_prefix

    def _skip(self, ifname):
        return ifname == "lo" or ifname.startswith(self.SKIP[1:])

    @staticmethod
    def _run(args):
        try:
            return subprocess.run(args, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,
                                  universal_newlines=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def _from_json(self):
        try:
            data = json.loads(self._run(["ip", "-j", "-4", "addr"]) or "[]")
        except ValueError:
            return None
        found = []
        for iface in data:
            if iface.get("operstate") == "DOWN":
                continue
            for a in iface.get("addr_info", []):
                if a.get("family") == "inet" and a.get("local"):
                    found.append((iface.get("ifname", "?"),
                                  "{}/{}".format(a["local"], a["prefixlen"])))
        return found

    def _from_text(self):
        found = []
        for line in self._run(["ip", "-4", "-o", "addr"]).splitlines():
            m = re.match(r"\d+:\s+(\S+)\s+inet\s+(\S+)", line)
            if m:
                found.append((m.group(1), m.group(2)))
        return found

    @staticmethod
    def _from_ioctl():
        """Ohne "ip"-Kommando: Adresse/Netzmaske direkt vom Kernel."""
        try:
            import fcntl
            names = os.listdir("/sys/class/net")
        except (ImportError, OSError):
            return []
        found = []
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for name in names:
            try:
                with open("/sys/class/net/{}/operstate".format(name)) as f:
                    if f.read().strip() == "down":
                        continue
                req = struct.pack("256s", name[:15].encode())
                addr = socket.inet_ntoa(
                    fcntl.ioctl(sock.fileno(), 0x8915, req)[20:24])
                mask = socket.inet_ntoa(
                    fcntl.ioctl(sock.fileno(), 0x891b, req)[20:24])
                found.append((name, "{}/{}".format(addr, mask)))
            except OSError:
                continue
        sock.close()
        return found

    def interfaces(self):
        """[(interface, IPv4Interface)] aller nutzbaren Adressen."""
        raw = self._from_json() or self._from_text() or self._from_ioctl()
        result = []
        for ifname, cidr in raw:
            ifname = ifname.split("@")[0]
            try:
                iface = ipaddress.ip_interface(cidr)
            except ValueError:
                continue
            if self._skip(ifname) or iface.ip.is_loopback \
                    or iface.ip.is_link_local:
                continue
            result.append((ifname, iface))
        return result

    def networks(self, verbose=True):
        """[(interface, eigene IP, zu scannendes Netz)]."""
        result, seen = [], set()
        for ifname, iface in self.interfaces():
            net = iface.network
            if net.prefixlen < self.max_prefix:
                small = ipaddress.ip_network("{}/24".format(iface.ip),
                                             strict=False)
                if verbose:
                    print("  {}: Netz {} ist groß, scanne nur {}".format(
                        ifname, net, small))
                net = small
            if net in seen:
                continue
            seen.add(net)
            result.append((ifname, iface.ip, net))
        return result


class ShellyScanner:
    """Findet Shellys (Gen2/Gen3) im Netz – ohne sie zu bewerten.

    Scan in zwei Stufen, damit auch Geräte mit schwachem WLAN gefunden
    werden: 1) TCP-Test auf Port 80 (mit zweitem Durchgang für Adressen
    ohne Antwort), 2) http://<ip>/shelly nur für Adressen mit offenem Port.
    Zusätzlich mDNS (avahi-browse, _shelly._tcp) und bekannte Adressen.
    """

    def __init__(self, workers=64, port_timeout=3.0, probe_timeout=(8, 10),
                 probe_retries=2, mdns=True):
        self.workers, self.port_timeout = workers, port_timeout
        self.probe_timeout, self.probe_retries = probe_timeout, probe_retries
        self.mdns_enabled = mdns

    # --- einzelne Prüfungen ------------------------------------------------
    def port_open(self, host, port=80):
        try:
            with socket.create_connection((host, port), self.port_timeout):
                return True
        except OSError:
            return False

    def probe(self, host):
        """Antwort von http://<host>/shelly (mit Wiederholungen) oder None."""
        for attempt in range(self.probe_retries + 1):
            try:
                r = requests.get("http://{}/shelly".format(host),
                                 timeout=self.probe_timeout)
                r.raise_for_status()
                data = r.json()
                return data if isinstance(data, dict) else None
            except (requests.ConnectionError, requests.Timeout):
                if attempt < self.probe_retries:
                    time.sleep(1)
            except (requests.RequestException, ValueError):
                return None
        return None

    # --- Quellen -----------------------------------------------------------
    def _mdns(self):
        if not (self.mdns_enabled and shutil.which("avahi-browse")):
            return set()
        try:
            out = subprocess.run(
                ["avahi-browse", "-rpt", "_shelly._tcp"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                universal_newlines=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return set()
        return {f[7] for f in (l.split(";") for l in out.splitlines())
                if len(f) > 7 and f[0] == "=" and f[2] == "IPv4"}

    def _open_hosts(self, networks):
        """Stufe 1: Adressen mit offenem Port 80 (zwei Durchgänge)."""
        todo = [str(ip) for _, own, net in networks
                for ip in net.hosts() if ip != own]
        found = set()
        for attempt in (1, 2):
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                hits = list(pool.map(self.port_open, todo))
            found |= {h for h, ok in zip(todo, hits) if ok}
            todo = [h for h, ok in zip(todo, hits) if not ok]
            if attempt == 1:
                time.sleep(1)          # schlafende WLAN-Module wecken
        return found

    def find(self, networks, known=(), full=True):
        """{host: (antwort von /shelly, {quellen})}.

        full=False fragt nur die bekannten Adressen ab (schnell).
        """
        sources = {}
        for host in known:
            sources.setdefault(host, set()).add("Cache")
        if full:
            for host in self._mdns():
                sources.setdefault(host, set()).add("mDNS")
            for host in self._open_hosts(networks):
                sources.setdefault(host, set()).add("Scan")
        hosts = sorted(sources)
        with ThreadPoolExecutor(max_workers=16) as pool:
            answers = list(pool.map(self.probe, hosts))
        return {h: (a, sources[h]) for h, a in zip(hosts, answers) if a}


class BleObserverRegistry:
    """Verwaltet die BLE-Observer: Shellys mit angelernten BTHome-Geräten.

    Alle anderen Shellys werden ignoriert. Gespeichert (cache_path) werden
    nur Observer, wiedererkannt über ihre Shelly-ID (IP-Wechsel per DHCP).
    Fehlt ein Observer bei max_misses vollständigen Suchen, fliegt er raus.
    """

    BTHOME = ("bthomedevice:", "bthomesensor:")

    def __init__(self, netinfo, scanner, cache_path=None, max_misses=3):
        self.netinfo, self.scanner = netinfo, scanner
        self.cache_path, self.max_misses = cache_path, max_misses
        self.networks = []
        self.entries = self._load_cache()     # shelly-id -> {host, name, ...}
        self.gateways = {}                    # host -> ShellyGateway
        self.shellys = []                     # alle Gen2+ der letzten Suche
        self.generation = 0                   # zählt erfolgreiche Suchen
        self._rebuild()

    # --- Cache ---------------------------------------------------------
    def _load_cache(self):
        try:
            with open(self.cache_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            return {}
        return data.get("observers", {})     # ältere Formate verwerfen

    def _save_cache(self):
        if not self.cache_path:
            return
        try:
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump({"observers": self.entries}, f,
                          ensure_ascii=False, indent=2)
        except OSError as e:
            print("  Observer-Cache nicht speicherbar: {}".format(e))

    def _rebuild(self):
        old, self.gateways = self.gateways, {}
        for entry in self.entries.values():
            host = entry["host"]
            gw = old.get(host) or ShellyGateway(host)
            gw.name = entry.get("name") or host
            self.gateways[host] = gw

    # --- Prüfung -------------------------------------------------------
    def _bthome_devices(self, host):
        """Anzahl angelernter BTHome-Geräte; None = nicht abfragbar."""
        try:
            comps = ShellyGateway(host, retries=1).components()
        except (requests.RequestException, ValueError, KeyError):
            return None
        devices = sum(1 for c in comps
                      if c.get("key", "").startswith("bthomedevice:"))
        sensors = sum(1 for c in comps
                      if c.get("key", "").startswith("bthomesensor:"))
        return devices or (1 if sensors else 0)

    def discover(self, full=True, age=True):
        """BLE-Observer suchen.

        full=False: nur bekannte Observer prüfen (schnell).
        age=False:  fehlende Observer nicht hochzählen (z. B. bei
                    Wiederholungsversuchen im Fehlerzustand).
        """
        self.networks = self.netinfo.networks(verbose=full)
        for ifname, own, net in self.networks:
            print("  Netz {} über {} (eigene IP {})".format(net, ifname, own))
        known = [e["host"] for e in self.entries.values()]
        found = self.scanner.find(self.networks, known,
                                  full=full and bool(self.networks))
        gen2 = {h: v for h, v in found.items() if "gen" in v[0]}
        if gen2 or not self.shellys:
            self.shellys = [{"id": d.get("id") or "host:" + h, "host": h,
                             "name": d.get("name"),
                             "model": d.get("app") or d.get("model") or "?",
                             "gen": d.get("gen")}
                            for h, (d, _) in sorted(gen2.items())]
            self.generation += 1
        with ThreadPoolExecutor(max_workers=16) as pool:
            counts = dict(zip(gen2, pool.map(self._bthome_devices, gen2)))

        print("BLE-Observer:")
        seen, ignored = set(), len(found) - len(gen2)
        for host, (data, sources) in sorted(gen2.items()):
            count = counts.get(host)
            dev_id = data.get("id") or "host:" + host
            if count is None:                  # Abfrage fehlgeschlagen
                print("  {:<16} {} – Komponenten nicht abfragbar".format(
                    host, data.get("name") or dev_id))
                continue
            if count == 0:
                ignored += 1
                if dev_id in self.entries:     # hat kein BTHome mehr
                    print("  {} hat keine BTHome-Geräte mehr – entfernt"
                          .format(self.entries.pop(dev_id).get("name")))
                continue
            seen.add(dev_id)
            self._store(dev_id, host, data, count, sources)
        if ignored:
            print("  {} weitere Shellys ohne BTHome ignoriert".format(
                ignored))
        if full and age and self.networks:
            self._age(seen)
        self._rebuild()
        self._save_cache()
        if not self.gateways:
            print("  keine BLE-Observer gefunden")
        return self.gateways

    def _store(self, dev_id, host, data, count, sources):
        for key in [k for k, e in self.entries.items()
                    if e["host"] == host and k != dev_id]:
            del self.entries[key]                  # alter Eintrag dieser IP
        old = self.entries.get(dev_id, {})
        name = data.get("name") or data.get("id") or host
        if old.get("host") and old["host"] != host:
            print("  {} hat neue IP: {} -> {}".format(name, old["host"], host))
        model = data.get("app") or data.get("model") or "?"
        self.entries[dev_id] = {"host": host, "name": name, "model": model,
                                "misses": 0}
        print("  {:<16} {:<18} {:<14} {} BTHome-Gerät{}   [{}]".format(
            host, name, "{} Gen{}".format(model, data.get("gen")), count,
            "" if count == 1 else "e", ", ".join(sorted(sources))))

    def _age(self, seen):
        for key in list(self.entries):
            if key in seen:
                continue
            entry = self.entries[key]
            entry["misses"] = entry.get("misses", 0) + 1
            if entry["misses"] >= self.max_misses:
                print("  {} ({}) {}x nicht gefunden – entfernt".format(
                    entry.get("name"), entry["host"], entry["misses"]))
                del self.entries[key]
            else:
                print("  {} ({}) nicht erreichbar ({}/{})".format(
                    entry.get("name"), entry["host"], entry["misses"],
                    self.max_misses))

    def fetch(self):
        """[(observer, BTHome-Komponenten oder None)] – parallel."""
        gateways = list(self.gateways.values())
        results = {}

        def fetch(gw):
            try:
                results[gw.host] = gw.components()
            except (requests.RequestException, ValueError, KeyError) as e:
                print(e)
                results[gw.host] = None

        threads = [threading.Thread(target=fetch, args=(gw,), daemon=True)
                   for gw in gateways]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return [(gw, results.get(gw.host)) for gw in gateways]


class SensorInventory:
    """Liste der abfragbaren BTHome-Sensoren aller BLE-Observer.

    Liest nur, schaltet nichts. Der Ort kommt aus dem Namen des
    BTHome-Geräts ("BLE Garage" -> "garage"), die Messgröße aus dem
    Sensornamen bzw. der obj_id (SensorCatalog).

    Ergebnis: {ort: {befehlswort: (observer, sensor_id, messgröße,
                                   messgröße_aus_obj_id)}}
    """

    def __init__(self, observers, catalog, prefix="BLE"):
        self.observers, self.catalog = observers, catalog
        self.verbose = True
        self.prefix = prefix.lower()

    def _location(self, device_name):
        if not device_name:
            return None
        return SpokenText.strip_prefixes(
            SpokenText.normalize(device_name), [self.prefix]) or None

    @staticmethod
    def _unique(measures, measure):
        return SpokenText.unique(measure, measures)

    @property
    def network(self):            # für DeviceRefresher
        return self.observers

    def discover(self, verbose=True):
        """Gibt (locations, Liste der erreichten Observer) zurück."""
        return self.parse(self.observers.fetch(), verbose)

    def parse(self, results, verbose=True):
        """Sensoren aus den Komponenten aller Observer (siehe fetch())."""
        self.verbose = verbose
        locations, reachable = {}, set()
        for gw, comps in results:
            if comps is None:
                continue
            reachable.add(gw.host)
            devices = {c["config"]["addr"].lower(): c["config"].get("name")
                       for c in comps
                       if c.get("key", "").startswith("bthomedevice:")}
            for c in comps:
                if not c.get("key", "").startswith("bthomesensor:"):
                    continue
                self._add(locations, gw, c["config"], devices)
        return locations, reachable

    def _log(self, text):
        if self.verbose:
            print(text)

    def _add(self, locations, gw, cfg, devices):
        dev_name = devices.get(cfg.get("addr", "").lower())
        info = "bthomesensor:{} obj_id={} ({})".format(
            cfg["id"], cfg.get("obj_id"), dev_name or "ohne Gerätename")
        location = self._location(dev_name)
        measure = self.catalog.measure(cfg.get("name"), cfg.get("obj_id"))
        if not location or not measure:
            self._log("  übersprungen: {} – {}".format(
                info, "kein Ort" if not location else "unbekannte obj_id"))
            return
        measures = locations.setdefault(location, {})
        word = self._unique(measures, measure)
        if word is None:
            self._log("  übersprungen: {} – zu viele Duplikate".format(info))
            return
        measures[word] = (gw, cfg["id"], measure,
                          self.catalog.fallback(cfg.get("obj_id")))
        self._log("  {:<12} {:<22} <- {}".format(location, word, info))


class SensorAnnouncer:
    """Sagt einen Sensorwert samt Ort und Einheit per Sprachausgabe an."""

    GROUP = "sensor"

    # Vorberechnete Messwerte je Einheit (sonst -30..110)
    RANGES = {"Grad Celsius": range(-30, 51), "Prozent": range(0, 101),
              "Hektopascal": range(950, 1061)}
    DEFAULT_RANGE = range(-30, 111)

    def __init__(self, locations, catalog, speech, max_age=1800, parts=True,
                 number_pause=True):
        self.locations, self.catalog = locations, catalog
        self.number_pause = number_pause
        self.speech, self.max_age = speech, max_age
        self.parts = parts and hasattr(speech, "say_parts")
        self.spoken = {}   # (ort, messgröße) -> (ort, wort, einheiten-key)
        self.skipped = set()
        self.no_unit = set()

    def _read(self, gw, sensor_id, notice_after=2.0):
        """Liest den Wert; dauert es länger, kommt die Warte-Ansage."""
        result = {}

        def worker():
            try:
                result["value"] = gw.read(sensor_id)
            except Exception as e:
                result["error"] = e

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(notice_after)
        if t.is_alive():
            self.speech.say_wait()
            t.join()
        if "error" in result:
            raise result["error"]
        return result["value"]

    @staticmethod
    def _format(value):
        return SpokenText.number(value)

    def announce(self, location, measure):
        location_key, measure_key = location, measure
        gw, sensor_id = self.locations[location][measure][:2]
        location, measure, _ = self.spoken.get(
            (location, measure), (location, measure, None))
        try:
            value, age = self._read(gw, sensor_id)
        except (requests.RequestException, KeyError, ValueError) as e:
            print("  {}".format(e))
            self.speech.say("Gateway {} antwortet nicht".format(location))
            return
        if value is None:
            self.speech.say("{}: {} hat noch keinen Wert"
                            .format(location.capitalize(), measure))
            return
        parts = [self._prefix(location, measure),
                 self.value_text(value, self._unit(location_key, measure_key))]
        if self.parts:
            self.speech.say_parts(parts)
        else:
            self.speech.say(" ".join(p for p in parts if p))
        if age is not None and age > self.max_age:
            parts = ["Achtung, der Wert ist älter als",
                     self.value_text(age // 60, "Minute")]
            if self.parts:
                self.speech.say_parts(parts)
            else:
                self.speech.say(" ".join(parts))

    def value_text(self, value, unit):
        """Zahl + Einheit als ein langsam gesprochener Baustein:
        "3, Grad Celsius" (Komma = kurze Pause nach der Zahl)."""
        number, unit = SpokenText.quantity(value, unit)
        if not unit:
            return Paced(number)
        sep = ", " if self.number_pause and abs(
            SpokenText.rounded(value)) != 1 else " "
        return Paced("{}{}{}".format(number, sep, unit))

    @staticmethod
    def _prefix(location, measure):
        return "{}: {}".format(location.capitalize(), measure.capitalize())

    def list_text(self):
        """Gesprochene Sensorliste, nach Ort gruppiert."""
        by_loc = {}
        for loc, meas, _ in self.spoken.values():
            by_loc.setdefault(loc, []).append(meas)
        if not by_loc:
            return "Keine Sensoren gefunden"
        return ". ".join("{}: {}".format(loc.capitalize(), ", ".join(
            sorted(m))) for loc, m in sorted(by_loc.items())) + "."

    def announce_list(self):
        """Sprachbefehl "sensoren listen": Konsole ausführlich, Ansage kurz."""
        print("Sensoren:")
        for (loc, meas), (sloc, smeas, _) in sorted(self.spoken.items()):
            gw, sid = self.locations[loc][meas][:2]
            print("  {:<28} <- bthomesensor:{} auf {} ({})".format(
                "{} {}".format(sloc, smeas), sid, gw.name, gw.host))
        self.speech.say(self.list_text())

    def preload_texts(self):
        """Feste Bausteine: Anfänge aller Sensoren + alle Einheiten."""
        texts = [self._prefix(l, m) for l, m, _ in self.spoken.values()]
        texts += ["Achtung, der Wert ist älter als", self.list_text()]
        return texts

    def preload_numbers(self):
        """Messwerte + Einheit für die Einheiten der vorhandenen Sensoren
        (Bereich je Einheit, siehe RANGES), dazu Altersangaben."""
        units = set()
        for loc, measures in self.locations.items():
            for meas in measures:
                try:
                    units.add(self._unit(loc, meas))
                except (KeyError, IndexError):
                    pass
        texts = []
        for unit in sorted(u for u in units if u):
            for n in self.RANGES.get(unit, self.DEFAULT_RANGE):
                texts.append(self.value_text(n, unit))
        texts += [self.value_text(n, "Minute") for n in range(30, 121)]
        return texts

    def _unit(self, location, measure):
        """Einheit: obj_id-Messgröße > Name im Shelly > gesprochenes Wort."""
        entry = self.locations[location][measure]
        fallback = entry[3] if len(entry) > 3 else None
        spoken = self.spoken.get((location, measure), (None, None, None))
        return self.catalog.unit(fallback, entry[2], spoken[1], measure)

    def update(self, locations):
        self.locations = locations
        self.spoken = {}

    def signature(self):
        """Vergleichbarer Stand: {(ort, messgröße): (host, id, basis)}."""
        return {(l, m): (e[0].host, e[1], e[2])
                for l, ms in self.locations.items()
                for m, e in ms.items()}

    def spoken_name(self, location, measure):
        loc, meas, _ = self.spoken.get((location, measure),
                                       (location, measure, None))
        return "{} {}".format(loc, meas)

    def _word(self, dispatcher, measure, entry, used, loc):
        """Sprechbares Wort + Einheiten-Key; Rückfall auf obj_id-Messgröße."""
        base, fallback = entry[2], entry[3] if len(entry) > 3 else None
        verbose, dispatcher.verbose = dispatcher.verbose, False
        meas = dispatcher.adapt(measure)
        dispatcher.verbose = verbose
        if meas is not None:
            return meas, base
        if fallback and fallback != base:
            for word in [fallback] + ["{} {}".format(fallback, n)
                                      for n in SpokenText.NUMBERS]:
                cand = dispatcher.adapt(word)
                if cand and "{} {}".format(cand, loc) not in used:
                    print("  {} -> {} (aus obj_id)".format(measure, cand))
                    return cand, fallback
        return None, base

    def register(self, dispatcher):
        dispatcher.clear(self.GROUP)
        skipped, used = set(), set()
        for location, measures in self.locations.items():
            loc = dispatcher.adapt(location)
            for measure, entry in measures.items():
                meas, unit_key = (None, None) if loc is None else \
                    self._word(dispatcher, measure, entry, used, loc)
                if loc is None or meas is None:
                    skipped.add((location, measure))
                    continue
                phrase = dispatcher.register(
                    "{} {}".format(loc, meas),
                    lambda l=location, m=measure: self.announce(l, m),
                    listed=False, group=self.GROUP)
                if phrase:
                    used.add("{} {}".format(meas, loc))
                    self.spoken[(location, measure)] = (loc, meas, unit_key)
                    if not self._unit(location, measure) and \
                            (location, measure) not in self.no_unit:
                        self.no_unit.add((location, measure))
                        print('  keine Einheit für "{}" (obj_id-Messgröße: {})'
                              .format(measure, entry[3] if len(entry) > 3
                                      else "?"))
        for location, measure in sorted(skipped - self.skipped):
            print('  Sensor "{} {}" nicht sprechbar – im Shelly umbenennen'
                  .format(measure, location))
        self.skipped = skipped

    def help_text(self):
        if not self.spoken:
            return ""
        measures = sorted({m for _, m, _ in self.spoken.values()})
        locations = sorted({l for l, _, _ in self.spoken.values()})
        return ("Sensoren: erst den Ort, dann den Messwert. Orte: {}. "
                "Messwerte: {}".format(" oder ".join(locations),
                                       ", ".join(measures)))


class CommandDispatcher:
    """Ordnet erkannte Phrasen (nach dem Wake-Word) Aktionen zu."""

    def __init__(self, wake_word="computer", vocabulary=None):
        self.vocabulary = vocabulary
        self.actions = {}
        self.listed = []
        self.groups = {}
        self.keys = {}          # sortierte Wörter -> Phrase (None = mehrdeutig)
        self.priority = []      # Vorrang-Befehle (z. B. "stopp")
        self.group_info = {}    # Gruppe -> Musterzeile für die Konsole
        self.ambiguous = []     # Kandidaten der letzten mehrdeutigen Suche
        self.free = {}          # Auslösewort -> handler(argument) -> bool
        self.verbose = True
        self.wake_word = self.adapt(wake_word) or wake_word

    def adapt(self, phrase):
        """Phrase in Modell-Schreibweise, None wenn nicht erkennbar."""
        if not self.vocabulary:
            return phrase
        adapted, bad = self.vocabulary.adapt(phrase)
        if adapted is None and self.verbose:
            print('  Befehl "{}" übersprungen: Wort "{}" unbekannt'
                  .format(phrase, bad))
        elif adapted != phrase and self.verbose:
            print("  {} -> {}".format(phrase, adapted))
        return adapted

    def register(self, phrase, func, listed=True, group=None,
                 priority=False):
        """Registriert die Phrase; gibt die genutzte Schreibweise zurück.

        priority=True: Vorrang-Befehl – greift, sobald seine Wörter irgendwo
        im Satz stehen (siehe find_priority).
        """
        phrase = self.adapt(phrase)
        if phrase is None:
            return None
        if priority and phrase not in self.priority:
            self.priority.append(phrase)
        self.actions[phrase] = func
        self._add_key(phrase)
        if group:
            self.groups.setdefault(group, set()).add(phrase)
        if listed and phrase not in self.listed:
            self.listed.append(phrase)
        return phrase

    @staticmethod
    def _key(phrase):
        return " ".join(sorted(phrase.split()))

    def _add_key(self, phrase, warn=True):
        key = self._key(phrase)
        other = self.keys.get(key, phrase)
        if key in self.keys and other != phrase:
            if warn and self.verbose and other is not None:
                print('  Warnung: "{}" und "{}" haben dieselben Wörter, '
                      "nur exakte Reihenfolge gilt".format(other, phrase))
            self.keys[key] = None
        else:
            self.keys[key] = phrase

    def clear(self, group):
        """Entfernt alle Befehle einer Gruppe (z. B. Sensoren)."""
        for phrase in self.groups.pop(group, set()):
            self.actions.pop(phrase, None)
            if phrase in self.listed:
                self.listed.remove(phrase)
        self.keys = {}
        for phrase in self.actions:
            self._add_key(phrase, warn=False)

    def commands(self, all_=False):
        return list(self.actions) if all_ else list(self.listed)

    decoys = ()
    extra = ()

    def add_grammar(self, phrases):
        """Zusätzliche Phrasen nur für die Erkennung (z. B. Antworten auf
        Rückfragen wie "ja einschalten"); lösen allein nichts aus."""
        verbose, self.verbose = self.verbose, False
        known = [p for p in (self.adapt(x) for x in phrases) if p]
        self.verbose = verbose
        self.extra = tuple(dict.fromkeys(list(self.extra) + known))
        return known

    def set_decoys(self, words):
        """Ausweichwörter, die ähnlich wie das Wake-Word klingen: Vosk kann
        Laute darauf abbilden statt auf das Wake-Word. Lösen nichts aus."""
        known = []
        verbose, self.verbose = self.verbose, False
        for w in words:
            adapted = self.adapt(w)
            if adapted and adapted != self.wake_word and \
                    adapted not in self.actions:
                known.append(adapted)
        self.verbose = verbose
        self.decoys = tuple(known)
        return self.decoys

    def phrases(self):
        """Grammatik: Wake-Word, Befehle allein und am Stück gesprochen,
        dazu die Auslösewörter der Frei-Befehle und Ausweichwörter."""
        free = [w for w in self.free if w not in self.actions]
        return ([self.wake_word] + list(self.decoys) + list(self.extra)
                + list(self.actions) + free
                + ["{} {}".format(self.wake_word, p)
                   for p in list(self.actions) + free])

    def match(self, command, tolerant=False):
        """Registrierte Phrase zum Text (Reihenfolge egal) oder None.

        tolerant=True: zusätzlich bis zu MAX_EXTRA überzählige Wörter am
        Anfang/Ende ignorieren – nur wenn genau ein Befehl übrig bleibt.
        """
        command = " ".join(command.split())
        self.ambiguous = []
        if command in self.actions:
            return command
        phrase = self.keys.get(self._key(command))
        if phrase or not tolerant:
            return phrase
        return self._tolerant(command)

    @staticmethod
    def distinguish(phrases):
        """Unterscheidende Wörter je Kandidat: {"garage": "sensor garage
        temperatur", "aussen": "sensor aussen temperatur"}."""
        common = set.intersection(*(set(p.split()) for p in phrases))
        labels = {}
        for p in phrases:
            label = " ".join(w for w in p.split() if w not in common)
            labels[label or p] = p
        return labels

    free_first = frozenset()

    def register_free(self, trigger, handler, example=None, first=False):
        """Frei-Befehl: "<beliebige wörter> <trigger>", z. B. "ente
        abspielen". Der handler bekommt die Wörter vor dem Auslösewort
        (frei nacherkannt) und gibt True zurück, wenn er etwas tun konnte.
        first=True: Auslösewort am Satzanfang ("was ist ..."); dann wird
        immer frei nacherkannt und der handler bekommt die Wörter danach.
        """
        word = self.adapt(trigger)
        if not word:
            return None
        self.free[word] = handler
        if first:
            self.free_first = self.free_first | {word}
        if example:
            self.describe_group("frei " + word, example)
        return word

    def free_trigger(self, text):
        """Auslösewort eines Frei-Befehls im Text oder None."""
        return next((w for w in text.split() if w in self.free), None)

    def register_list(self, name, func, listed=True):
        """Einheitliches Muster für Listen: "<name> listen", dazu versteckt
        "liste <name>" (für Vosk ein anderes Wort als "listen")."""
        verbose, self.verbose = self.verbose, False
        self.register("liste {}".format(name), func, listed=False)
        self.verbose = verbose
        return self.register("{} listen".format(name), func, listed=listed)

    def describe_group(self, group, pattern):
        """Musterzeile für "befehle listen", z. B. "wetter <ort> [morgen]"."""
        self.group_info[group] = pattern

    def group_of(self, phrase):
        for group, phrases in self.groups.items():
            if phrase in phrases:
                return group
        return None

    def set_priority(self, phrases):
        """Vorrang für bereits registrierte Befehle (z. B. aus config.json)."""
        for phrase in phrases:
            adapted = self.adapt(phrase)
            if adapted in self.actions and adapted not in self.priority:
                self.priority.append(adapted)
            elif adapted not in self.actions:
                print('  Vorrang-Befehl "{}" ist nicht registriert'.format(
                    phrase))

    def find_priority(self, text):
        """Vorrang-Befehl, dessen Wörter zusammenhängend im Text stehen."""
        words = text.split()
        for phrase in sorted(self.priority, key=lambda p: -len(p.split())):
            pw = phrase.split()
            if phrase in self.actions and any(
                    words[i:i + len(pw)] == pw
                    for i in range(len(words) - len(pw) + 1)):
                return phrase
        return None

    MAX_EXTRA = 2

    def _tolerant(self, command):
        """Bis zu MAX_EXTRA Wörter am Rand weglassen und/oder fehlende
        Wörter ergänzen ("wetter temperatur garage" -> "sensor garage
        temperatur"). Es gewinnt die Deutung, die die meisten gesprochenen
        Wörter nutzt, dann die mit den wenigsten ergänzten Wörtern.
        Ergänzt wird nur ab zwei gesprochenen Wörtern.
        Mehrdeutig -> self.ambiguous."""
        self.ambiguous = []
        words = command.split()
        found = {}                   # phrase -> (genutzt, ergänzt)
        for front in range(self.MAX_EXTRA + 1):
            for back in range(self.MAX_EXTRA + 1):
                part = words[front:len(words) - back]
                if not part:
                    continue
                for phrase, added in self._readings(part):
                    score = (len(part), -added)
                    if score > found.get(phrase, (0, -99)):
                        found[phrase] = score
        if not found:
            return None
        top = max(found.values())
        best = sorted(p for p, sc in found.items() if sc == top)
        if len(best) == 1:
            used, added = top[0], -top[1]
            notes = []
            if used < len(words):
                n = len(words) - used
                notes.append("ein Wort ignoriert" if n == 1 else
                             "{} Wörter ignoriert".format(n))
            if added:
                notes.append("ergänzt")
            print("  {} -> {} ({})".format(command, best[0],
                                           ", ".join(notes)))
            return best[0]
        print("  {} mehrdeutig: {}".format(command, ", ".join(best[:5])
                                           + (" …" if len(best) > 5 else "")))
        self.ambiguous = best
        return None

    def _readings(self, part):
        """[(phrase, ergänzte wörter)] für eine Wortfolge: exakt, sonst die
        Befehle mit den wenigsten Zusatzwörtern, die alle Wörter enthalten."""
        phrase = self.keys.get(self._key(" ".join(part)))
        if phrase:
            return [(phrase, 0)]
        words = set(part)
        if len(words) < 2:
            return []
        cands = [(p, len(set(p.split())) - len(words))
                 for p in self.actions if words <= set(p.split())]
        if not cands:
            return []
        least = min(added for _, added in cands)
        return [(p, added) for p, added in cands if added == least]

    def unambiguous(self, command):
        """Passt der Text auf einen Befehl, der nicht Teil eines längeren
        Befehls ist? ("stopp" ja, "radio" nein wegen "radio mdr jump")."""
        phrase = self.match(command)
        if not phrase:
            return None
        words = set(phrase.split())
        for other in self.actions:
            if other != phrase and words < set(other.split()):
                return None
        return phrase

    def execute(self, command, tolerant=False):
        """Führt einen Befehl (ohne Wake-Word) aus; False wenn unbekannt."""
        phrase = self.match(command, tolerant)
        func = self.actions.get(phrase) if phrase else None
        if func:
            func()
            return True
        return False


class DeviceRefresher:
    """Aktualisiert Sensoren und Schalter: per Sprachbefehl sofort, im
    Hintergrund zyklisch (interval). Im Fehlerzustand wird alle
    status.retry_interval Sekunden das ganze Netz neu durchsucht.

    Der Hintergrund-Thread macht nur die Netzwerkabfrage; übernommen wird
    das Ergebnis im Hauptthread über poll(), damit Sprachausgabe und
    Recognizer nie parallel angefasst werden.
    """

    def __init__(self, discovery, announcer, dispatcher, speech,
                 interval=600, status=None):
        self.discovery, self.announcer = discovery, announcer
        self.network, self.status = discovery.network, status
        self.dispatcher, self.speech = dispatcher, speech
        self.interval = interval
        self.results = queue.Queue()
        self.stop_event = threading.Event()
        self.dirty = False
        self.thread = None

    def start(self):
        if self.interval or self.status:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _wait(self):
        if self.status and self.status.degraded:
            return self.status.retry_interval
        return self.interval or 3600

    def _run(self):
        while not self.stop_event.wait(self._wait()):
            if self.status and self.status.degraded:
                self.network.discover(full=True, age=False)
            elif not self.interval:
                continue
            self.results.put(self.network.fetch())

    def refresh_now(self):
        """Sprachbefehl: bekannte Observer neu abfragen, Ergebnis ansagen."""
        print("Frage BLE-Observer ab ...")
        self._apply(self.network.fetch(), manual=True)

    def search_now(self):
        """Sprachbefehl: ganzes Netz nach BLE-Observern durchsuchen."""
        print("Suche BLE-Observer im Netz ...")
        self.network.discover(full=True)
        self._apply(self.network.fetch(), manual=True)

    def poll(self):
        """Im Hauptthread aufrufen: übernimmt Hintergrund-Ergebnisse."""
        while not self.results.empty():
            self._apply(self.results.get(), manual=False)

    def take_dirty(self):
        """True, wenn sich die Befehle geändert haben (einmalig)."""
        dirty, self.dirty = self.dirty, False
        return dirty

    def check(self, results):
        """Systemzustand aus einem Abfrageergebnis bestimmen (Start)."""
        reachable = [gw for gw, comps in results if comps is not None]
        if self.status:
            self.status.evaluate(self.network.networks, reachable)

    def _apply(self, results, manual):
        locations, reachable = self.discovery.parse(results, verbose=manual)
        if self.status:
            previous = self.status.evaluate(self.network.networks, reachable)
            if previous not in (None, SystemStatus.OK) and \
                    not self.status.degraded:
                n = len(reachable)
                self.speech.say("Netzwerk erkannt, {} gefunden".format(
                    "ein BLE-Observer" if n == 1 else
                    "{} BLE-Observer".format(n)))
        if not reachable:
            if manual:
                self.speech.say("Kein BLE-Observer erreichbar")
            return
        old_sig = self.announcer.signature()
        old_names = {k: self.announcer.spoken_name(*k) for k in old_sig}
        # Sensoren nicht erreichter Gateways behalten statt "entfernt"
        for loc, measures in self.announcer.locations.items():
            for meas, entry in measures.items():
                if entry[0].host not in reachable:
                    locations.setdefault(loc, {}).setdefault(meas, entry)
        self.announcer.update(locations)
        new_sig = self.announcer.signature()
        if new_sig == old_sig:
            # spoken-Zuordnung wiederherstellen
            self.dispatcher.verbose = False
            self.announcer.register(self.dispatcher)
            self.dispatcher.verbose = True
            if manual:
                self.speech.say("Keine Änderungen bei den Sensoren")
            return
        self.dispatcher.verbose = manual
        self.announcer.register(self.dispatcher)
        self.dispatcher.verbose = True
        self.dirty = True
        added = [self.announcer.spoken_name(*k)
                 for k in new_sig if k not in old_sig]
        removed = [old_names[k] for k in old_sig if k not in new_sig]
        for name in added:
            print("  neu: {}".format(name))
        for name in removed:
            print("  entfernt: {}".format(name))
        self.speech.say(self._message(added, removed))

    @staticmethod
    def _describe(names, one, many):
        if len(names) <= 3:
            label = one if len(names) == 1 else many
            return "{}: {}".format(label[0].upper() + label[1:],
                                   ", ".join(names))
        return "{} {}".format(len(names), many)

    def _message(self, added, removed):
        parts = []
        for names, one, many in ((added, "Neuer Sensor", "neue Sensoren"),
                                 (removed, "Sensor entfernt",
                                  "Sensoren entfernt")):
            if names:
                parts.append(self._describe(names, one, many))
        return ". ".join(parts) or "Sensorzuordnung aktualisiert"


SensorRefresher = DeviceRefresher      # alter Name


class PendingConfirm:
    """Eine offene Sicherheitsrückfrage: nur `accept` (exakt, sicher
    erkannt) führt on_yes aus; alles andere, "nein"/"abbrechen" oder
    Zeitablauf führt on_no aus."""

    def __init__(self, accept, on_yes, on_no=None, timeout=8.0):
        self.accept = " ".join(accept.split())
        self.on_yes, self.on_no, self.timeout = on_yes, on_no, timeout

    def yes(self):
        return self.on_yes() is not False

    def no(self):
        if self.on_no:
            self.on_no()
        return True


class WakeSession:
    """Zweistufige Erkennung: erst Wake-Word, dann Befehl im Zeitfenster.

    window: Sekunden, die nach dem Wake-Word auf den Befehl gewartet wird.
            Solange gesprochen wird, läuft das Fenster nicht ab.
    """

    def __init__(self, dispatcher, feedback, window=6.0, player=None,
                 done_tone=True, transcriber=None, gate=None):
        self.dispatcher, self.feedback = dispatcher, feedback
        self.gate = gate or WakeGate(dispatcher.wake_word, 0.0, -90.0, 0.0)
        self.window, self.player = window, player
        self.done_tone = done_tone
        self.choices = {}             # Antwortwörter -> Befehl (Rückfrage)
        self.pending = None           # offene Sicherheitsrückfrage
        self.confirm_conf = 0.85
        self.background = False       # stilles Fenster, Wiedergabe läuft
        self.playback_window = 5.0
        self.playback_conf = 0.9      # je Wort, Befehl während Wiedergabe
        self.transcriber = transcriber
        self.deadline = None
        self.unknown_said = False

    @property
    def listening(self):
        return self.deadline is not None

    def _open(self):
        if self.player:
            self.player.suspend()
        self.unknown_said = False
        self.choices = {}
        self.feedback.listening()
        self.feedback.warn()          # nur bei Fehlerzustand
        self.deadline = time.time() + self.window

    def _playing(self):
        return self.player is not None and self.player.playing()

    def _open_background(self):
        """Wake-Word während einer Wiedergabe: stilles Fenster – LED blau,
        kein Ton, die Wiedergabe läuft weiter. Erst ein gültiger Befehl
        hält sie an (kein Kreislauf durch "computer" aus dem Lautsprecher)."""
        self.background = True
        self.unknown_said = True      # kein "Befehl unbekannt"
        self.choices = {}
        self.feedback.leds.show("listen")
        self.deadline = time.time() + self.playback_window
        print("  stilles Fenster ({:.0f} s), Wiedergabe läuft weiter".format(
            self.playback_window))

    def _strict_command(self, words, utterance):
        """Befehl während der Wiedergabe: exakt (ohne Ergänzung), jedes
        Wort mindestens playback_conf sicher, keine Frei-Befehle."""
        wake = self.dispatcher.wake_word
        words = [w for w in words if w != wake]
        if not words:
            return None
        text = " ".join(words)
        phrase = self._priority(" ".join([wake] + words)) or \
            self.dispatcher.match(text)
        if not phrase:
            print("  während Wiedergabe verworfen: {} (kein exakter Befehl)"
                  .format(text))
            return None
        if utterance is not None and utterance.words:
            low = [(w, c) for w, c in utterance.words
                   if w not in ("[unk]", wake) and c < self.playback_conf]
            if low:
                print("  während Wiedergabe verworfen: {} ({})".format(
                    text, ", ".join("{}={:.2f}".format(w, c)
                                    for w, c in low)))
                return None
        return phrase

    def _run_over_playback(self, phrase):
        """Gültiger Befehl während der Wiedergabe: erst jetzt anhalten,
        ausführen, danach (über _close) fortsetzen."""
        print("  Befehl während Wiedergabe: {} -> Wiedergabe angehalten"
              .format(phrase))
        self.background = False
        if self.player:
            self.player.suspend()
        self._run(phrase, False)
        return True

    def end(self):
        """Zuhörfenster von außen schließen (z. B. vor dem Schlaf)."""
        self._close()
        self.feedback.idle()

    CANCEL_WORDS = ("nein", "abbrechen")

    def confirm(self, question, accept, on_yes, on_no=None, timeout=8.0):
        """Sicherheitsrückfrage stellen (aus einem Befehl heraus). Das
        Fenster bleibt danach offen, bis "accept", etwas anderes oder der
        Zeitablauf kommt."""
        self.pending = PendingConfirm(accept, on_yes, on_no, timeout)
        print("  Rückfrage: {} (erwartet: {})".format(question, accept))
        if self.feedback.speech:
            self.feedback.speech.say(question)

    def _await_confirm(self):
        self.feedback.leds.show("listen")
        self.feedback.tones.play("start")
        self.deadline = time.time() + self.pending.timeout

    def _resolve_confirm(self, words, utterance):
        """Antwort auf die Sicherheitsrückfrage; True = erledigt."""
        pending, self.pending = self.pending, None
        said = " ".join(words)
        if said == pending.accept and \
                self.gate.confirm_ok(utterance, self.confirm_conf):
            print("  bestätigt:", said)
            self._run(None, action=pending.yes)
            return True
        print("  nicht bestätigt ({}) -> abgebrochen".format(said or "-"))
        self._run(None, action=pending.no)
        return True

    def _close(self):
        self.deadline = None
        self.choices = {}
        self.background = False
        if self.player:
            self.player.resume()

    def _run(self, command, tolerant=True, action=None):
        """Befehl ausführen (oder action(), z. B. für Frei-Befehle)."""
        self.feedback.busy()
        if self.player:
            self.player.suspend()      # auch bei "am Stück" gesprochen
        before = self.feedback.spoken_count()
        ok = action() if action else self.dispatcher.execute(command,
                                                             tolerant)
        if ok and self.pending:            # Befehl hat nachgefragt
            self._await_confirm()
            return ok
        if ok:
            spoke = self.feedback.spoken_count() != before
            started = self.player is not None and self.player.playing()
            self.feedback.idle()
            if self.done_tone and spoke and not started:
                self.feedback.done()
            self._close()
        return ok

    MAX_CHOICES = 3

    def _ask(self):
        """Bei 2-3 passenden Befehlen nachfragen; True = gefragt."""
        cands = self.dispatcher.ambiguous
        if not (2 <= len(cands) <= self.MAX_CHOICES):
            return False
        self.choices = self.dispatcher.distinguish(cands)
        labels = list(self.choices)
        question = "Meinst du {} oder {}?".format(", ".join(labels[:-1]),
                                                  labels[-1])
        print("  Rückfrage:", question)
        if self.feedback.speech:
            self.feedback.speech.say(question)
        self.feedback.leds.show("listen")
        self.feedback.tones.play("start")
        self.deadline = time.time() + self.window
        return True

    def _answer(self, words):
        """Antwort auf eine Rückfrage auswerten."""
        for label, phrase in self.choices.items():
            if set(label.split()) <= set(words):
                print("  Antwort -> {}".format(phrase))
                self.choices = {}
                self._run(phrase, False)
                return True
        return False

    def _free(self, words, utterance, force=False):
        """Frei-Befehl ("ente abspielen"): Satz frei nacherkennen und das
        Argument an den Handler geben. force=False: nur bei [unk]."""
        trigger = self.dispatcher.free_trigger(" ".join(words))
        if not (trigger and utterance and self.transcriber):
            return False
        wake = self.dispatcher.wake_word
        if trigger in self.dispatcher.free_first:       # "was ist ..."
            spoken = [w for w in words if w != wake]
            if not spoken or spoken[0] != trigger:
                return False
            if self.dispatcher.match(" ".join(spoken)):
                return False          # fester Befehl ("was bist du") geht vor
            force = True
        if not (force or utterance.has_unknown):
            return False
        self.feedback.busy()
        heard = self.transcriber.transcribe(utterance.audio)
        print('  frei erkannt: "{}"'.format(heard))
        free_words = [w for w in heard.split() if w != wake]
        if trigger in free_words:
            i = free_words.index(trigger)
            arg = " ".join(free_words[:i]) or " ".join(free_words[i + 1:])
        else:                     # Auslösewort frei leicht anders verstanden
            arg = " ".join(w for w in free_words
                           if not w.startswith(trigger[:5]))
        arg = arg.strip()
        if not arg:
            return False
        handler = self.dispatcher.free[trigger]
        print("  Frei-Befehl: {} -> '{}'".format(trigger, arg))
        self._run(None, action=lambda: handler(arg) is not False)
        return True

    def _priority(self, text):
        """Vorrang-Befehl im Fenster oder zusammen mit dem Wake-Word."""
        if not (self.listening or self.dispatcher.wake_word in text.split()):
            return None
        return self.dispatcher.find_priority(text)

    def handle(self, text, utterance=None):
        """Verarbeitet erkannten Text; True = Mikro leeren und Reset.
        utterance (Text, Rohtext, Audio) wird für Frei-Befehle gebraucht."""
        wake = self.dispatcher.wake_word
        words = text.split()
        if self.background and self.listening:     # stilles Fenster
            phrase = self._strict_command(words, utterance)
            return self._run_over_playback(phrase) if phrase else False
        phrase = self._priority(text)
        if phrase and not self.listening and \
                self.gate.playback_base() is not None and \
                not self.gate.wake_ok(utterance):
            return False              # "computer stopp" aus dem Lautsprecher
        if phrase:
            print("  {} -> {} (Vorrang)".format(text, phrase))
            if self.pending:
                self.pending = None
                print("  Rückfrage abgebrochen")
            self._run(phrase, False)
            return True
        if self.pending and self.listening:
            while words and words[0] == wake:
                words = words[1:]
            if not words:
                self.keep_alive()
                return False
            return self._resolve_confirm(words, utterance)
        if not self.listening:
            if wake not in words:
                if self.dispatcher.match(text):
                    print("  {} (Fenster bereits geschlossen)".format(text))
                return False
            if not self.gate.wake_ok(utterance):
                return False
            if self._playing():                    # Wiedergabe läuft
                rest = words[words.index(wake) + 1:]
                phrase = self._strict_command(rest, utterance) if rest \
                    else None
                if phrase:
                    return self._run_over_playback(phrase)
                self._open_background()
                return True
            rest = " ".join(words[words.index(wake) + 1:])
            ok, tolerant = self.gate.command_check(utterance) if rest \
                else (True, True)
            if rest and not ok:
                self._open()                      # Wake-Word galt, Befehl
                return True                       # nicht -> neu zuhören
            if rest and self._free(rest.split(), utterance):
                return True                       # z. B. "ente abspielen"
            if rest and self._run(rest, tolerant):   # am Stück gesprochen
                return True
            if rest and self._free(rest.split(), utterance, force=True):
                return True
            self._open()
            if rest:
                self._ask()
            return True
        while words and words[0] == wake:         # "computer" wiederholt
            words = words[1:]
        if not words:
            self._open()
            return True
        ok, tolerant = self.gate.command_check(utterance)
        if not ok:
            self.keep_alive()
            return False
        if self.choices and self._answer(words):
            return True
        if self._free(words, utterance):          # unbekanntes Wort dabei
            return True
        if self._run(" ".join(words), tolerant):
            return True
        if self._free(words, utterance, force=True):
            return True
        if self._ask():
            return True
        print("  unbekannter Befehl:", " ".join(words))
        if self.unknown_said:              # pro Fenster nur einmal ansagen
            self.feedback.unknown()
            return False
        self.unknown_said = True
        self.feedback.unknown(announce=True)
        self.deadline = time.time() + self.window   # neu zuhören
        return True                                  # Mikro leeren

    def handle_partial(self, partial):
        if self.background and self.listening:
            return None      # stilles Fenster: nur fertige Sätze zählen
        return self._handle_partial(partial)

    def _handle_partial(self, partial):
        """Zwischenergebnis auswerten, ohne auf die Sprechpause zu warten.

        Rückgabe: "flush" = Befehl ausgeführt oder Wake-Word erkannt
                            (Mikro inkl. Signalton leeren + Reset),
                  None    = nichts zu tun.
        """
        wake = self.dispatcher.wake_word
        words = partial.split()
        if not words:
            return None
        phrase = self._priority(partial)
        if phrase:
            print("erkannt (sofort): {} -> {} (Vorrang)".format(partial,
                                                                phrase))
            if self.pending:
                self.pending = None
                print("  Rückfrage abgebrochen")
            self._run(phrase, False)
            return "flush"
        if not self.listening:
            return None      # Wake-Word erst im fertigen Satz (WakeGate)
        if self.background:
            return None      # während Wiedergabe nur fertige, sichere Sätze
        if self.pending:
            self.keep_alive()
            return None      # Antwort erst im fertigen Satz
        while words and words[0] == wake:
            words = words[1:]
        if words and self.dispatcher.unambiguous(" ".join(words)):
            print("erkannt (sofort):", " ".join(words))
            if self._run(" ".join(words), False):
                return "flush"
        self.keep_alive()
        return None

    def keep_alive(self):
        """Während gesprochen wird, das Fenster offen halten."""
        if self.listening:
            self.deadline = max(self.deadline, time.time() + 1.5)

    def tick(self):
        """True, wenn das Fenster gerade abgelaufen ist."""
        if self.listening and time.time() > self.deadline and self.pending:
            pending, self.pending = self.pending, None
            print("  keine Bestätigung -> abgebrochen")
            self._run(None, action=pending.no)
            return True
        if self.listening and time.time() > self.deadline and \
                self.background:
            print("  kein gültiger Befehl – Wiedergabe läuft weiter")
            self.deadline, self.background = None, False
            self.feedback.idle()
            return True
        if self.listening and time.time() > self.deadline:
            self.deadline = None
            self.feedback.timeout()
            if self.player:
                self.player.resume()
            return True
        return False


class CommandHelp:
    """Gibt die gültigen Befehle auf Konsole und Speaker aus.

    Auf der Konsole werden große Befehlsgruppen (z. B. Wetter mit vielen
    Orten) zu einer Zeile mit Beispiel zusammengefasst.
    """

    GROUP_LIMIT = 30       # ab so vielen Befehlen: zusammenfassen

    def __init__(self, dispatcher, speech, providers=()):
        self.dispatcher, self.speech = dispatcher, speech
        self.providers = providers

    def text(self):
        """Gesprochener Hilfetext (auch zum Vorladen in den Sprach-Cache)."""
        parts = [p.help_text() for p in self.providers if p.help_text()]
        cmds = self.dispatcher.commands()
        if cmds:
            liste = cmds[0] if len(cmds) == 1 else \
                "{} und {}".format(", ".join(cmds[:-1]), cmds[-1])
            parts.append("Weitere Befehle: {}".format(liste))
        if not parts:
            return "Es sind keine Befehle registriert"
        return "Sage {}, warte auf den Ton, dann den Befehl. {}.".format(
            self.dispatcher.wake_word, ". ".join(parts))

    def console_lines(self):
        wake = self.dispatcher.wake_word
        single, groups = [], {}
        for phrase in self.dispatcher.commands(all_=True):
            group = self.dispatcher.group_of(phrase)
            (groups.setdefault(group, []) if group else single).append(phrase)
        lines = ["  {} {}".format(wake, p) for p in single]
        info = self.dispatcher.group_info
        for trigger in sorted(self.dispatcher.free):
            pattern = info.get("frei " + trigger, "<…> " + trigger)
            lines.append("  {} {}   (frei)".format(wake, pattern))
        for group, phrases in sorted(groups.items()):
            if group in info:
                lines.append("  {} {}   ({} Befehle)".format(
                    wake, info[group], len(phrases)))
            elif len(phrases) <= self.GROUP_LIMIT:
                lines += ["  {} {}".format(wake, p) for p in phrases]
            else:
                lines.append("  {} {} …   ({} {}-Befehle)".format(
                    wake, sorted(phrases)[0], len(phrases), group))
        return lines

    def announce(self):
        print("Gültige Befehle:")
        for line in self.console_lines():
            print(line)
        self.speech.say(self.text())


class SelfGuard:
    """Selbstschutz: Ist der freie RAM über `window` Sekunden unter
    `min_mb`, oder fällt Piper in 10 Minuten `max_failures`-mal aus, wird
    ein Neustart des Dienstes angefordert (in einer Ruhephase, per
    Fehlercode – systemd startet neu). Nur als Dienst, sonst nur Log."""

    CHECK = 10.0                     # s zwischen zwei Prüfungen

    def __init__(self, enabled=True, min_mb=30, window=60, max_failures=3,
                 speech=None):
        self.enabled, self.min_mb, self.window = enabled, min_mb, window
        self.max_failures, self.speech = max_failures, speech
        self.low_since, self.next_check, self.warned = None, 0.0, False

    @staticmethod
    def available_mb():
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) / 1024.0
        except (OSError, ValueError, IndexError):
            pass
        return None

    def reason(self):
        """Grund für einen Neustart oder None (höchstens alle CHECK s)."""
        now = time.time()
        if not self.enabled or now < self.next_check:
            return None
        self.next_check = now + self.CHECK
        failures = len(getattr(self.speech, "failures", ()))
        if failures >= self.max_failures:
            return "Piper {}x ausgefallen in 10 Minuten".format(failures)
        mb = self.available_mb()
        if mb is None or mb >= self.min_mb:
            self.low_since = None
            return None
        self.low_since = self.low_since or now
        if now - self.low_since >= self.window:
            return "RAM knapp ({:.0f} MB frei seit {:.0f} s)".format(
                mb, now - self.low_since)
        return None


class QuietHours:
    """Tägliche Ruhezeit (z. B. 00:00-05:00, auch über Mitternacht).

    listen=False: wie der Schlaf-Modus – Mikrofon aus, keine Ansagen;
    listen=True: Befehle gehen, nur Meldungen von selbst entfallen.
    Wecker und Timer klingeln immer."""

    def __init__(self, config):
        config = config or {}
        self.start = self._minutes(config.get("from"))
        self.end = self._minutes(config.get("to"))
        self.listen = bool(config.get("listen", False))
        self.enabled = None not in (self.start, self.end) and \
            self.start != self.end
        if config and not self.enabled:
            print("  quiet_hours ungültig ({}) – keine Ruhezeit".format(
                config))

    @staticmethod
    def _minutes(text):
        try:
            hour, minute = str(text).split(":")
            hour, minute = int(hour), int(minute)
            if 0 <= hour < 24 and 0 <= minute < 60:
                return hour * 60 + minute
        except (ValueError, AttributeError):
            pass
        return None

    def active(self, now=None):
        """True während der Ruhezeit."""
        if not self.enabled:
            return False
        t = time.localtime(now)
        m = t.tm_hour * 60 + t.tm_min
        if self.start < self.end:
            return self.start <= m < self.end
        return m >= self.start or m < self.end     # über Mitternacht

    def silent(self, now=None):
        """True, wenn gerade nicht zugehört wird (listen=False)."""
        return not self.listen and self.active(now)

    def text(self):
        return "{:02d}:{:02d}-{:02d}:{:02d}{}".format(
            self.start // 60, self.start % 60, self.end // 60,
            self.end % 60, "" if not self.listen else " (hört zu)") \
            if self.enabled else "aus"

    def end_text(self):
        return "{:02d}:{:02d}".format(self.end // 60, self.end % 60)


class SleepControl:
    """Schlaf-Modus: für eine Zeit wird physisch nicht zugehört.

    start() merkt nur die Zeit vor; die Hauptschleife hält dann das
    Mikrofon an (step()) und startet es nach Ablauf wieder (wake())."""

    MAX_MINUTES = 60

    def __init__(self):
        self.until = None

    def start(self, minutes):
        minutes = max(1, min(int(minutes), self.MAX_MINUTES))
        self.until = time.time() + minutes * 60
        return minutes

    def active(self):
        return self.until is not None

    def expired(self):
        return self.until is not None and time.time() >= self.until

    def clear(self):
        self.until = None

    def until_text(self):
        return time.strftime("%H:%M", time.localtime(self.until)) \
            if self.until else "-"


class InstanceLock:
    """Verhindert zwei gleichzeitig laufende Instanzen (z. B. Dienst und
    zusätzlich von Hand gestartet) – sonst streiten sie um Mikrofon und
    Lautsprecher."""

    def __init__(self, path):
        self.path, self.file = path, None

    def acquire(self):
        self.file = open(self.path, "a+")
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.seek(0)
            pid = self.file.read().strip() or "?"
            print("!!! audiopi-voice läuft bereits (PID {}) – als Dienst? "
                  "sudo systemctl stop audiopi-voice".format(pid))
            sys.exit(1)
        self.file.seek(0)
        self.file.truncate()
        self.file.write(str(os.getpid()))
        self.file.flush()
        return self

    def release(self):
        if self.file:
            try:
                fcntl.flock(self.file, fcntl.LOCK_UN)
                self.file.close()
            except OSError:
                pass
            self.file = None


class ConfigBackup:
    """Lokale Sicherung der selbst gepflegten Konfigurationsdateien.

    Je Datei bleiben die letzten `keep` unterschiedlichen Fassungen in
    backup/ (name.JJJJ-MM-TT_HHMMSS). Gesichert wird nur, wenn sich der
    Inhalt seit der letzten Sicherung geändert hat (schont die microSD)."""

    def __init__(self, folder, keep=10):
        self.folder, self.keep = folder, keep

    def _versions(self, name):
        """Sicherungen einer Datei, neueste zuerst."""
        try:
            files = os.listdir(self.folder)
        except OSError:
            return []
        prefix = name + "."
        return sorted((os.path.join(self.folder, f) for f in files
                       if f.startswith(prefix)
                       and not f.endswith(".part")), reverse=True)

    @staticmethod
    def _read(path):
        try:
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return None

    def snapshot(self, path):
        """Aktuelle Fassung sichern, falls neu. True = gesichert."""
        data = self._read(path)
        if data is None:
            return False
        name = os.path.basename(path)
        versions = self._versions(name)
        if versions and self._read(versions[0]) == data:
            return False
        try:
            os.makedirs(self.folder, exist_ok=True)
            base = os.path.join(self.folder, "{}.{}".format(
                name, time.strftime("%Y-%m-%d_%H%M%S")))
            target, n = base, 2
            while os.path.exists(target):        # gleiche Sekunde
                target, n = "{}-{}".format(base, n), n + 1
            with open(target + ".part", "wb") as f:
                f.write(data)
            os.replace(target + ".part", target)
        except OSError as e:
            print("  Sicherung von {} fehlgeschlagen: {}".format(name, e))
            return False
        for old in self._versions(name)[self.keep:]:
            try:
                os.remove(old)
            except OSError:
                pass
        return True

    def snapshot_all(self, paths):
        saved = [os.path.basename(p) for p in paths if self.snapshot(p)]
        if saved:
            print("  Sicherung: {}".format(", ".join(saved)))

    def latest_valid(self, name):
        """(pfad, daten) der neuesten Sicherung mit gültigem JSON."""
        for path in self._versions(name):
            try:
                with open(path, encoding="utf-8") as f:
                    return path, json.load(f)
            except (OSError, ValueError):
                continue
        return None, None


class Settings:
    """Alle Einstellungen: Standardwerte, überschreibbar per config.json.

    In config.json stehen nur die Werte, die vom Standard abweichen sollen.
    Fehlt die Datei, wird sie mit allen Standardwerten als Vorlage angelegt.
    Pfade sind relativ zum Programmordner, sofern nicht absolut.
    """

    DEFAULTS = {
        # Sprache
        "wake_word": "computer",
        "vosk_model": "model",
        "piper_binary": "~/piper/piper-run",
        "voice": "voices/de_DE-kerstin-low.onnx",
        "tts_cache": "tts_cache",
        # Bedienung
        "window": 6.0,             # Sekunden Zuhörfenster
        "done_tone": True,         # Ende-Ton nach Ansagen
        # mpv-Lautstärke für Radio/Audio in % (kubisch: 40 = ca. -24 dB)
        "music_volume": 70,
        "volume_step": 10,         # % pro lauter/leiser
        "volume_min": 10,          # % untere Grenze
        "priority_commands": ["stopp", "stop"],   # greifen überall im Satz
        "speech_pause": 0.25,      # s Pause vor einem Messwert
        "number_pause": True,      # kurze Pause nach der Zahl ("3, Grad")
        "number_rate": 1.2,        # Messwerte langsamer (1.0 = normal)
        # Wake-Word strenger prüfen (Werte siehe "Wake-Kandidat" im Log)
        "wake_min_conf": 0.9,      # Mindestsicherheit des Wake-Words
        "wake_min_level": -50,     # dBFS, leiser -> ignoriert
        "command_min_conf": 0.7,   # Mindestsicherheit der Befehlswörter
        "confirm_min_conf": 0.85,  # Sicherheit je Wort bei Bestätigungen
        # während Radio/Audio läuft: Wake-Word strenger (eigener Lautsprecher)
        "playback_wake_conf": 0.95,
        "playback_command_conf": 0.9,  # je Wort für Befehle während Wiedergabe
        "playback_window": 5.0,        # s stilles Fenster während Wiedergabe
        # dB über dem Grundpegel der Wiedergabe; 0 = aus (ist der eigene
        # Lautsprecher am Mikrofon lauter als die Stimme, sperrt sonst alles)
        "playback_wake_margin": 0,
        "wake_decoys": ["komm", "kommt", "kommen", "kompott", "komplett",
                        "kompass", "kommentar", "konzert"],
        "endpoint_silence": 0.35,  # s Stille bis Satzende (schneller als Vosk)
        "audio_chunk": 0.1,        # s je Mikrofon-Lesestück
        "wait_text": "Einen Moment, bitte.",   # wenn etwas dauert
        "auto_restart": True,      # Selbstschutz: Neustart bei RAM-/Piper-Not
        "guard_min_mb": 30,        # MB freier RAM, darunter 60 s -> Neustart
        # tägliche Ruhezeit: listen false = wie "schlafe" (Mikrofon aus,
        # keine Ansagen); Wecker und Timer klingeln trotzdem; null = aus
        "quiet_hours": {"from": "00:00", "to": "05:00", "listen": False},
        "barge_in": True,          # Ansagen mit "stopp" unterbrechen
        "barge_in_conf": 0.9,      # Mindestsicherheit (gegen eigenes Echo)
        "sleep_default": 10,       # min für "schlafe" ohne Zeitangabe
        "ready_text": "Initialisierung abgeschlossen, ich bin empfangsbereit.",
        # Als Dienst: true = Ausgaben auf den Terminals des angemeldeten
        # Benutzers, false = keine Ausgaben (schont die microSD)
        "debug": True,
        # Aussprache-Korrekturen nur für die Sprachausgabe (nach Gehör)
        "pronunciation": {"BLE": "B L E", "WLAN": "W-LAN"},
        # Hardware: "auto" = automatisch erkennen
        "mic": "auto",             # oder Teil des Gerätenamens, z. B. "USB"
        "sound_card": "auto",      # oder z. B. "seeed2micvoicec"
        "mixer_control": "auto",   # oder z. B. "Speaker"
        "leds": "auto",            # "aus" oder {"num": 3, "bus": 0, "device": 1}
        # Geräte
        "refresh_interval": 600,   # s, Hintergrundabfrage der Observer
        "retry_interval": 60,      # s, im Fehlerzustand
        "observer_cache": "observers_cache.json",
        # Skills
        "skills_dir": "skills",
        "skills_config": "skills.json",
        "skills_cache": "skills_cache.json",
    }

    def __init__(self, base_dir=None, config_file="config.json"):
        self.base_dir = base_dir or os.path.dirname(os.path.abspath(__file__))
        for key, value in self.DEFAULTS.items():
            setattr(self, key, value)
        self.config_path = self.path(config_file)
        self.backup = ConfigBackup(self.path(
            self.DEFAULTS.get("backup_dir", "backup")))
        self._load()
        self.backup.snapshot_all([self.config_path,
                                  self.path(self.skills_config),
                                  self.path("switch_locks.json")])

    def _load(self):
        if not os.path.isfile(self.config_path):
            self._write_template()
            return
        try:
            with open(self.config_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            path, data = self.backup.latest_valid(
                os.path.basename(self.config_path))
            if data is None:
                print("!!! {} fehlerhaft ({}), nutze Standardwerte".format(
                    self.config_path, e))
                return
            print("!!! {} fehlerhaft ({}) – nutze Sicherung {} (Datei "
                  "bleibt unverändert)".format(self.config_path, e,
                                               os.path.basename(path)))
            self._apply(data)
            return
        self._apply(data)
        print("Konfiguration: {}".format(self.config_path))
        self._add_missing(data)

    def _apply(self, data):
        for key, value in data.items():
            if key.startswith("_"):
                continue
            if key not in self.DEFAULTS:
                print("  config.json: unbekannter Eintrag '{}' ignoriert"
                      .format(key))
                continue
            setattr(self, key, value)

    def _add_missing(self, data):
        """Neue Einstellungen mit Standardwert ans Ende der vorhandenen
        config.json anhängen; eigene Werte und Reihenfolge bleiben.
        Geschrieben wird nur, wenn wirklich etwas fehlt."""
        missing = [k for k in self.DEFAULTS if k not in data]
        if not missing:
            return
        for key in missing:
            data[key] = self.DEFAULTS[key]
        self.backup.snapshot(self.config_path)       # vorige Fassung
        tmp = self.config_path + ".part"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.config_path)
            print("  config.json ergänzt: {}".format(", ".join(missing)))
        except OSError as e:
            print("  config.json nicht ergänzbar: {}".format(e))

    def _write_template(self):
        data = {"_note": "Nur abweichende Werte nötig; 'auto' = "
                            "automatisch erkennen."}
        data.update(self.DEFAULTS)
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            print("Konfiguration angelegt: {}".format(self.config_path))
        except OSError as e:
            print("  config.json nicht anlegbar: {}".format(e))

    def path(self, value):
        value = os.path.expanduser(value)
        return value if os.path.isabs(value) else \
            os.path.join(self.base_dir, value)


class VoiceAssistant:
    """Baut alle Komponenten aus den Settings zusammen und betreibt die
    Hauptschleife: Mikrofon -> Vosk -> WakeSession -> Befehle."""

    PRELOAD = [
        "Ich bin wieder wach", "Maximale Lautstärke", "Minimale Lautstärke",
        "Keine Änderungen bei den Sensoren", "Kein BLE-Observer erreichbar",
        "Keine Sensoren gefunden", "Der Wetterdienst ist nicht erreichbar",
        "Kein Sender gespeichert", "Lautstärke nicht lesbar",
        Feedback.UNKNOWN,
    ] + list(SystemStatus.MESSAGES.values())

    def __init__(self, settings):
        self.s = settings
        self.audio = self.recognizer = None
        self.started = time.time()

    def stats(self):
        """Programmdaten (für Skills über ctx.stats())."""
        skills = getattr(self, "skills", None)
        status = getattr(self, "status", None)
        return {
            "wake_word": self.dispatcher.wake_word,
            "voice": os.path.splitext(os.path.basename(self.s.voice))[0],
            "piper": type(self.speech).__name__ == "PiperSpeech",
            "skills": len(skills.skills) if skills else 0,
            "sensors": len(self.announcer.spoken),
            "observers": len(self.observers.gateways),
            "commands": len(self.dispatcher.actions),
            "uptime": time.time() - self.started,
            "status": status.state if status else None,
            "status_message": status.message if status else None,
            "networks": [(i, str(ip), str(net)) for i, ip, net
                         in self.observers.networks],
        }

    # --- Aufbau --------------------------------------------------------
    grammar_dirty = False
    exit_code = None
    RESTART_CODE = 3                 # != 0 -> systemd (Restart=on-failure)

    def request_exit(self, code):
        """Hauptschleife geordnet beenden (z. B. Neustart des Dienstes)."""
        self.exit_code = code

    def _mark_grammar(self):
        self.grammar_dirty = True

    def build(self):
        self.sleep = SleepControl()
        self.quiet = QuietHours(self.s.quiet_hours)
        print("Ruhezeit:", self.quiet.text())
        self.guard = SelfGuard(bool(self.s.auto_restart),
                               float(self.s.guard_min_mb))
        self.hardware = AudioHardware(self.s.mic, self.s.sound_card,
                                      self.s.mixer_control,
                                      self.s.leds).detect()
        self._build_speech()
        self._build_recognition()
        self._build_devices()
        self._build_controls()
        self._build_skills()
        self._build_maintenance()
        self._build_session()
        self._preload()

    def _build_speech(self):
        s = self.s
        self.speech = SpeechFactory.create(
            s.path(s.piper_binary), s.path(s.voice),
            cache_dir=s.path(s.tts_cache), number_rate=s.number_rate,
            number_gap=s.speech_pause)
        self.speech.set_lexicon(SpeechLexicon(s.pronunciation))
        self.speech.set_wait_text(s.wait_text)
        self.speech.preload([s.wait_text])
        self.guard.speech = self.speech
        self.tones = ToneFeedback()

    def _build_recognition(self):
        print("Lade Vosk-Modell ...")
        self.model = Model(self.s.path(self.s.vosk_model))
        self.dispatcher = CommandDispatcher(
            self.s.wake_word, vocabulary=Vocabulary(self.model))
        self.dispatcher.add_grammar(WakeSession.CANCEL_WORDS)
        decoys = self.dispatcher.set_decoys(self.s.wake_decoys)
        print("Ausweichwörter:", ", ".join(decoys) or "-")

    def _build_devices(self):
        """BLE-Observer finden und daraus die Sensorliste bilden."""
        self.status = SystemStatus(self.s.retry_interval)
        self.observers = BleObserverRegistry(
            NetworkInfo(), ShellyScanner(),
            self.s.path(self.s.observer_cache))
        print("Suche BLE-Observer im Netz ...")
        self.observers.discover(full=True)
        results = self.observers.fetch()

        self.catalog = SensorCatalog()
        self.inventory = SensorInventory(self.observers, self.catalog)
        print("BTHome-Sensoren:")
        locations, _ = self.inventory.parse(results)
        self.announcer = SensorAnnouncer(locations, self.catalog, self.speech,
                                         number_pause=self.s.number_pause)
        print("Prüfe Befehle gegen den Wortschatz ...")
        self.announcer.register(self.dispatcher)
        self._results = results

    def _build_controls(self):
        s = self.s
        card, control = self.hardware.mixer or (None, None)
        self.volume = VolumeControl(self.speech, self.tones,
                                    card=card, control=control,
                                    step=s.volume_step, minimum=s.volume_min)
        self.volume.register(self.dispatcher)
        self.player = AudioPlayer(volume=s.music_volume)
        self.notices = NoticeQueue(self.player, self.quiet)
        self.player.on_fail = lambda title: self.notices.add(
            lambda: self.speech.say("Wiedergabe fehlgeschlagen."))
        self.alarm = AlarmBell(self.tones, self.speech, self.player)
        self.stopper = StopController()
        self.stopper.register("Alarm", self.alarm.stop)
        self.stopper.register("Wiedergabe", self.player.stop)
        self.stopper.register("Sprachausgabe",
                              getattr(self.speech, "stop", lambda: None))
        self.dispatcher.register("stopp", self.stop_all)
        self.dispatcher.register("stop", self.stop_all, listed=False)

    def _build_skills(self):
        s = self.s
        ctx = SkillContext(self.speech, self.tones, self.volume, self.player,
                           SkillCache(s.path(s.skills_cache)), s.base_dir,
                           stats=self.stats,
                           shellys=lambda: (self.observers.generation,
                                            list(self.observers.shellys)),
                           sleep=self.sleep, settings=s,
                           search=lambda: self.observers.discover(full=True),
                           confirm=lambda *a: self.session.confirm(*a),
                           grammar_changed=self._mark_grammar,
                           network_ok=lambda: self.status.state !=
                           SystemStatus.NO_NETWORK,
                           notices=self.notices, alarm=self.alarm,
                           request_exit=self.request_exit)
        ctx.vocabulary = self.dispatcher.vocabulary
        self.skills = SkillManager(ctx, s.path(s.skills_dir),
                                   s.path(s.skills_config))
        self.skills.load()
        self.skills.register(self.dispatcher)
        self.stopper.register("Skills", self.skills.stop)

    def _build_maintenance(self):
        d = self.dispatcher
        d.set_priority(self.s.priority_commands)
        self.refresher = DeviceRefresher(
            self.inventory, self.announcer, d, self.speech,
            interval=self.s.refresh_interval, status=self.status)
        self.refresher.check(self._results)
        d.register("sensoren aktualisieren", self.refresher.refresh_now)
        d.register("geräte aktualisieren", self.refresher.refresh_now,
                   listed=False)
        d.register("sensoren suchen", self.refresher.search_now)
        d.register("geräte suchen", self.refresher.search_now, listed=False)
        self.help = CommandHelp(
            d, self.speech, providers=[self.announcer, self.volume]
            + self.skills.skills)
        d.register_list("befehle", self.help.announce)
        d.register_list("sensoren", self.announcer.announce_list)

    def _build_session(self):
        s = self.s
        leds = LedIndicator.create(**self.hardware.leds) \
            if self.hardware.leds else NullLeds()
        self.feedback = Feedback(leds, self.tones, self.speech, self.status)
        self.buffer = UtteranceBuffer()
        self.endpoint = EndpointDetector(float(s.endpoint_silence))
        self.session = WakeSession(self.dispatcher, self.feedback,
                                   window=s.window, player=self.player,
                                   done_tone=s.done_tone,
                                   transcriber=FreeTranscriber(self.model),
                                   gate=WakeGate(self.dispatcher.wake_word,
                                                 s.wake_min_conf,
                                                 s.wake_min_level,
                                                 s.command_min_conf,
                                                 float(s.playback_wake_conf),
                                                 float(s.playback_wake_margin)))
        self.ambient = AmbientLevel(seconds=3.0,
                                    chunk_seconds=float(s.audio_chunk))
        self.session.gate.playback = lambda: (
            self.ambient.baseline() if self.rec_mode == "wake" else None)
        self.session.confirm_conf = float(s.confirm_min_conf)
        self.session.playback_conf = float(s.playback_command_conf)
        self.session.playback_window = float(s.playback_window)
        self.feedback.idle()          # LED je nach Systemzustand

    def _preload(self):
        self.speech.preload([self.s.ready_text] + self.PRELOAD
                            + [self.help.text(), self.skills.text()]
                            + self.announcer.preload_texts())
        self.speech.preload(self.announcer.preload_numbers(), low=True)

    def stop_all(self):
        """Sprachbefehl "stopp": alles beenden, dann Ende-Ton."""
        self.stopper.stop_all()
        self.tones.play("stop")

    # --- Betrieb -------------------------------------------------------
    rec_mode = "full"

    def _new_recognizer(self):
        """Volle Befehlsgrammatik + kleiner Erkenner für die Zeit, in der
        Radio/Audio läuft: nur Wake-Word, Ausweichwörter und Vorrang-Befehle
        (spart CPU, kein Wortsalat aus der Wiedergabe)."""
        d = self.dispatcher
        self.full_recognizer = CommandRecognizer(self.model, d.phrases(),
                                                 decoys=d.decoys)
        priority = [p for p in (d.adapt(x) for x in self.s.priority_commands)
                    if p]
        wake_phrases = [d.wake_word] + list(d.decoys) + priority + [
            "{} {}".format(d.wake_word, p) for p in priority]
        self.wake_recognizer = CommandRecognizer(self.model, wake_phrases,
                                                 decoys=d.decoys)
        self.recognizer = self.wake_recognizer if self.rec_mode == "wake" \
            else self.full_recognizer

    def _select_recognizer(self):
        """Während einer Wiedergabe (und ohne offenes Fenster) nur auf das
        Wake-Word hören; sonst alle Befehle."""
        mode = "wake" if self.player.playing() and \
            not self.session.listening else "full"
        if mode == self.rec_mode:
            return
        self.rec_mode = mode
        self.recognizer = self.wake_recognizer if mode == "wake" \
            else self.full_recognizer
        self.recognizer.reset()
        self.buffer.clear()
        self.endpoint.reset()
        self.ambient.reset()
        print("Erkennung: {}".format("nur Wake-Word (Wiedergabe läuft)"
                                     if mode == "wake" else "alle Befehle"))

    def _clear(self, flush=True):
        if flush:
            self.audio.flush()
        self.recognizer.reset()
        self.buffer.clear()
        self.endpoint.reset()

    def _maintenance(self):
        """Hintergrund-Ergebnisse übernehmen (nur im Ruhezustand)."""
        if self.alarm.step() and not self.audio.paused:
            self._clear()                 # Alarmton nicht als Wort erkennen
        if not self.session.listening and self.notices.run_pending() \
                and not self.audio.paused:
            self._clear()
        if not self.session.listening:
            self.refresher.poll()
            self.skills.poll()
            self.player.poll()
            if self.status.take_changed():
                self.feedback.idle()
        if self.refresher.take_dirty() or (self.grammar_dirty and
                                           not self.session.listening):
            self.grammar_dirty = False
            self._new_recognizer()
            self.audio.flush()
            self.speech.preload([self.help.text()]
                                + self.announcer.preload_texts())
            print("Grammatik neu aufgebaut ({} Befehle)".format(
                len(self.dispatcher.phrases())))

    def _listen_once(self):
        self._select_recognizer()
        data = self.audio.read()
        if self.rec_mode == "wake":
            self.ambient.update(data)
        self.buffer.append(data)
        text = self.recognizer.feed(data)
        partial = None
        if text is None:              # eigenes, schnelleres Satzende
            partial = self.recognizer.partial()
            if self.endpoint.update(data, partial):
                text = self.recognizer.finish()
        if text is not None:          # Satzende: Audio des Satzes abholen
            self.endpoint.reset()
            utterance = Utterance(text, self.recognizer.raw,
                                  self.buffer.take(), self.recognizer.words)
        if text:
            print("erkannt:", text if text == self.recognizer.raw
                  else "{}  [{}]".format(text, self.recognizer.raw))
            if self.session.handle(text, utterance):
                self._clear()
        else:
            action = self.session.handle_partial(
                partial if partial is not None else self.recognizer.partial())
            if action:
                self._clear(flush=(action == "flush"))
        if self.session.tick():
            self._clear()

    def _sleep_step(self):
        """Schlaf-Modus oder Ruhezeit: Mikrofon aus, Hintergrundarbeit
        (Wecker, Timer, Sensoren, Cache) läuft weiter. Nach dem Schlaf
        kommt "Ich bin wieder wach", nach der Ruhezeit nichts."""
        if not self.audio.paused:
            self.session.end()
            self.audio.pause()
            self.feedback.idle()          # LEDs aus (rot bei Fehler)
            if self.sleep.active():
                print("schläft bis {} (Mikrofon aus)".format(
                    self.sleep.until_text()))
            else:
                print("Ruhezeit bis {} (Mikrofon aus)".format(
                    self.quiet.end_text()))
        woke = False
        if self.sleep.expired():
            self.sleep.clear()
            woke = True
        if self.sleep.active() or self.quiet.silent():
            if woke:
                print("Schlaf vorbei, Ruhezeit läuft noch bis {}".format(
                    self.quiet.end_text()))
            time.sleep(0.5)
            return
        self.audio.resume()
        self._clear()
        if woke:
            print("wieder wach")
            self.tones.play("start")
            self.speech.say("Ich bin wieder wach")
            self._clear()
        else:
            print("Ruhezeit vorbei, höre wieder zu")

    @staticmethod
    def _terminate(signum, frame):
        """SIGTERM (kill, systemctl, Herunterfahren) wie Strg+C behandeln."""
        raise KeyboardInterrupt

    def run(self):
        self.lock = InstanceLock(self.s.path(".voice.lock")).acquire()
        signal.signal(signal.SIGTERM, self._terminate)
        try:
            self.build()
            index, channels, _ = self.hardware.mic
            self.audio = AudioInput(
                device_index=index, channels=channels,
                chunk=max(400, int(16000 * float(self.s.audio_chunk))))
            self._new_recognizer()
            if self.s.barge_in:
                barge = BargeIn(self.model, self.s.wake_word,
                                float(self.s.barge_in_conf))
                barge.audio, barge.on_stop = self.audio, self.stop_all
                self.speech.set_barge_in(barge)
            self.refresher.start()
            if not self.quiet.silent():       # nachts kein Bereit-Text
                self.speech.say(self.s.ready_text)
            print("Höre zu ... (Strg+C beendet)")
            while self.exit_code is None:
                self._maintenance()
                self._guard()
                if self.sleep.active() or self.quiet.silent():
                    self._sleep_step()
                    continue
                self._listen_once()
        except KeyboardInterrupt:
            pass
        finally:
            self.close()
        if self.exit_code:
            print("Beende mit Code {} (Neustart durch systemd)".format(
                self.exit_code))
            sys.exit(self.exit_code)

    def _guard(self):
        """Selbstschutz prüfen; Neustart nur in Ruhe (kein Fenster, kein
        Klingeln) und nur als Dienst."""
        if self.session.listening or self.alarm.ringing:
            return
        reason = self.guard.reason()
        if not reason:
            return
        if not ServiceConsole.is_service():
            if not self.guard.warned:
                print("!! Selbstschutz: {} – kein Dienst, kein Neustart"
                      .format(reason))
                self.guard.warned = True
            return
        print("!! Selbstschutz: {} – Dienst startet neu".format(reason))
        self.request_exit(self.RESTART_CODE)

    def close(self):
        """Räumt auf – auch nach einem Fehler mitten im Aufbau."""
        parts = (("refresher", "stop"), ("skills", "close"),
                 ("player", "close"), ("feedback", "close"),
                 ("audio", "close"), ("speech", "close"),
                 ("lock", "release"))
        for attr, method in parts:
            closer = getattr(getattr(self, attr, None), method, None)
            if closer:
                try:
                    closer()
                except Exception as e:
                    print("Fehler beim Beenden: {}".format(e))


class ServiceConsole:
    """Ausgabe, wenn das Programm als systemd-Dienst läuft.

    Nichts geht ins Journal. Mit debug=true werden alle Zeilen auf EIN
    Terminal geschrieben: die zuerst angemeldete Sitzung des Benutzers
    (tty1 oder SSH, laut `who`). Weitere Terminals bleiben frei zum Tippen;
    meldet sich das Log-Terminal ab, übernimmt die nächstälteste Sitzung
    (Prüfung alle paar Sekunden).
    Mit debug=false wird alles verworfen. Bis die Konfiguration gelesen ist,
    werden Ausgaben zwischengespeichert."""

    REFRESH = 5.0
    encoding = "utf-8"
    errors = "replace"

    def __init__(self):
        self.user = pwd.getpwuid(os.getuid()).pw_name
        self.lock = threading.RLock()
        self.mode = "buffer"          # buffer | mirror | off
        self.buffer = []
        self.ttys = {}                # Pfad -> Dateideskriptor
        self.checked = 0.0

    @staticmethod
    def is_service():
        return bool(os.environ.get("INVOCATION_ID")) and \
            not sys.stdout.isatty()

    def install(self):
        sys.stdout = sys.stderr = self
        return self

    def configure(self, debug):
        with self.lock:
            self.mode = "mirror" if debug else "off"
            pending, self.buffer = self.buffer, []
        if debug:
            self.write("".join(pending))

    def write(self, text):
        if not text:
            return 0
        with self.lock:
            if self.mode == "buffer":
                self.buffer.append(text)
            elif self.mode == "mirror":
                self._refresh()
                data = text.encode("utf-8", "replace")
                for path, fd in list(self.ttys.items()):
                    try:
                        os.write(fd, data)
                    except OSError:
                        self._drop(path)
        return len(text)

    def _sessions(self):
        try:
            out = subprocess.run(["who"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=2,
                                 universal_newlines=True).stdout
        except (OSError, subprocess.SubprocessError):
            return set()
        sessions = []
        for order, line in enumerate(out.splitlines()):
            fields = line.split()
            if len(fields) >= 2 and fields[0] == self.user:
                path = "/dev/" + fields[1]
                if os.access(path, os.W_OK):
                    login = " ".join(fields[2:4])   # "2026-11-29 18:00"
                    sessions.append((login, order, path))
        if not sessions:
            return set()
        return {min(sessions)[2]}          # nur die älteste Sitzung

    def _refresh(self):
        now = time.monotonic()
        if now - self.checked < self.REFRESH:
            return
        self.checked = now
        wanted = self._sessions()
        for path in set(self.ttys) - wanted:
            self._drop(path)
        for path in wanted - set(self.ttys):
            try:
                self.ttys[path] = os.open(
                    path, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
            except OSError:
                pass

    def _drop(self, path):
        fd = self.ttys.pop(path, None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def flush(self):
        pass

    def isatty(self):
        return False

    def close(self):
        with self.lock:
            for path in list(self.ttys):
                self._drop(path)


def main():
    console = ServiceConsole().install() if ServiceConsole.is_service() \
        else None
    settings = Settings()
    if console:
        console.configure(bool(settings.debug))
    VoiceAssistant(settings).run()


if __name__ == "__main__":
    main()
