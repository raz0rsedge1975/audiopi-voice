"""Skill: Wikipedia – "was ist ..." / "wer ist ..." liest die ersten zwei
Sätze des passenden Artikels der deutschen Wikipedia vor.

Befehle: "was ist <begriff>", "was sind <begriff>"
         "wer ist <name>", "wer war <name>"
Der Begriff wird frei nacherkannt (wie bei "... abspielen"); bei seltenen
Wörtern versteht das kleine Vosk-Modell öfter falsch – deshalb sagt der
Skill zuerst, wonach er sucht.

Texte: Wikipedia, CC BY-SA 4.0 (Quelle wird angesagt). Antworten werden im
Skill-Cache gehalten (max. 50).

skills.json (optional): "wikipedia": {"sentences": 2, "language": "de"}
"""
import re

import requests

PROJECT_URL = "https://github.com/raz0rsedge1975/audiopi-voice"


class WikipediaThrottled(Exception):
    """Wikipedia drosselt gerade (HTTP 429)."""


class WikipediaClient:
    """Sucht einen Artikel und liefert dessen Einleitung als reinen Text."""

    def __init__(self, language="de", sentences=2, timeout=10):
        self.url = "https://{}.wikipedia.org/w/api.php".format(language)
        self.sentences, self.timeout = sentences, timeout
        self.headers = {"User-Agent": "audiopi-voice/1.0 ({})".format(
            PROJECT_URL)}

    def summary(self, term):
        """(titel, text) des besten Treffers oder (None, None)."""
        r = requests.get(self.url, headers=self.headers, timeout=self.timeout,
                         params={"action": "query", "format": "json",
                                 "generator": "search", "gsrsearch": term,
                                 "gsrlimit": 1, "prop": "extracts",
                                 "exintro": 1, "explaintext": 1,
                                 "exsentences": self.sentences,
                                 "redirects": 1})
        if r.status_code == 429:
            raise WikipediaThrottled()
        r.raise_for_status()
        pages = (r.json().get("query") or {}).get("pages") or {}
        for page in pages.values():
            return page.get("title"), page.get("extract") or ""
        return None, None


class SpokenSummary:
    """Macht einen Artikelanfang vorlesbar: Klammern (Aussprache,
    Lebensdaten, Abkürzungen) und Mehrfach-Leerzeichen entfernen."""

    @staticmethod
    def clean(text):
        previous = None
        while previous != text:                  # verschachtelte Klammern
            previous = text
            text = re.sub(r"\s*\([^()]*\)", "", text)
        text = re.sub(r"\s*\[[^\]]*\]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text.replace(" ,", ",").replace(" .", ".")

    @staticmethod
    def ambiguous(text):
        return "steht für" in text[:200] or text.rstrip().endswith(":")


class QuestionParser:
    """ "ist ein quasar" -> "quasar": Hilfsverb und Artikel vorne weg."""

    LEADING = {"ist", "sind", "war", "waren", "ein", "eine", "einer",
               "eines", "der", "die", "das", "den", "dem", "des"}

    def term(self, words):
        words = words.split()
        while words and words[0] in self.LEADING:
            words = words[1:]
        return " ".join(words)


class WikipediaSkill(Skill):
    name = "wikipedia"
    title = "Wikipedia"
    MAX_CACHE = 50
    TRIGGERS = ("was", "wer")
    GRAMMAR = ("was ist", "was sind", "wer ist", "wer war")

    def setup(self):
        self.client = WikipediaClient(self.config.get("language", "de"),
                                      int(self.config.get("sentences", 2)))
        self.parser = QuestionParser()
        self.answers = self.ctx.cache.get(self.name, "answers") or {}

    def _remember(self, term, text):
        self.answers[term] = text
        while len(self.answers) > self.MAX_CACHE:
            self.answers.pop(next(iter(self.answers)))
        self.ctx.cache.set(self.name, "answers", self.answers)

    def ask(self, words):
        term = self.parser.term(words)
        if not term:
            return False
        if term in self.answers:
            print("  wikipedia: {} (aus Cache)".format(term))
            self.ctx.speech.say(self.answers[term])
            return True
        self.ctx.speech.say("Einen Moment, ich suche {}.".format(term))
        try:
            title, extract = self.client.summary(term)
        except WikipediaThrottled:
            self.ctx.speech.say("Wikipedia lässt gerade keine Anfragen zu, "
                                "versuch es später noch einmal.")
            return True
        except (requests.RequestException, ValueError) as e:
            print("  wikipedia: {}".format(e))
            self.ctx.speech.say("Wikipedia ist gerade nicht erreichbar.")
            return True
        text = SpokenSummary.clean(extract or "")
        print("  wikipedia: {} -> {}".format(term, title or "-"))
        if not text:
            self.ctx.speech.say("Dazu habe ich nichts gefunden.")
            return True
        if SpokenSummary.ambiguous(text):
            self.ctx.speech.say("Zu {} gibt es mehrere Bedeutungen. Frag "
                                "bitte genauer.".format(term))
            return True
        answer = "{} Quelle: Wikipedia.".format(text)
        self._remember(term, answer)
        self.ctx.speech.say(answer)
        return True

    def register(self, dispatcher):
        dispatcher.add_grammar(list(self.GRAMMAR))
        for trigger in self.TRIGGERS:
            dispatcher.register_free(trigger, self.ask, first=True)
        dispatcher.describe_group(
            "frei wikipedia", "was ist <begriff>, wer ist <name>, z. B. was "
            "ist ein quasar")

    def help_text(self):
        return "Wikipedia: was ist ein Quasar, wer ist Goethe"
