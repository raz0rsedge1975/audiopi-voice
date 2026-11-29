"""Skill: Schlaf-Modus – für 1 bis 60 Minuten physisch nicht zuhören.

Befehle: "schlafe [für] <n> minuten", "schlaf [für] <n> minuten",
         "schlafe" (Standard aus config.json: sleep_default, 10 min)

Während des Schlafs ist das Mikrofon angehalten: nichts wird erkannt,
auch nicht "computer" oder "stopp". Radio und Hintergrundarbeit laufen
weiter. Früher wecken nur per Neustart des Dienstes.
"""


class SleepSkill(Skill):
    name = "sleep"
    title = "Schlafen"
    GROUP = "schlafen"

    def setup(self):
        settings = self.ctx.settings
        self.default = getattr(settings, "sleep_default", 10) if settings \
            else 10
        self.maximum = self.ctx.sleep.MAX_MINUTES if self.ctx.sleep else 60
        self.ctx.speech.preload([self._announcement(n) for n in
                                 (1, 5, 10, 15, 20, 30, 45, 60)])

    def _duration(self, n):
        """1 -> "eine Minute", 10 -> "zehn Minuten" (gesprochen)."""
        if n == 1:
            return "eine Minute"
        return "{} Minuten".format(self.ctx.text.number_word(n))

    def _announcement(self, n):
        return "Ich schlafe für {}.".format(self._duration(n))

    def sleep(self, minutes):
        if not self.ctx.sleep:
            return
        minutes = max(1, min(int(minutes), self.maximum))
        self.ctx.speech.say(self._announcement(minutes))
        self.ctx.sleep.start(minutes)

    def register(self, dispatcher):
        g = self.GROUP
        verbose, dispatcher.verbose = dispatcher.verbose, False
        missing = []
        for verb in ("schlafe", "schlaf"):
            dispatcher.register(verb, lambda: self.sleep(self.default),
                                listed=False, group=g)
            for n in range(1, self.maximum + 1):
                words = "eine minute" if n == 1 else "{} minuten".format(
                    self.ctx.text.number_word(n))
                ok = False
                for phrase in ("{} für {}", "{} {}"):
                    ok |= bool(dispatcher.register(
                        phrase.format(verb, words),
                        lambda m=n: self.sleep(m), listed=False, group=g))
                if not ok and verb == "schlafe":
                    missing.append(n)
        dispatcher.verbose = verbose
        dispatcher.describe_group(
            g, "schlafe [für] <minuten> minuten, 1 bis {}".format(
                self.maximum))
        if missing:
            print("  sleep: Vosk kennt diese Zahlen nicht: {}".format(
                ", ".join(str(n) for n in missing)))

    def help_text(self):
        return "Schlafen: schlafe für zehn minuten, höchstens {}".format(
            self.maximum)
