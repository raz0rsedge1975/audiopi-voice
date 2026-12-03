"""Skill: Uhrzeit und Datum.

Befehle: "wie spät ist es", "wie viel uhr ist es", "uhrzeit"
         "welcher tag ist heute", "welches datum ist heute", "datum"
"""
import time


class ClockSkill(Skill):
    name = "clock"
    title = "Uhrzeit"
    GROUP = "uhrzeit"
    TIME_PHRASES = ("wie spät ist es", "wie viel uhr ist es", "uhrzeit")
    DATE_PHRASES = ("welcher tag ist heute", "welches datum ist heute",
                    "datum")

    def say_time(self):
        t = time.localtime()
        self.ctx.speech.say("Es ist {}.".format(
            self.ctx.text.clock(t.tm_hour, t.tm_min)))

    def say_date(self):
        self.ctx.speech.say("Heute ist {}.".format(self.ctx.text.date()))

    def register(self, dispatcher):
        for phrase in self.TIME_PHRASES:
            dispatcher.register(phrase, self.say_time, listed=False,
                                group=self.GROUP)
        for phrase in self.DATE_PHRASES:
            dispatcher.register(phrase, self.say_date, listed=False,
                                group=self.GROUP)
        dispatcher.describe_group(self.GROUP,
                                  "wie spät ist es, welcher tag ist heute")

    def help_text(self):
        return "Uhrzeit: wie spät ist es, welcher tag ist heute"
