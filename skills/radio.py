"""Skill: Internetradio über radio.garden (inoffizielle API).

skills.json:
    "radio": {
        "stations": [
            {"name": "mdr jump", "query": "MDR JUMP"},
            {"name": "radio saw", "query": "radio SAW",
             "url": "https://..."}            # optional: direkte Rückfall-URL
        ],
        "place": "Dessau"                     # optional: Sender des Ortes
    }

Befehle: "radio <name>", "radio" (letzter Sender), "radio aus", "stopp"
Aufgelöste Channel-IDs werden in skills_cache.json gemerkt.
"""
import re
import threading

import requests


class RadioGarden:
    """Zugriff auf die (undokumentierte) radio.garden-API."""

    BASE = "https://radio.garden/api"
    HEADERS = {"User-Agent": "Mozilla/5.0 (voice_commands radio skill)",
               "Accept": "application/json"}

    def __init__(self, timeout=10):
        self.timeout = timeout

    def _get(self, path, **params):
        r = requests.get(self.BASE + path, params=params,
                         headers=self.HEADERS, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    @staticmethod
    def _id(url):
        return url.rstrip("/").split("/")[-1] if url else None

    def search(self, query, kind="channel"):
        """Treffer [(titel, id)] des gewünschten Typs (channel / place)."""
        data = None
        for path in ("/search", "/search/secure"):
            try:
                data = self._get(path, q=query)
                break
            except (requests.RequestException, ValueError):
                continue
        if data is None:
            raise requests.RequestException("radio.garden-Suche fehlgeschlagen")
        hits = []
        for hit in data.get("hits", {}).get("hits", []):
            src = hit.get("_source", {})
            src = src.get("page", src)
            if src.get("type") != kind:
                continue
            cid = self._id(src.get("url")) or hit.get("_id")
            if cid:
                hits.append((src.get("title", query), cid))
        return hits

    def place_channels(self, place_id):
        """Alle Sender eines Ortes [(titel, id)]."""
        data = self._get("/ara/content/page/{}/channels".format(place_id))
        found = []

        def walk(node):
            if isinstance(node, dict):
                page = node.get("page", node)
                url = page.get("url", "") if isinstance(page, dict) else ""
                if url.startswith("/listen/") and page.get("title"):
                    found.append((page["title"], self._id(url)))
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(data)
        return list(dict(found[::-1]).items())[::-1]   # Duplikate raus

    def stream_url(self, channel_id):
        return "{}/ara/content/listen/{}/channel.mp3".format(
            self.BASE, channel_id)


class RadioSkill(Skill):  # noqa: F821
    name = "radio"
    title = "Radio"

    def setup(self):
        self.api = RadioGarden(self.config.get("timeout", 10))
        self.stations = {}           # sprechname -> url
        entries = list(self.config.get("stations", []))
        if self.config.get("place"):
            entries += self._place_entries(self.config["place"])
        threads = [threading.Thread(target=self._resolve, args=(e,),
                                    daemon=True) for e in entries]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        print("  radio: {} Sender bereit".format(len(self.stations)))

    def spoken(self, title):
        """Sendername -> sprechbarer Name ("MDR JUMP" -> "mdr jump")."""
        text = self.ctx.text.normalize(title)
        return " ".join(w for w in text.split() if not w.isdigit())

    def _place_entries(self, place):
        cache_key = "place:" + place
        try:
            places = self.api.search(place, kind="place")
            if not places:
                raise ValueError("Ort nicht gefunden")
            channels = self.api.place_channels(places[0][1])
            self.ctx.cache.set(self.name, cache_key, channels)
        except (requests.RequestException, ValueError) as e:
            print("  radio: Ort {} nicht abrufbar ({}), nutze Cache"
                  .format(place, e))
            channels = self.ctx.cache.get(self.name, cache_key, [])
        return [{"name": self.spoken(t), "id": cid, "title": t}
                for t, cid in channels]

    def _resolve(self, entry):
        name = entry.get("name") or self.spoken(entry.get("query", ""))
        if not name:
            return
        cid = entry.get("id")
        query = entry.get("query")
        if not cid and query:
            try:
                hits = self.api.search(query)
                if hits:
                    cid = hits[0][1]
                    self.ctx.cache.set(self.name, "q:" + query, cid)
                    print("  radio: {} -> {} ({})".format(
                        name, hits[0][0], cid))
            except (requests.RequestException, ValueError) as e:
                print("  radio: Suche '{}' fehlgeschlagen: {}".format(
                    query, e))
            if not cid:
                cid = self.ctx.cache.get(self.name, "q:" + query)
        if cid:
            self.stations[name] = self.api.stream_url(cid)
        elif entry.get("url"):
            self.stations[name] = entry["url"]
        else:
            print("  radio: kein Stream für '{}'".format(name))

    def play(self, name):
        url = self.stations.get(name)
        if not url:
            self.ctx.speech.say("Kein Sender gespeichert")
            return
        self.ctx.cache.set(self.name, "last", name)
        self.ctx.player.play(url, title="Radio " + name)

    def play_last(self):
        last = self.ctx.cache.get(self.name, "last")
        if last not in self.stations:
            last = next(iter(self.stations), None)
        if last:
            self.play(last)
        else:
            self.ctx.speech.say("Keine Radiosender eingerichtet")

    def register(self, dispatcher):
        self.spoken_names = []
        for name in self.stations:
            phrase = dispatcher.register(
                "radio {}".format(name),
                lambda n=name: self.play(n), listed=False)
            if phrase:
                self.spoken_names.append(phrase[len("radio "):])
        dispatcher.register("radio", self.play_last, listed=False)
        dispatcher.register("radio aus", self.ctx.player.stop, listed=False)

    def help_text(self):
        if not getattr(self, "spoken_names", None):
            return ""
        return "Radio: radio, dann der Sender: {}. Radio aus oder stopp " \
               "beendet".format(", ".join(sorted(self.spoken_names)))
