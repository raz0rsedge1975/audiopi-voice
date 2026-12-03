"""Skill: schaltbare Shelly-Komponenten (Gen2/Gen3/Pro).

Befehle: "schalter listen" / "liste schalter" (alle, mit Zustand)
         "liste schalter an|ein", "liste schalter aus" (nur diese)
         "schalter suchen" / "schalter aktualisieren" (Netz neu durchsuchen)

Stufe 1: Erkennung. Beim Start (und nach jeder neuen Netzsuche, z. B.
"sensoren suchen") werden alle Shellys nach switch:N und light:N gefragt
und als Liste mit Sprechnamen ausgegeben. Geschaltet wird noch nichts.

Sprechname: Name der Komponente im Shelly > Gerätename > "schalter N".

skills.json (optional):
    "switches": {
        "cache": "switches_cache.json",
        "timeout": 5
    }
"""
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import requests


class ShellyRpc:
    """Minimaler RPC-Zugriff auf ein Gen2+-Shelly."""

    def __init__(self, host, timeout=5):
        self.host, self.timeout = host, (3, timeout)
        self.url = "http://{}/rpc".format(host)

    def call(self, method, params=None):
        r = requests.post(self.url, json={"id": 1, "method": method,
                                          "params": params or {}},
                          timeout=self.timeout)
        r.raise_for_status()
        data = r.json()
        if "error" in data:
            raise ValueError("RPC-Fehler {}".format(data["error"]))
        return data["result"]


class SwitchComponent:
    """Eine schaltbare Komponente, z. B. switch:0 eines Plus 1PM."""

    KINDS = ("switch", "light")

    def __init__(self, device_id, host, device_name, model, key, name,
                 state=None, spoken=None):
        self.device_id, self.host = device_id, host
        self.device_name, self.model = device_name, model
        self.key, self.name, self.state = key, name, state
        self.spoken = spoken

    @property
    def kind(self):
        return self.key.split(":")[0]

    @property
    def number(self):
        return int(self.key.split(":")[1])

    def to_dict(self):
        return {"device_id": self.device_id, "host": self.host,
                "device_name": self.device_name, "model": self.model,
                "key": self.key, "name": self.name, "spoken": self.spoken}

    @classmethod
    def from_dict(cls, d):
        return cls(d["device_id"], d["host"], d.get("device_name"),
                   d.get("model", "?"), d["key"], d.get("name"),
                   spoken=d.get("spoken"))

    def state_text(self):
        return {True: "an", False: "aus"}.get(self.state, "?")


class SwitchInventory:
    """Sammelt die schaltbaren Komponenten aller Shellys und vergibt
    eindeutige Sprechnamen."""

    def __init__(self, text, timeout=5):
        self.text, self.timeout = text, timeout

    def _query(self, shelly):
        """[SwitchComponent] eines Shellys; None = nicht abfragbar."""
        rpc = ShellyRpc(shelly["host"], self.timeout)
        try:
            config = rpc.call("Shelly.GetConfig")
            status = rpc.call("Shelly.GetStatus")
        except (requests.RequestException, ValueError):
            return None
        device = ((config.get("sys") or {}).get("device") or {}).get("name") \
            or shelly.get("name")
        comps = []
        for key in sorted(config):
            if key.split(":")[0] not in SwitchComponent.KINDS or \
                    ":" not in key:
                continue
            state = (status.get(key) or {}).get("output")
            comps.append(SwitchComponent(
                shelly["id"], shelly["host"], device, shelly["model"], key,
                (config[key] or {}).get("name"), state))
        return comps

    def collect(self, shellys):
        """(komponenten, nicht abfragbare Hosts)."""
        if not shellys:
            return [], []
        with ThreadPoolExecutor(max_workers=8) as pool:
            answers = list(pool.map(self._query, shellys))
        comps, failed = [], []
        for shelly, answer in zip(shellys, answers):
            if answer is None:
                failed.append(shelly)
            else:
                comps.extend(answer)
        self.name_all(comps)
        return comps, failed

    @staticmethod
    def keep_offline(comps, failed, previous):
        """Schalter von gerade nicht erreichbaren Shellys aus der vorigen
        Liste behalten (mit bisherigem Namen) statt sie zu verlieren."""
        hosts = {f["host"] for f in failed}
        ids = {f["id"] for f in failed}
        names = {c.spoken for c in comps}
        kept = [c for c in previous
                if (c.host in hosts or c.device_id in ids)
                and c.spoken not in names]
        return comps + kept

    def name_all(self, comps):
        per_device = {}
        for c in comps:
            per_device.setdefault(c.device_id, []).append(c)
        used, counter = set(), 0
        for c in comps:
            base = self.text.normalize(c.name or "")
            if not base and c.device_name:
                base = self.text.normalize(c.device_name)
                if len(per_device[c.device_id]) > 1:
                    base = "{} {}".format(base, c.number + 1)
            if not base:
                counter += 1
                base = "schalter {}".format(counter)
            spoken, n = base, 2
            while spoken in used:                 # doppelte Namen
                spoken = "{} {}".format(base, n)
                n += 1
            used.add(spoken)
            c.spoken = spoken


