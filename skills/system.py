"""Skill: Selbstauskunft – wer bin ich, worauf laufe ich, wie geht es mir.

Befehle:
    "wer bist du" / "was bist du"            -> Kurzvorstellung (~10 s)
    "info" / "information" / "systemstatus"  -> vollständiger Bericht

skills.json:
    "system": {
        "max_seconds": 30,       # Obergrenze der Ansage
        "chars_per_second": 13,  # Sprechtempo der Stimme (Kerstin ~13)
        "warn_temp": 70,         # °C
        "warn_percent": 90       # % RAM / Speicherkarte
    }
Auf der Konsole steht immer der vollständige Bericht.
"""
import os
import platform
import re
import shutil
import socket
import subprocess
import time


class SystemProbe:
    """Liest Systemwerte. Jede Methode gibt None zurück, wenn die Quelle
    fehlt (z. B. kein Raspberry Pi) – der Wert wird dann weggelassen."""

    THROTTLE_BITS = {
        0: "Unterspannung", 1: "Takt begrenzt", 2: "gedrosselt",
        3: "Temperaturgrenze",
    }

    @staticmethod
    def _read(path):
        try:
            with open(path, "rb") as f:
                return f.read().decode("utf-8", "ignore").strip("\x00\n ")
        except OSError:
            return None

    @staticmethod
    def _run(args):
        try:
            return subprocess.run(args, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,
                                  universal_newlines=True,
                                  timeout=3).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return None

    def model(self):
        raw = self._read("/proc/device-tree/model")
        if not raw:
            return platform.machine() or None
        raw = re.sub(r"\s+Rev\s+[\d.]+$", "", raw)
        return raw.replace("+", " Plus")

    def os_name(self):
        text = self._read("/etc/os-release") or ""
        m = re.search(r'^PRETTY_NAME="?([^"\n]+)', text, re.M)
        if not m:
            return platform.system() or None
        name = m.group(1)                    # "Raspbian GNU/Linux 10 (buster)"
        short = re.match(r"(\w+).*?(\d+)", name)
        return "{} {}".format(*short.groups()) if short else name

    @staticmethod
    def python():
        return platform.python_version()

    def cpu_temp(self):
        raw = self._read("/sys/class/thermal/thermal_zone0/temp")
        try:
            return int(raw) / 1000.0
        except (TypeError, ValueError):
            return None

    @staticmethod
    def cpu_load():
        try:
            return min(100.0, os.getloadavg()[0] / (os.cpu_count() or 1)
                       * 100)
        except OSError:
            return None

    def memory(self):
        info = {}
        for line in (self._read("/proc/meminfo") or "").splitlines():
            key, _, value = line.partition(":")
            info[key] = int(value.split()[0]) if value.split() else 0
        total, avail = info.get("MemTotal"), info.get("MemAvailable")
        if not total or avail is None:
            return None
        return {"used_pct": (total - avail) * 100.0 / total,
                "total_mb": total / 1024.0}

    @staticmethod
    def disk(path="/"):
        try:
            u = shutil.disk_usage(path)
        except OSError:
            return None
        return {"used_pct": u.used * 100.0 / u.total,
                "free_gb": u.free / 1024.0 ** 3}

    def uptime(self):
        raw = self._read("/proc/uptime")
        try:
            return float(raw.split()[0])
        except (AttributeError, ValueError, IndexError):
            return None

    def wifi(self):
        """{"ssid", "quality"} oder None (kein WLAN)."""
        lines = (self._read("/proc/net/wireless") or "").splitlines()[2:]
        if not lines:
            return None
        parts = lines[0].split()
        try:
            quality = float(parts[2].rstrip(".")) * 100 / 70
        except (IndexError, ValueError):
            quality = None
        return {"iface": parts[0].rstrip(":"),
                "ssid": self._run(["iwgetid", "-r"]) or None,
                "quality": min(100.0, quality) if quality else None}

    @staticmethod
    def ip():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))        # sendet nichts
            addr = s.getsockname()[0]
            s.close()
            return addr
        except OSError:
            return None

    def throttled(self):
        """{"now": [...], "since_boot": [...]} oder None (kein vcgencmd)."""
        out = self._run(["vcgencmd", "get_throttled"])
        m = re.search(r"0x([0-9a-fA-F]+)", out or "")
        if not m:
            return None
        value = int(m.group(1), 16)
        return {
            "now": [t for b, t in self.THROTTLE_BITS.items()
                    if value & (1 << b)],
            "since_boot": [t for b, t in self.THROTTLE_BITS.items()
                           if value & (1 << (b + 16))],
        }

    def collect(self):
        return {name: getattr(self, name)() for name in (
            "model", "os_name", "python", "cpu_temp", "cpu_load", "memory",
            "disk", "uptime", "wifi", "ip", "throttled")}


