"""Skill: Nachrichten – neueste Folge eines Podcasts abspielen
(Standard: tagesschau in 100 Sekunden).

Befehle: "nachrichten"

skills.json (optional):
    "news": {"feed": "https://.../podcast.xml", "title": "Nachrichten",
             "volume": 100}      # mpv-% (Podcasts sind leiser abgemischt
                                 # als Radio; music_volume gilt hier nicht)
"""
import xml.etree.ElementTree as ET

import requests

DEFAULT_FEED = ("https://www.tagesschau.de/multimedia/sendung/"
                "tagesschau_in_100_sekunden/podcast-ts100-audio-100~podcast.xml")


class PodcastFeed:
    """Liest die neueste Folge (Audio-URL, Titel) aus einem RSS-Feed."""

    def __init__(self, url, timeout=10):
        self.url, self.timeout = url, timeout
        self.headers = {"User-Agent": "audiopi-voice/1.0 (https://github.com/"
                                      "raz0rsedge1975/audiopi-voice)"}

    def latest(self):
        r = requests.get(self.url, headers=self.headers,
                         timeout=self.timeout)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for item in root.iter("item"):
            enclosure = item.find("enclosure")
            if enclosure is not None and enclosure.get("url"):
                return enclosure.get("url"), (item.findtext("title") or "")
        return None, None


class NewsSkill(Skill):
    name = "news"
    title = "Nachrichten"

    def setup(self):
        self.feed = PodcastFeed(self.config.get("feed") or DEFAULT_FEED)
        self.label = self.config.get("title", "tagesschau in 100 Sekunden")
        self.volume = int(self.config.get("volume", 100))

    def play(self):
        try:
            url, title = self.feed.latest()
        except (requests.RequestException, ET.ParseError) as e:
            print("  news: Feed nicht lesbar: {}".format(e))
            url = None
        if not url:
            self.ctx.speech.say("Die Nachrichten sind gerade nicht "
                                "erreichbar.")
            return
        print("  news: {}".format(title or url))
        # is_file: Folge ist eine Datei (kein Live-Stream) -> nach einer
        # Unterbrechung an derselben Stelle weiter statt von vorn
        self.ctx.player.play(url, is_file=True, title=self.label,
                             volume=self.volume)

    def register(self, dispatcher):
        dispatcher.register("nachrichten", self.play)

    def help_text(self):
        return "Nachrichten: nachrichten"