class SwitchStates:
    """Aktuelle Zustände live abfragen – ein Shelly.GetStatus pro Gerät,
    alle parallel."""

    def __init__(self, timeout=3):
        self.timeout = timeout

    def _status(self, host):
        try:
            return ShellyRpc(host, self.timeout).call("Shelly.GetStatus")
        except (requests.RequestException, ValueError):
            return None

    def fetch(self, comps):
        """{(device_id, key): True/False/"offline"/None}; None = Zustand
        unbekannt, "offline" = Shelly nicht erreichbar."""
        hosts = sorted({c.host for c in comps})
        with ThreadPoolExecutor(max_workers=8) as pool:
            status = dict(zip(hosts, pool.map(self._status, hosts)))
        result = {}
        for c in comps:
            answer = status.get(c.host)
            result[(c.device_id, c.key)] = "offline" if answer is None \
                else (answer.get(c.key) or {}).get("output")
        return result


class SwitchCache:
    """Letzte bekannte Schalterliste (falls das Netz beim Start fehlt)."""

    def __init__(self, path):
        self.path = path

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return [SwitchComponent.from_dict(d)
                        for d in json.load(f).get("switches", [])]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def save(self, comps):
        tmp = self.path + ".part"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"switches": [c.to_dict() for c in comps]}, f,
                          ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except OSError as e:
            print("  switches: Cache nicht speicherbar: {}".format(e))


