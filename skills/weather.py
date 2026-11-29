"""Skill: Wetter von Open-Meteo (kostenlos, ohne API-Key).

skills.json:
    "weather": {
        "place": "Dessau-Roßlau", "latitude": 51.84, "longitude": 12.24,
        "places": ["Berlin", "Leipzig",
                   {"name": "frankfurt", "query": "Frankfurt am Main"},
                   {"name": "paris", "query": "Paris", "country": "FR"}]
    }
Ohne "places" gilt die eingebaute Liste (große deutsche Städte + Umgebung
Dessau). Koordinaten holt der Skill über die Open-Meteo-Geocoding-API und
merkt sie in skills_cache.json.

Befehle: "wetter", "wetter morgen", "wetter übermorgen",
         "wetter <ort>", "wetter <ort> morgen", "wetter <ort> übermorgen"
"""
import re
from concurrent.futures import ThreadPoolExecutor

import requests

# WMO-Wettercodes -> Beschreibung
WMO = {
    0: "klar", 1: "überwiegend klar", 2: "teilweise bewölkt", 3: "bedeckt",
    45: "Nebel", 48: "Nebel mit Reif",
    51: "leichter Nieselregen", 53: "Nieselregen", 55: "starker Nieselregen",
    56: "gefrierender Nieselregen", 57: "gefrierender Nieselregen",
    61: "leichter Regen", 63: "Regen", 65: "starker Regen",
    66: "gefrierender Regen", 67: "gefrierender Regen",
    71: "leichter Schneefall", 73: "Schneefall", 75: "starker Schneefall",
    77: "Schneegriesel",
    80: "leichte Regenschauer", 81: "Regenschauer", 82: "heftige Regenschauer",
    85: "Schneeschauer", 86: "starke Schneeschauer",
    95: "Gewitter", 96: "Gewitter mit Hagel", 99: "Gewitter mit Hagel",
}

# Eingebaute Ortsliste: (Sprechname, Suchbegriff für die Geocoding-API)
DEFAULT_PLACES = [
    # Umgebung Dessau-Roßlau
    ("wittenberg", "Lutherstadt Wittenberg"), ("köthen", "Köthen"),
    ("bitterfeld", "Bitterfeld-Wolfen"), ("wolfen", "Wolfen"),
    ("zerbst", "Zerbst"), ("bernburg", "Bernburg"), ("wörlitz", "Wörlitz"),
    ("oranienbaum", "Oranienbaum"), ("aken", "Aken"), ("coswig", "Coswig"),
    ("gräfenhainichen", "Gräfenhainichen"), ("roßlau", "Roßlau"),
    ("halle", "Halle (Saale)"), ("magdeburg", "Magdeburg"),
    ("schönebeck", "Schönebeck"), ("staßfurt", "Staßfurt"),
    ("aschersleben", "Aschersleben"), ("halberstadt", "Halberstadt"),
    ("wernigerode", "Wernigerode"), ("quedlinburg", "Quedlinburg"),
    ("merseburg", "Merseburg"), ("weißenfels", "Weißenfels"),
    ("naumburg", "Naumburg"), ("stendal", "Stendal"),
    # Große deutsche Städte
    ("berlin", "Berlin"), ("hamburg", "Hamburg"), ("münchen", "München"),
    ("köln", "Köln"), ("frankfurt", "Frankfurt am Main"),
    ("stuttgart", "Stuttgart"), ("düsseldorf", "Düsseldorf"),
    ("leipzig", "Leipzig"), ("dortmund", "Dortmund"), ("essen", "Essen"),
    ("bremen", "Bremen"), ("dresden", "Dresden"), ("hannover", "Hannover"),
    ("nürnberg", "Nürnberg"), ("duisburg", "Duisburg"),
    ("bochum", "Bochum"), ("wuppertal", "Wuppertal"),
    ("bielefeld", "Bielefeld"), ("bonn", "Bonn"), ("münster", "Münster"),
    ("mannheim", "Mannheim"), ("karlsruhe", "Karlsruhe"),
    ("augsburg", "Augsburg"), ("wiesbaden", "Wiesbaden"),
    ("aachen", "Aachen"), ("braunschweig", "Braunschweig"),
    ("kiel", "Kiel"), ("chemnitz", "Chemnitz"), ("freiburg", "Freiburg im Breisgau"),
    ("mainz", "Mainz"), ("lübeck", "Lübeck"), ("erfurt", "Erfurt"),
    ("rostock", "Rostock"), ("kassel", "Kassel"), ("potsdam", "Potsdam"),
    ("saarbrücken", "Saarbrücken"), ("oldenburg", "Oldenburg"),
    ("osnabrück", "Osnabrück"), ("darmstadt", "Darmstadt"),
    ("heidelberg", "Heidelberg"), ("regensburg", "Regensburg"),
    ("paderborn", "Paderborn"), ("ingolstadt", "Ingolstadt"),
    ("würzburg", "Würzburg"), ("ulm", "Ulm"), ("wolfsburg", "Wolfsburg"),
    ("göttingen", "Göttingen"), ("koblenz", "Koblenz"),
    ("bremerhaven", "Bremerhaven"), ("jena", "Jena"), ("trier", "Trier"),
    ("cottbus", "Cottbus"), ("gera", "Gera"), ("schwerin", "Schwerin"),
    ("zwickau", "Zwickau"), ("weimar", "Weimar"), ("gotha", "Gotha"),
    ("plauen", "Plauen"), ("görlitz", "Görlitz"), ("frankfurt oder",
                                                   "Frankfurt (Oder)"),
    ("brandenburg", "Brandenburg an der Havel"), ("hildesheim", "Hildesheim"),
    ("salzgitter", "Salzgitter"), ("bamberg", "Bamberg"),
    ("bayreuth", "Bayreuth"), ("passau", "Passau"), ("konstanz", "Konstanz"),
    ("flensburg", "Flensburg"), ("stralsund", "Stralsund"),
    ("greifswald", "Greifswald"), ("wismar", "Wismar"),
    ("neubrandenburg", "Neubrandenburg"), ("sylt", "Sylt"),
    ("garmisch", "Garmisch-Partenkirchen"),
]


