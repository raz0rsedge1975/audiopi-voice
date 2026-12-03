"""Skill: Begrüßung.

Befehle: "hallo", "guten morgen", "guten tag", "guten abend"
"hallo" -> "Hallo"; "guten ..." -> Gruß passend zur Uhrzeit.

skills.json (optional, volle Stunden):
    "greeting": {"morning": 5, "day": 10, "evening": 18}
"""
import time


class DayTime:
    """Ordnet eine Stunde einer Tageszeit zu."""

    def __init__(self, morning=5, day=10, evening=18):
        self.morning, self.day, self.evening = morning, day, evening

    def greeting(self, hour=None):
        hour = time.localtime().tm_hour if hour is None else hour
        if self.morning <= hour < self.day:
            return "Guten Morgen"
        if self.day <= hour < self.evening:
            return "Guten Tag"
        return "Guten Abend"


class GreetingSkill(Skill):
    name = "greeting"
    title = "Begrüßung"
    HELLO = "Hallo"
    GROUP = "begruessung"

    def setup(self):
        cfg = self.config
        self.daytime = DayTime(int(cfg.get("morning", 5)),
                               int(cfg.get("day", 10)),
                               int(cfg.get("evening", 18)))
        self.ctx.speech.preload([self.HELLO, "Guten Morgen", "Guten Tag",
                                 "Guten Abend"])

    def hello(self):
        self.ctx.speech.say(self.HELLO)

    def greet(self):
        self.ctx.speech.say(self.daytime.greeting())

    def register(self, dispatcher):
        g = self.GROUP
        dispatcher.register("hallo", self.hello, listed=False, group=g)
        for part in ("morgen", "tag", "abend"):
            dispatcher.register("guten {}".format(part), self.greet,
                                listed=False, group=g)
        dispatcher.describe_group(g, "hallo, guten morgen/tag/abend")

    def help_text(self):
        return "Begrüßung: hallo, guten morgen, guten tag, guten abend"