class SwitchSkill(Skill):
    name = "switches"
    title = "Schalter"
    devices = True                   # Liste direkt nach den Sensoren
    NONE = "Keine Schalter gefunden"
    FILTER_WORDS = {"an": True, "ein": True, "aus": False}
    NOTICE_AFTER = 2.0               # s, danach Warte-Ansage

    def setup(self):
        self.inventory = SwitchInventory(self.ctx.text,
                                         self.config.get("timeout", 5))
        self.cache = SwitchCache(self.ctx.path(
            self.config.get("cache", "switches_cache.json")))
        self.dispatcher = None
        self.states = SwitchStates(self.config.get("state_timeout", 3))
        self.ctx.speech.preload([self.NONE, "Kein Schalter ist an.",
                                 "Kein Schalter ist aus."])
        self.lock = threading.Lock()
        self.busy = False
        self.generation, shellys = self.ctx.shellys()
        self.comps, self.failed = self.inventory.collect(shellys)
        self.from_cache = False
        if shellys:
            self.comps = self.inventory.keep_offline(
                self.comps, self.failed, self.cache.load())
            self.cache.save(self.comps)
        else:
            self.comps, self.from_cache = self.cache.load(), True
        self.report()

    # --- Ausgabe -------------------------------------------------------
    def _missing_words(self, spoken):
        voc = self.ctx.vocabulary
        if not voc:
            return []
        return [w for w in spoken.split() if voc.adapt(w)[0] is None]

    def report(self):
        print("Shelly-Schalter{}:".format(
            " (aus Cache)" if self.from_cache else ""))
        for c in self.comps:
            label = c.name or c.device_name or "-"
            line = "  {:<24} <- {:<8} {} ({}, {}) {}".format(
                c.spoken, c.key, label, c.model, c.host, c.state_text())
            bad = self._missing_words(c.spoken)
            if bad:
                line += "   !! Vosk kennt nicht: {}".format(", ".join(bad))
            print(line)
        for shelly in self.failed:
            print("  {:<16} {} – nicht abfragbar".format(
                shelly["host"], shelly.get("name") or shelly["id"]))
        if not self.comps:
            print("  keine schaltbaren Shellys gefunden")

    # --- Skill-Schnittstelle -------------------------------------------
    def register(self, dispatcher):
        self.dispatcher = dispatcher
        dispatcher.register_list("schalter", self.announce_list)
        for word, on in self.FILTER_WORDS.items():
            for phrase in ("liste schalter {}", "schalter listen {}"):
                dispatcher.register(phrase.format(word),
                                    lambda o=on: self.announce_filtered(o),
                                    listed=False, group="schalter")
        for phrase in ("schalter suchen", "schalter aktualisieren"):
            dispatcher.register(phrase, self.search, listed=False,
                                group="schalter")
        dispatcher.describe_group(
            "schalter", "liste schalter [an|aus], schalter suchen")

    def _fetch_states(self, comps):
        """Zustände holen; dauert es länger, kommt die Warte-Ansage."""
        result = {}
        t = threading.Thread(
            target=lambda: result.update(self.states.fetch(comps)),
            daemon=True)
        t.start()
        t.join(self.NOTICE_AFTER)
        if t.is_alive():
            self.ctx.speech.say_wait()
            t.join()
        return result

    def announce_list(self):
        with self.lock:
            comps = list(self.comps)
        if not comps:
            self.ctx.speech.say(self.NONE)
            return
        states = self._fetch_states(comps)
        words = {True: "an", False: "aus", "offline": "nicht erreichbar"}
        items = ["{} {}".format(c.spoken, words.get(
            states.get((c.device_id, c.key)), "unbekannt")) for c in comps]
        self.ctx.speech.say("{}: {}.".format(
            self.ctx.text.phrase(len(comps), "Schalter"), ", ".join(items)))

    def poll(self):
        """Nach einer neuen Netzsuche die Liste im Hintergrund erneuern."""
        generation, shellys = self.ctx.shellys()
        if generation == self.generation or self.busy:
            return
        self.generation, self.busy = generation, True

        def worker():
            try:
                comps, failed = self.inventory.collect(shellys)
                comps = self.inventory.keep_offline(comps, failed,
                                                    self.comps)
                old = [c.to_dict() for c in self.comps]
                with self.lock:
                    self.comps, self.failed = comps, failed
                    self.from_cache = False
                if shellys:
                    self.cache.save(comps)
                if [c.to_dict() for c in comps] != old:
                    self.report()
            finally:
                self.busy = False

        threading.Thread(target=worker, daemon=True).start()

    def announce_filtered(self, on):
        """Nur eingeschaltete (on=True) bzw. ausgeschaltete Schalter."""
        with self.lock:
            comps = list(self.comps)
        word = "an" if on else "aus"
        if not comps:
            self.ctx.speech.say(self.NONE)
            return
        states = self._fetch_states(comps)
        chosen = [c.spoken for c in comps
                  if states.get((c.device_id, c.key)) is on]
        offline = sum(1 for c in comps
                      if states.get((c.device_id, c.key)) == "offline")
        if not chosen:
            text = "Kein Schalter ist {}.".format(word)
        elif len(chosen) == 1:
            text = "Ein Schalter ist {}: {}.".format(word, chosen[0])
        else:
            text = "{} Schalter sind {}: {}.".format(
                len(chosen), word, ", ".join(chosen))
        if offline:
            text += " Einer nicht erreichbar." if offline == 1 else \
                " {} nicht erreichbar.".format(offline)
        self.ctx.speech.say(text)

    def search(self):
        """Netz neu durchsuchen, Schalter neu abfragen, Änderungen ansagen."""
        self.ctx.speech.say_wait()
        self.ctx.search_devices()
        generation, shellys = self.ctx.shellys()
        comps, failed = self.inventory.collect(shellys)
        comps = self.inventory.keep_offline(comps, failed, self.comps)
        with self.lock:
            old = {c.spoken for c in self.comps}
            self.comps, self.failed = comps, failed
            self.from_cache = False
            self.generation = generation       # poll() nicht doppelt
        if shellys:
            self.cache.save(comps)
        self.report()
        new = {c.spoken for c in comps}
        added = [c.spoken for c in comps if c.spoken not in old]
        removed = sorted(old - new)
        text = self.ctx.text.phrase(len(comps), "Schalter")
        if not added and not removed:
            text += ", keine Änderung."
        else:
            if added:
                text += ", neu: {}".format(", ".join(added))
            if removed:
                text += ", weg: {}".format(", ".join(removed))
            text += "."
        self.ctx.speech.say(text)

    def help_text(self):
        return "Schalter: liste schalter [an|aus], schalter suchen"
