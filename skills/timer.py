"""Skill: Timer (einer zur Zeit).

Befehle: "timer [für] <eine minute | zwei ... sechzig minuten>"
         "timer abbrechen" / "timer löschen"
         "timer status" / "wie lange noch"
Beim Ablauf klingelt es (Dreifachton + Ansage) bis "stopp", höchstens
ring_seconds – auch im Schlaf-Modus (dann ohne "stopp").

skills.json (optional): "timer": {"ring_seconds": 60}
"""
import time


class CountdownTimer:
    """Ein laufender Timer: Ende, Dauer, Restzeit."""

    def __init__(self):
        self.end, self.minutes = None, 0

    @property
    def running(self):
        return self.end is not None

    def start(self, minutes):
        replaced = self.running
        self.end, self.minutes = time.time() + minutes * 60, minutes
        return replaced

    def cancel(self):
        was, self.end = self.running, None
        return was

    def remaining(self):
        return max(0.0, self.end - time.time()) if self.end else 0.0

    def expired(self):
        return self.end is not None and time.time() >= self.end


class TimerSkill(Skill):
    name = "timer"
    title = "Timer"
    GROUP = "timer"
    MAX_MINUTES = 60

    def setup(self):
        self.timer = CountdownTimer()
        self.ring_seconds = int(self.config.get("ring_seconds", 60))

    def _minutes(self, n):
        return "eine Minute" if n == 1 else "{} Minuten".format(
            self.ctx.text.number_word(n))

    def start(self, minutes):
        replaced = self.timer.start(minutes)
        text = "Timer für {} gestellt.".format(self._minutes(minutes))
        if replaced:
            text += " Der alte Timer ist gelöscht."
        print("  Timer: {} min, Ende {}".format(minutes, time.strftime(
            "%H:%M:%S", time.localtime(self.timer.end))))
        self.ctx.speech.say(text)

    def cancel(self):
        self.ctx.speech.say("Timer gelöscht." if self.timer.cancel()
                            else "Es läuft kein Timer.")

    def status(self):
        if not self.timer.running:
            self.ctx.speech.say("Es läuft kein Timer.")
            return
        rest = int(round(self.timer.remaining()))
        minutes, seconds = divmod(rest, 60)
        words = self.ctx.text.number_word
        if minutes == 0:
            text = "Noch {} Sekunden.".format(words(seconds))
        elif seconds == 0:
            text = "Noch {}.".format(self._minutes(minutes))
        else:
            text = "Noch {} und {} Sekunden.".format(
                self._minutes(minutes), words(seconds))
        self.ctx.speech.say(text)

    def poll(self):
        if self.timer.expired():
            self.timer.cancel()
            print("  Timer abgelaufen")
            self.ctx.ring("Der Timer ist abgelaufen.", self.ring_seconds)

    def register(self, dispatcher):
        g = self.GROUP
        verbose, dispatcher.verbose = dispatcher.verbose, False
        for n in range(1, self.MAX_MINUTES + 1):
            words = "eine minute" if n == 1 else "{} minuten".format(
                self.ctx.text.number_word(n))
            for phrase in ("timer {}", "timer für {}"):
                dispatcher.register(phrase.format(words),
                                    lambda m=n: self.start(m), listed=False,
                                    group=g)
        dispatcher.verbose = verbose
        for phrase in ("timer abbrechen", "timer löschen"):
            dispatcher.register(phrase, self.cancel, listed=False, group=g)
        for phrase in ("timer status", "wie lange noch"):
            dispatcher.register(phrase, self.status, listed=False, group=g)
        dispatcher.describe_group(
            g, "timer <minuten> minuten (1 bis 60), timer status, "
            "timer abbrechen")

    def help_text(self):
        return "Timer: timer zehn minuten, timer status, timer abbrechen"
