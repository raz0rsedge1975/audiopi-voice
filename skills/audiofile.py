"""Skill: Audiodateien abspielen – bekannte aus audio/, unbekannte von
Wikimedia Commons.

- Jede Datei in audio/ wird zu "<name> abspielen" (hund_bellt.mp3 ->
  "hund bellt abspielen").
- Frei-Befehl: "<irgendwas> abspielen" (z. B. "ente abspielen") – auch für
  Wörter, die noch nie gesagt wurden. Der Begriff wird frei nacherkannt,
  über Wikidata ins Englische übersetzt und auf Commons gesucht. Die Datei
  landet mit Lizenzinfo (.txt) in audio/ und ist ab dem nächsten Start ein
  normaler, schneller Befehl.

skills.json:
    "audiofile": {
        "folder": "audio",
        "contact": "",          # für Wikimedia (User-Agent); leer = Projekt-URL
        "commons": {"katze": "cat meow"},           # optional: feste Suchbegriffe
        "files":   {"katze abspielen": "0436.wav"}, # optional: feste Dateien
        "max_mb": 5
    }
"""
import os
import re
import time
from urllib.parse import urlparse, urlunparse

import requests

EXTENSIONS = (".wav", ".mp3", ".ogg", ".oga", ".opus", ".flac", ".m4a",
              ".webm")
# Aussprache-Aufnahmen (z. B. "De-Ente.ogg", Lingua Libre "LL-Q188 …")
PRONUNCIATION = re.compile(r"^File:([a-z]{2,3}(-[a-z]{2,4})?-|LL-Q\d+)",
                           re.I)


PROJECT_URL = "https://github.com/raz0rsedge1975/audiopi-voice"


class Throttled(Exception):
    """Wikimedia drosselt gerade (HTTP 429), auch nach erneutem Versuch."""


class WikiClient:
    """Gemeinsame HTTP-Basis für Wikimedia-Dienste (User-Agent-Pflicht)."""

    MAX_WAIT = 10        # s: längere Retry-After-Zeiten nicht abwarten

    def __init__(self, contact, timeout=15, notify=None):
        # User-Agent-Richtlinie: Name/Version + Kontakt (URL oder E-Mail)
        self.headers = {"User-Agent": "audiopi-voice/1.0 ({})".format(
            contact or PROJECT_URL)}
        self.timeout = timeout
        self.notify = notify             # Warte-Ansage vor erneutem Versuch

    def request(self, url, **kwargs):
        """GET mit einem erneuten Versuch bei 429 (Retry-After <= MAX_WAIT).
        Löst Throttled aus, wenn Wikimedia weiter drosselt."""
        for attempt in (1, 2):
            r = requests.get(url, headers=self.headers,
                             timeout=self.timeout, **kwargs)
            if r.status_code != 429:
                r.raise_for_status()
                return r
            wait = self._retry_after(r)
            r.close()
            print("  Wikimedia drosselt (429), Retry-After {}".format(
                "{:.0f} s".format(wait) if wait is not None else "-"))
            if attempt == 2 or wait is None or wait > self.MAX_WAIT:
                raise Throttled()
            if self.notify:
                self.notify()
            time.sleep(max(1.0, wait))
        raise Throttled()

    @staticmethod
    def _retry_after(response):
        value = response.headers.get("Retry-After", "")
        try:
            return float(value)
        except ValueError:
            return None

    def get(self, url, **params):
        return self.request(url, params=params).json()


class WikidataTranslator:
    """Übersetzt einen Begriff (de -> en) über die Wikidata-Bezeichnungen."""

    URL = "https://www.wikidata.org/w/api.php"

    def __init__(self, client):
        self.client = client

    def to_english(self, term):
        hits = self.client.get(self.URL, action="wbsearchentities",
                               search=term, language="de", uselang="de",
                               type="item", limit=1, format="json")
        items = hits.get("search") or []
        if not items:
            return None
        data = self.client.get(self.URL, action="wbgetentities",
                               ids=items[0]["id"], props="labels",
                               languages="en", format="json")
        entity = data.get("entities", {}).get(items[0]["id"], {})
        return entity.get("labels", {}).get("en", {}).get("value")


class CommonsAudio:
    """Sucht und lädt Audiodateien von Wikimedia Commons."""

    API = "https://commons.wikimedia.org/w/api.php"

    def __init__(self, client, max_bytes):
        self.client, self.max_bytes = client, max_bytes

    @staticmethod
    def extension(url):
        """Endung aus dem URL-Pfad – ohne ?utm_source=... usw."""
        return os.path.splitext(urlparse(url).path)[1].lower()

    def search(self, query):
        """Bester passender Treffer (dict) oder None; mit Diagnose-Zeile."""
        data = self.client.get(
            self.API, action="query", format="json", generator="search",
            gsrsearch="{} filetype:audio".format(query), gsrnamespace=6,
            gsrlimit=15, prop="imageinfo",
            iiprop="url|size|mime|extmetadata",
            iiextmetadatafilter="LicenseShortName|Artist")
        pages = sorted(data.get("query", {}).get("pages", {}).values(),
                       key=lambda p: p.get("index", 999))
        reasons = {}
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            title, url = page.get("title", ""), info.get("url", "")
            mime, ext = info.get("mime", ""), self.extension(url)
            if PRONUNCIATION.match(title):
                reason = "Aussprache"
            elif not (mime.startswith("audio/") or mime in (
                    "application/ogg", "video/webm")):
                reason = "Typ {}".format(mime or "?")
            elif ext not in EXTENSIONS:
                reason = "Format {}".format(ext or "?")
            elif info.get("size", 0) > self.max_bytes:
                reason = "zu groß"
            else:
                reason = None
            if reason:
                reasons[reason] = reasons.get(reason, 0) + 1
                continue
            print("  Commons '{}': {} Treffer, genommen: {}".format(
                query, len(pages), title))
            meta = info.get("extmetadata", {})
            return {
                "url": url, "ext": ext, "title": title,
                "page": info.get("descriptionurl", ""),
                "license": meta.get("LicenseShortName", {}).get("value", "?"),
                "artist": re.sub(r"<[^>]+>", "",
                                 meta.get("Artist", {}).get("value", "?")),
            }
        print("  Commons '{}': {} Treffer, 0 passend{}".format(
            query, len(pages), " ({})".format(", ".join(
                "{}x {}".format(n, r) for r, n in reasons.items()))
            if reasons else ""))
        return None

    @staticmethod
    def clean_url(url):
        """Download-Adresse ohne ?utm_source=... (Tracking-Anhang)."""
        return urlunparse(urlparse(url)._replace(query="", fragment=""))

    def download(self, hit, target):
        tmp = target + ".part"
        with self.client.request(self.clean_url(hit["url"]),
                                 stream=True) as r:
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(65536):
                    f.write(chunk)
        os.replace(tmp, target)
        with open(os.path.splitext(target)[0] + ".txt", "w",
                  encoding="utf-8") as f:
            f.write("Quelle: {}\nDatei: {}\nUrheber: {}\nLizenz: {}\n".format(
                hit["page"], hit["title"], hit["artist"].strip(),
                hit["license"]))