class SelfReport:
    """Baut aus Messwerten und Programmdaten die Ansage – nach Wichtigkeit
    sortiert und auf max_seconds gekürzt. Konsole: immer vollständig."""

    WARNING, IDENTITY, STATUS, DETAIL = range(4)

    def __init__(self, values, stats, text, max_seconds=30,
                 chars_per_second=13, warn_temp=70, warn_percent=90):
        """text: SpokenText (Zahlen/Einheiten grammatisch richtig)."""
        self.v, self.st, self.t = values, stats, text
        self.n = text.number
        self.budget = max_seconds * chars_per_second
        self.warn_temp, self.warn_percent = warn_temp, warn_percent

    # --- Bausteine -------------------------------------------------------
    def duration(self, seconds):
        """Dauer im Dativ für "seit …": "einem Tag", "3 Stunden"."""
        if seconds is None:
            return None
        minutes = int(seconds // 60)
        days, hours = minutes // 1440, (minutes % 1440) // 60
        if days:
            return self.t.phrase(days, "Tag", "dat")
        if hours:
            return self.t.phrase(hours, "Stunde", "dat")
        return self.t.phrase(max(1, minutes), "Minute", "dat")

    def warnings(self):
        v, w = self.v, []
        thr = v.get("throttled")
        if thr and "Unterspannung" in thr["now"]:
            w.append("Achtung: Unterspannung, bitte das Netzteil prüfen")
        elif thr and "Unterspannung" in thr["since_boot"]:
            w.append("Seit dem Start gab es Unterspannung, "
                     "das Netzteil ist eventuell zu schwach")
        if thr and ("gedrosselt" in thr["now"] or
                    "Temperaturgrenze" in thr["now"]):
            w.append("Der Prozessor wird gerade gedrosselt")
        temp = v.get("cpu_temp")
        if temp is not None and temp >= self.warn_temp:
            w.append("Achtung: Prozessor sehr warm, {}".format(
                self.t.phrase(temp, "Grad Celsius")))
        for key, label in (("memory", "Arbeitsspeicher"),
                           ("disk", "Speicherkarte")):
            data = v.get(key)
            if data and data["used_pct"] >= self.warn_percent:
                w.append("Achtung: {} fast voll, {}".format(
                    label, self.t.phrase(data["used_pct"], "Prozent")))
        if self.st.get("status_message"):
            w.append(self.st["status_message"])
        return w

    def identity(self, short=False):
        v, st = self.v, self.st
        parts = ["Ich bin {}, ein Sprachassistent".format(
            st.get("wake_word", "computer").capitalize())]
        if v.get("model"):
            parts[0] += " auf einem {}".format(v["model"])
        if short:
            return [parts[0]]
        software = []
        if v.get("os_name"):
            software.append(v["os_name"])
        if v.get("python"):
            major_minor = ".".join(v["python"].split(".")[:2])
            software.append("Python {}".format(major_minor.replace(
                ".", " Punkt ")))
        if software:
            parts.append("Ich laufe unter {}".format(" mit ".join(software)))
        voice = "Meine Stimme ist {}".format(
            st.get("voice", "").split("-")[1].capitalize()) \
            if st.get("piper") and "-" in st.get("voice", "") else None
        if voice:
            parts.append(voice + ", ich höre mit Vosk")
        if st:
            t = self.t
            parts.append("Ich kenne {} an {} und habe {}".format(
                t.phrase(st.get("sensors", 0), "Sensor", "akk"),
                t.phrase(st.get("observers", 0), "BLE-Observer", "dat"),
                t.phrase(st.get("skills", 0), "Skill", "akk")))
        return parts

    def status(self):
        v, out = self.v, []
        if v.get("cpu_temp") is not None:
            out.append("Prozessor {}, Last {}".format(
                self.t.phrase(v["cpu_temp"], "Grad"),
                self.t.phrase(v.get("cpu_load") or 0, "Prozent")))
        mem = []
        if v.get("memory"):
            mem.append("Arbeitsspeicher {}".format(
                self.n(v["memory"]["used_pct"])))
        if v.get("disk"):
            mem.append("Speicherkarte {}".format(
                self.n(v["disk"]["used_pct"])))
        if mem:
            out.append("Belegt: {} Prozent".format(" und ".join(mem)))
        wifi = v.get("wifi")
        if wifi:
            text = "WLAN verbunden"
            if wifi.get("ssid"):            # "FRITZ!Box" sprechbar machen
                text += " mit {}".format(" ".join(
                    re.sub(r"[^\w\s]", " ", wifi["ssid"]).split()))
            if wifi.get("quality") is not None:
                text += ", Signal {}".format(
                    self.t.phrase(wifi["quality"], "Prozent"))
            out.append(text)
        elif v.get("ip"):
            out.append("Netzwerk verbunden")
        return out

    def details(self):
        out = []
        sys_up, me_up = self.duration(self.v.get("uptime")), \
            self.duration(self.st.get("uptime"))
        if sys_up and me_up:
            out.append("Das System läuft seit {}, ich seit {}".format(
                sys_up, me_up))
        if self.v.get("ip"):
            out.append("Meine Adresse ist {}".format(
                self.v["ip"].replace(".", " Punkt ")))
        return out

    # --- Ansagen ---------------------------------------------------------
    def _fit(self, sentences):
        """sentences: [(wichtigkeit, text)] in Ansage-Reihenfolge. Gewählt
        wird nach Wichtigkeit (0 = zuerst), solange das Zeitbudget reicht;
        angesagt wird in der ursprünglichen Reihenfolge."""
        chosen, used = set(), 0
        for idx, (_, text) in sorted(enumerate(sentences),
                                     key=lambda e: (e[1][0], e[0])):
            if used + len(text) + 2 > self.budget and chosen:
                continue
            chosen.add(idx)
            used += len(text) + 2
        return ". ".join(t for i, (_, t) in enumerate(sentences)
                         if i in chosen) + "."

    def short(self):
        warn = self.warnings()
        health = warn[0] if warn else "Mir geht es gut"
        return self._fit([(0, s) for s in self.identity(short=True)]
                         + [(0, health)])

    def full(self):
        ident = self.identity()
        sentences = [(self.WARNING, w) for w in self.warnings()]
        sentences.append((self.IDENTITY, ident[0]))       # wer/welcher Pi
        sentences += [(self.DETAIL + 1, s) for s in ident[1:]]  # Software
        sentences += [(self.STATUS, s) for s in self.status()]
        sentences += [(self.DETAIL, s) for s in self.details()]
        return self._fit(sentences)

    def console(self):
        v, st = self.v, self.st
        rows = [
            ("Modell", v.get("model")), ("System", v.get("os_name")),
            ("Python", v.get("python")),
            ("CPU", "{:.1f} °C, Last {:.0f} %".format(
                v["cpu_temp"], v.get("cpu_load") or 0)
                if v.get("cpu_temp") is not None else None),
            ("RAM", "{:.0f} % von {:.0f} MB".format(
                v["memory"]["used_pct"], v["memory"]["total_mb"])
                if v.get("memory") else None),
            ("SD-Karte", "{:.0f} % belegt, {:.1f} GB frei".format(
                v["disk"]["used_pct"], v["disk"]["free_gb"])
                if v.get("disk") else None),
            ("WLAN", "{} {} ({:.0f} %)".format(
                v["wifi"]["iface"], v["wifi"].get("ssid") or "",
                v["wifi"].get("quality") or 0) if v.get("wifi") else None),
            ("IP", v.get("ip")),
            ("Netze", ", ".join("{} {}".format(i, n)
                                for i, _, n in st.get("networks", [])) or None),
            ("Drosselung", "jetzt: {} | seit Start: {}".format(
                ", ".join(v["throttled"]["now"]) or "nein",
                ", ".join(v["throttled"]["since_boot"]) or "nein")
                if v.get("throttled") else None),
            ("Laufzeit", "System seit {}, Programm seit {}".format(
                self.duration(v.get("uptime")),
                self.duration(st.get("uptime")))),
            ("Programm", "{} Sensoren, {} Observer, {} Skills, {} Befehle, "
                         "Status {}".format(st.get("sensors"),
                                            st.get("observers"),
                                            st.get("skills"),
                                            st.get("commands"),
                                            st.get("status"))),
        ]
        return ["  {:<11} {}".format(k, val) for k, val in rows
                if val is not None]


class SystemSkill(Skill):  # noqa: F821  (Skill stellt der SkillManager)
    name = "system"
    title = "Selbstauskunft"

    def setup(self):
        self.probe = SystemProbe()

    def _report(self):
        c = self.config
        return SelfReport(self.probe.collect(), self.ctx.stats(),
                          self.ctx.text,
                          max_seconds=c.get("max_seconds", 30),
                          chars_per_second=c.get("chars_per_second", 13),
                          warn_temp=c.get("warn_temp", 70),
                          warn_percent=c.get("warn_percent", 90))

    def _say(self, report, text):
        print("Selbstauskunft:")
        for line in report.console():
            print(line)
        print("  Ansage ({} Zeichen, ca. {:.0f} s)".format(
            len(text), len(text) / self.config.get("chars_per_second", 13)))
        self.ctx.speech.say(text)

    def who(self):
        report = self._report()
        self._say(report, report.short())

    def info(self):
        report = self._report()
        self._say(report, report.full())

    def register(self, dispatcher):
        for phrase in ("wer bist du", "was bist du"):
            dispatcher.register(phrase, self.who, listed=False)
        for phrase in ("info", "information", "systemstatus",
                       "system status"):
            dispatcher.register(phrase, self.info, listed=False)

    def help_text(self):
        return "Selbstauskunft: wer bist du, oder info"
