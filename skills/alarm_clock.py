"""Skill: Wecker (einer, einmalig, übersteht einen Neustart).

Befehle: "wecker <stunde> uhr [<minute>]"   Minuten in 5er-Schritten,
                                             z. B. "wecker sieben uhr dreißig"
         "wecker aus" / "wecker löschen"
         "wecker status"
Zur Weckzeit: "Guten Morgen, es ist ..." und Klingeln bis "stopp" (höchstens
ring_seconds) – oder, wenn "radio" gesetzt ist, Ansage und dann dieser
Befehl (z. B. ein Radiosender).

skills.json (optional):
    "alarm_clock": {"ring_seconds": 60, "radio": "radio mdr jump"}
"""
import time


class AlarmTime:
    """Nächster Zeitpunkt für eine Uhrzeit: heute, sonst morgen."""

    @staticmethod
    def next(hour, minute, now=None):
        now = now or time.time()
        t = time.localtime(now)
        target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hour, minute,
                              0, 0, 0, -1))
        if target <= now:
            t = time.localtime(target + 24 * 3600 + 3600)   # über DST hinweg
            target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hour,
                                  minute, 0, 0, 0, -1))
        return target

    @staticmethod
    def is_tomorrow(ts, now=None):
        return time.localtime(ts).tm_yday != time.localtime(
            now or time.time()).tm_yday


class AlarmClockSkill(Skill):
    name = "alarm_clock"
    title = "Wecker"
    GROUP = "wecker"
    MINUTE_STEP = 5

    def setup(self):
        self.ring_seconds = int(self.config.get("ring_seconds", 60))
        self.radio = (self.config.get("radio") or "").strip()
        self.dispatcher = None
        self.at = self.ctx.cache.get(self.name, "at")
        if self.at and self.at <= time.time():
            print("  Wecker {} verpasst (Programm lief nicht) – gelöscht"
                  .format(time.strftime("%d.%m. %H:%M",
                                        time.localtime(self.at))))
            self._store(None)
        elif self.at:
            print("  Wecker gestellt: {}".format(time.strftime(
                "%d.%m. %H:%M", time.localtime(self.at))))

    def _store(self, at):
        self.at = at
        self.ctx.cache.set(self.name, "at", at)

    def _clock(self, ts):
        t = time.localtime(ts)
        return self.ctx.text.clock(t.tm_hour, t.tm_min)

    def set_alarm(self, hour, minute):
        at = AlarmTime.next(hour, minute)
        self._store(at)
        day = "morgen " if AlarmTime.is_tomorrow(at) else ""
        print("  Wecker: {}".format(time.strftime(
            "%d.%m. %H:%M", time.localtime(at))))
        self.ctx.speech.say("Wecker für {}{} gestellt.".format(
            day, self._clock(at)))

    def clear(self):
        had = self.at is not None
        self._store(None)
        self.ctx.speech.say("Wecker gelöscht." if had
                            else "Es ist kein Wecker gestellt.")

    def status(self):
        if not self.at:
            self.ctx.speech.say("Es ist kein Wecker gestellt.")
            return
        day = "morgen " if AlarmTime.is_tomorrow(self.at) else "heute "
        self.ctx.speech.say("Der Wecker ist für {}{} gestellt.".format(
            day, self._clock(self.at)))

    def poll(self):
        if not self.at or time.time() < self.at:
            return
        at = self.at
        self._store(None)
        text = "Guten Morgen, es ist {}.".format(self._clock(at))
        print("  Wecker klingelt")
        if self.radio and self.dispatcher:
            self.ctx.speech.say(text)
            if self.dispatcher.execute(self.radio, tolerant=True):
                return
            print("  Wecker: Befehl '{}' nicht ausführbar – klingle".format(
                self.radio))
        self.ctx.ring(text, self.ring_seconds)

    def register(self, dispatcher):
        self.dispatcher = dispatcher
        g, words = self.GROUP, self.ctx.text.number_word
        verbose, dispatcher.verbose = dispatcher.verbose, False
        for hour in range(24):
            h = "ein" if hour == 1 else words(hour)
            dispatcher.register("wecker {} uhr".format(h),
                                lambda a=hour: self.set_alarm(a, 0),
                                listed=False, group=g)
            for minute in range(self.MINUTE_STEP, 60, self.MINUTE_STEP):
                dispatcher.register(
                    "wecker {} uhr {}".format(h, words(minute)),
                    lambda a=hour, b=minute: self.set_alarm(a, b),
                    listed=False, group=g)
        dispatcher.verbose = verbose
        for phrase in ("wecker aus", "wecker löschen"):
            dispatcher.register(phrase, self.clear, listed=False, group=g)
        dispatcher.register("wecker status", self.status, listed=False,
                            group=g)
        dispatcher.describe_group(
            g, "wecker <stunde> uhr [<minute>], z. B. wecker sieben uhr "
            "dreißig; wecker status, wecker aus")

    def help_text(self):
        return "Wecker: wecker sieben uhr dreißig, wecker status, wecker aus"