class AudioFileSkill(Skill):  # noqa: F821  (Skill stellt der SkillManager)
    name = "audiofile"
    title = "Audiodateien"

    def setup(self):
        self.folder = self.ctx.path(self.config.get("folder", "audio"))
        os.makedirs(self.folder, exist_ok=True)
        client = WikiClient(self.config.get("contact"),
                            notify=self.ctx.speech.say_wait)
        self.commons = CommonsAudio(
            client, int(self.config.get("max_mb", 5) * 1024 * 1024))
        self.translator = WikidataTranslator(client)
        self.queries = self.config.get("commons", {})   # feste Suchbegriffe
        self.manual = {}
        for phrase, fname in self.config.get("files", {}).items():
            name = phrase[:-len(" abspielen")] if phrase.endswith(
                " abspielen") else phrase
            path = os.path.join(self.folder, fname)
            if os.path.isfile(path):
                self.manual[name] = path
            else:
                print("  audiofile: Datei fehlt: {}".format(path))

    # --- Dateien ---------------------------------------------------------
    def spoken(self, stem):
        return self.ctx.text.normalize(stem)

    def _scan(self):
        found = {}
        for fname in sorted(os.listdir(self.folder)):
            stem, ext = os.path.splitext(fname)
            if ext.lower() in EXTENSIONS:
                found.setdefault(self.spoken(stem),
                                 os.path.join(self.folder, fname))
        return found

    def _find(self, name):
        return self.manual.get(name) or self._scan().get(name)

    # --- Commons ---------------------------------------------------------
    def _queries(self, name):
        """Suchbegriffe: fester Begriff, sonst Englisch (Wikidata), Deutsch."""
        if name in self.queries:
            return [self.queries[name]]
        queries = []
        try:
            english = self.translator.to_english(name)
            if english:
                print("  Wikidata: {} -> {}".format(name, english))
                queries.append(english)
        except (requests.RequestException, ValueError, KeyError) as e:
            print("  Wikidata nicht erreichbar: {}".format(e))
        if name not in queries:
            queries.append(name)
        return queries

    def _fetch(self, name):
        """Pfad der geladenen Datei; None = nichts gefunden;
        "throttled" = Wikimedia drosselt gerade."""
        self.ctx.speech.say("Moment, ich suche {}".format(name))
        try:
            for query in self._queries(name):
                hit = self.commons.search(query)
                if hit:
                    target = os.path.join(self.folder,
                                          name.replace(" ", "_") + hit["ext"])
                    self.commons.download(hit, target)
                    print("  audiofile: gespeichert als {} ({}, {})".format(
                        os.path.basename(target), hit["license"],
                        hit["artist"].strip()))
                    return target
        except Throttled:
            return "throttled"
        except (requests.RequestException, OSError, ValueError) as e:
            print("  audiofile: Suche/Download fehlgeschlagen: {}".format(e))
        return None

    # --- Befehle ---------------------------------------------------------
    def play(self, name):
        name = self.spoken(name)
        path = self._find(name) or self._fetch(name)
        if path == "throttled":
            self.ctx.speech.say("Wikimedia lässt gerade keine Downloads zu, "
                                "versuch es später noch einmal.")
            return True
        if not path:
            self.ctx.speech.say("Ich habe nichts für {} gefunden".format(name))
            return True          # Befehl wurde verstanden und beantwortet
        self.ctx.player.play(path, is_file=True, title=name)
        return True

    def register(self, dispatcher):
        names = set(self.manual) | set(self.queries) | set(self._scan())
        self.spoken_names = []
        for name in sorted(names):
            phrase = dispatcher.register(
                "{} abspielen".format(name),
                lambda n=name: self.play(n), listed=False, group="abspielen")
            if phrase:
                self.spoken_names.append(phrase[:-len(" abspielen")])
        dispatcher.register_free("abspielen", self.play,
                                 "<beliebiges wort> abspielen, z. B. ente "
                                 "abspielen")

    def help_text(self):
        known = ", ".join(self.spoken_names) if getattr(
            self, "spoken_names", None) else ""
        text = "Audiodateien: beliebiges Wort und abspielen"
        return text + (", zum Beispiel {}".format(known) if known else "")