class Geocoder:
    """Ortsname -> (Anzeigename, Breite, Länge) über Open-Meteo-Geocoding."""

    URL = "https://geocoding-api.open-meteo.com/v1/search"

    def __init__(self, timeout=10):
        self.timeout = timeout

    def lookup(self, query, country="DE"):
        params = {"name": query, "count": 1, "language": "de",
                  "format": "json"}
        if country:
            params["countryCode"] = country
        r = requests.get(self.URL, params=params, timeout=self.timeout)
        r.raise_for_status()
        results = r.json().get("results") or []
        if not results:
            return None
        hit = results[0]
        return hit["name"], hit["latitude"], hit["longitude"]


class WeatherSkill(Skill):  # noqa: F821
    name = "weather"
    title = "Wetter"
    URL = "https://api.open-meteo.com/v1/forecast"
    DAYS = {"heute": 0, "morgen": 1, "übermorgen": 2}

    def setup(self):
        self.timeout = self.config.get("timeout", 10)
        self.home = (self.config.get("place", "Dessau-Roßlau"),
                     self.config.get("latitude", 51.84),
                     self.config.get("longitude", 12.24))
        self.geocoder = Geocoder(self.timeout)
        self.places = {"dessau": self.home}        # sprechname -> (name, lat, lon)
        entries = [self._entry(e) for e in
                   self.config.get("places", DEFAULT_PLACES)]
        self.failed, self.missing = [], []
        with ThreadPoolExecutor(max_workers=6) as pool:
            for spoken, place in pool.map(self._resolve, entries):
                if place:
                    self.places.setdefault(spoken, place)
        if self.missing:
            print("  weather: nicht gefunden: {}".format(
                ", ".join(self.missing)))
        if self.failed:
            print("  weather: {} Orte nicht abrufbar (offline?), neuer "
                  "Versuch beim nächsten Start".format(len(self.failed)))
        print("  weather: {} Orte bereit".format(len(self.places)))

    def spoken(self, name):
        return self.ctx.text.normalize(name)

    def _entry(self, e):
        """Konfigurationseintrag -> (sprechname, suchbegriff, land)."""
        if isinstance(e, (list, tuple)):
            return e[0], e[1], "DE"
        if isinstance(e, dict):
            query = e.get("query") or e.get("name")
            return (e.get("name") or self.spoken(query), query,
                    e.get("country", "DE"))
        return self.spoken(e), e, "DE"

    def _resolve(self, entry):
        spoken, query, country = entry
        key = "geo:{}:{}".format(country, query)
        cached = self.ctx.cache.get(self.name, key)
        if cached:
            return spoken, tuple(cached)
        try:
            place = self.geocoder.lookup(query, country)
        except (requests.RequestException, ValueError):
            self.failed.append(query)
            return spoken, None
        if not place:
            self.missing.append(query)
            return spoken, None
        self.ctx.cache.set(self.name, key, list(place))
        return spoken, place

    def _fetch(self, lat, lon):
        params = {
            "latitude": lat, "longitude": lon,
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                     "precipitation_probability_max",
            "timezone": "Europe/Berlin", "forecast_days": 3,
        }
        r = requests.get(self.URL, params=params, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def _day_text(self, daily, i, label):
        n = self.ctx.text.number
        text = "{} {}, zwischen {} und {} Grad Celsius".format(
            label, WMO.get(daily["weather_code"][i], "wechselhaft"),
            n(daily["temperature_2m_min"][i]),
            n(daily["temperature_2m_max"][i]))
        rain = (daily.get("precipitation_probability_max") or [None] * 3)[i]
        if rain is not None:
            text += ", Regenwahrscheinlichkeit {}".format(
                self.ctx.text.phrase(rain, "Prozent"))
        return text

    def report(self, day, place=None):
        name, lat, lon = place or self.home
        try:
            data = self._fetch(lat, lon)
        except (requests.RequestException, ValueError) as e:
            print("  weather: {}".format(e))
            self.ctx.speech.say("Der Wetterdienst ist nicht erreichbar")
            return
        print("  Wetterdaten: Open-Meteo.com (CC BY 4.0)")
        daily = data["daily"]
        label = {0: "Heute", 1: "Morgen", 2: "Übermorgen"}[day]
        parts = []
        if day == 0 and "current" in data:
            cur = data["current"]
            parts.append("In {} ist es aktuell {} und {}".format(
                name, self.ctx.text.phrase(cur["temperature_2m"],
                                           "Grad Celsius"),
                WMO.get(cur["weather_code"], "wechselhaft")))
        else:
            parts.append("Wetter für {}".format(name))
        parts.append(self._day_text(daily, day, label))
        self.ctx.speech.say(". ".join(parts) + ".")

    def register(self, dispatcher):
        g = "wetter"
        dispatcher.register("wetter", lambda: self.report(0), listed=False,
                            group=g)
        for word, day in self.DAYS.items():
            dispatcher.register("wetter {}".format(word),
                                lambda d=day: self.report(d), listed=False,
                                group=g)
        verbose, dispatcher.verbose = dispatcher.verbose, False
        skipped = []
        for spoken, place in sorted(self.places.items()):
            if not dispatcher.register("wetter {}".format(spoken),
                                       lambda p=place: self.report(0, p),
                                       listed=False, group=g):
                skipped.append(spoken)
                continue
            for word, day in self.DAYS.items():
                dispatcher.register(
                    "wetter {} {}".format(spoken, word),
                    lambda d=day, p=place: self.report(d, p), listed=False,
                    group=g)
        dispatcher.verbose = verbose
        dispatcher.describe_group(
            g, "wetter [<ort>] [morgen|übermorgen], z. B. wetter berlin "
               "morgen – {} Orte".format(len(self.places) - len(skipped)))
        if skipped:
            print("  weather: Vosk kennt diese Orte nicht: {}".format(
                ", ".join(skipped)))

    def help_text(self):
        return "Wetter: wetter, optional mit Ort und morgen oder übermorgen"
