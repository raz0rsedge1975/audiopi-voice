"""Skill: Sonnenaufgang und -untergang (offline berechnet).

Befehle: "sonnenaufgang", "wann geht die sonne auf"
         "sonnenuntergang", "wann geht die sonne unter"
         "sonne" (beides)

Koordinaten: "latitude"/"longitude" in skills.json unter "sun", sonst die
des Heimatorts aus "weather".
"""
import math
import time


class SunCalculator:
    """Sonnenauf- und -untergang nach der Sonnenaufgangsgleichung
    (NOAA-Näherung, Genauigkeit etwa eine Minute)."""

    J2000 = 2451545.0
    UNIX_EPOCH_JD = 2440587.5

    def __init__(self, latitude, longitude):
        self.lat, self.lon = float(latitude), float(longitude)

    def times(self, ts=None):
        """(aufgang, untergang) als Unix-Zeit für den Tag von ts; None bei
        Polartag/-nacht."""
        ts = ts or time.time()
        t = time.localtime(ts)
        noon = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0,
                            0, 0, -1))
        jd = noon / 86400.0 + self.UNIX_EPOCH_JD
        n = round(jd - self.J2000 - 0.0009 + self.lon / 360.0)
        j_star = n + 0.0009 - self.lon / 360.0
        m = math.radians((357.5291 + 0.98560028 * j_star) % 360)
        c = 1.9148 * math.sin(m) + 0.02 * math.sin(2 * m) + \
            0.0003 * math.sin(3 * m)
        lam = math.radians((math.degrees(m) + c + 180 + 102.9372) % 360)
        transit = self.J2000 + j_star + 0.0053 * math.sin(m) - \
            0.0069 * math.sin(2 * lam)
        decl = math.asin(math.sin(lam) * math.sin(math.radians(23.4397)))
        phi = math.radians(self.lat)
        cos_w = (math.sin(math.radians(-0.833)) - math.sin(phi) *
                 math.sin(decl)) / (math.cos(phi) * math.cos(decl))
        if not -1.0 <= cos_w <= 1.0:
            return None
        w = math.degrees(math.acos(cos_w)) / 360.0
        to_unix = lambda j: (j - self.UNIX_EPOCH_JD) * 86400.0   # noqa: E731
        return to_unix(transit - w), to_unix(transit + w)


class SunSkill(Skill):
    name = "sun"
    title = "Sonne"
    GROUP = "sonne"

    def setup(self):
        home = self.ctx.skill_config("weather")
        lat = self.config.get("latitude", home.get("latitude", 51.84))
        lon = self.config.get("longitude", home.get("longitude", 12.24))
        self.sun = SunCalculator(lat, lon)

    def _clock(self, ts):
        t = time.localtime(ts)
        return self.ctx.text.clock(t.tm_hour, t.tm_min)

    def _sentence(self, rise):
        times = self.sun.times()
        if times is None:
            return "Heute geht die Sonne hier weder auf noch unter."
        ts = times[0] if rise else times[1]
        past = ts < time.time()
        if rise:
            return ("Die Sonne ist heute um {} aufgegangen." if past else
                    "Die Sonne geht heute um {} auf.").format(self._clock(ts))
        return ("Die Sonne ist heute um {} untergegangen." if past else
                "Die Sonne geht heute um {} unter.").format(self._clock(ts))

    def sunrise(self):
        self.ctx.speech.say(self._sentence(True))

    def sunset(self):
        self.ctx.speech.say(self._sentence(False))

    def both(self):
        self.ctx.speech.say("{} {}".format(self._sentence(True),
                                           self._sentence(False)))

    def register(self, dispatcher):
        g = self.GROUP
        for phrase in ("sonnenaufgang", "wann geht die sonne auf"):
            dispatcher.register(phrase, self.sunrise, listed=False, group=g)
        for phrase in ("sonnenuntergang", "wann geht die sonne unter"):
            dispatcher.register(phrase, self.sunset, listed=False, group=g)
        dispatcher.register("sonne", self.both, listed=False, group=g)
        dispatcher.describe_group(g, "sonnenaufgang, sonnenuntergang")

    def help_text(self):
        return "Sonne: sonnenaufgang, sonnenuntergang"
