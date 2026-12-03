"""Skill: schaltbare Shelly-Komponenten (Gen2/Gen3/Pro) – auflisten und
schalten, immer mit Sicherheitsrückfrage.

Befehle:
  "liste schalter" / "schalter listen"        alle, mit Zustand
  "liste schalter an|ein", "liste schalter aus" nur diese
  "schalter suchen" / "schalter aktualisieren" Netz neu durchsuchen
  "<name> an|ein|einschalten"                  einschalten
  "<name> aus|ausschalten"                     ausschalten
  "<name> umschalten"                          Gegenteil
  "<name> status"                              nur Zustand ansagen
  "<name> leistung"                            aktuelle Leistung (Watt)
  "<name> verbrauch"                           Verbrauch heute (kWh)
  (leistung/verbrauch nur bei Schaltern mit Strommessung, z. B. 1PM)

Schalten: Zustand live lesen und ansagen, Rückfrage ("Zum Einschalten
sag: ja einschalten"), nur die exakte Antwort schaltet; danach Zustand
erneut lesen und ansagen. "nein", "abbrechen", anderes oder 8 s Stille
bricht ab.

Zuordnung über Shelly-ID + Komponente (z. B. shelly1minig3-a8032ab12345/
switch:0) – Umbenennen in der App ändert nur den Sprechnamen.
Sprechname: Name der Komponente > Gerätename > "schalter N".

skills.json (optional):
    "switches": {
        "cache": "switches_cache.json",
        "timeout": 5,             # s für Abfragen
        "refresh": 600,           # s, Namen im Hintergrund abgleichen (0=aus)
        "confirm_timeout": 8,     # s für die Bestätigung
        "locks": "switch_locks.json"
    }

Sperrliste switch_locks.json (nicht im Repository): wird automatisch mit
allen gefundenen Schaltern gefüllt (mode "switchable"); pro Schalter
änderbar auf "on_only" (nur einschalten), "off_only" (nur ausschalten)
oder "blocked" (gar nicht). Unbekannter Wert = blocked; kaputte Datei =
Schalten deaktiviert (wird dann nie überschrieben).
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests


class ShellyRpc:
    """Minimaler RPC-Zugriff auf ein Gen2+-Shelly."""

    METHOD = {"switch": "Switch", "light": "Light"}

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

    def status(self, kind, number):
        """Status einer Komponente (output, errors, ...)."""
        return self.call("{}.GetStatus".format(self.METHOD[kind]),
                         {"id": number})

    def config(self, kind, number):
        """Konfiguration einer Komponente (auto_off, auto_on, ...)."""
        return self.call("{}.GetConfig".format(self.METHOD[kind]),
                         {"id": number})

    def output(self, kind, number):
        """Zustand einer Komponente: True/False/None (unbekannt)."""
        return self.status(kind, number).get("output")

    def set_output(self, kind, number, on):
        self.call("{}.Set".format(self.METHOD[kind]),
                  {"id": number, "on": bool(on)})


class SwitchComponent:
    """Eine schaltbare Komponente, z. B. switch:0 eines Mini 1PM G3."""

    KINDS = ("switch", "light")

    def __init__(self, device_id, host, device_name, model, key, name,
                 state=None, spoken=None, metering=False, energy=None):
        self.device_id, self.host = device_id, host
        self.device_name, self.model = device_name, model
        self.key, self.name, self.state = key, name, state
        self.spoken = spoken
        self.metering = metering         # misst Leistung (apower)
        self.energy = energy             # Zählerstand Wh (letzte Abfrage)

    @property
    def uid(self):
        """Feste Kennung: Shelly-ID + Komponente (ändert sich nie)."""
        return "{}/{}".format(self.device_id, self.key)

    @property
    def kind(self):
        return self.key.split(":")[0]

    @property
    def number(self):
        return int(self.key.split(":")[1])

    def rpc(self, timeout=5):
        return ShellyRpc(self.host, timeout)

    def to_dict(self):
        return {"device_id": self.device_id, "host": self.host,
                "device_name": self.device_name, "model": self.model,
                "key": self.key, "name": self.name, "spoken": self.spoken,
                "metering": self.metering}

    @classmethod
    def from_dict(cls, d):
        return cls(d["device_id"], d["host"], d.get("device_name"),
                   d.get("model", "?"), d["key"], d.get("name"),
                   spoken=d.get("spoken"),
                   metering=bool(d.get("metering")))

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
            st = status.get(key) or {}
            comps.append(SwitchComponent(
                shelly["id"], shelly["host"], device, shelly["model"], key,
                (config[key] or {}).get("name"), st.get("output"),
                metering="apower" in st,
                energy=(st.get("aenergy") or {}).get("total")))
        return comps

    def collect(self, shellys):
        """(komponenten, nicht abfragbare Shellys)."""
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
        have = {c.uid for c in comps}
        names = {c.spoken for c in comps}
        kept = [c for c in previous
                if (c.host in hosts or c.device_id in ids)
                and c.uid not in have and c.spoken not in names]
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
                    base = "{} {}".format(
                        base, self.text.number_word(c.number + 1))
            if not base:
                counter += 1
                base = "schalter {}".format(counter)
            spoken, n = base, 2
            while spoken in used:                 # doppelte Namen
                spoken = "{} {}".format(base, self.text.number_word(n))
                n += 1
            used.add(spoken)
            c.spoken = spoken


class SwitchChanges:
    """Unterschied zweier Schalterlisten über die feste Kennung (uid):
    neu, weg, umbenannt."""

    def __init__(self, old, new):
        old_by, new_by = {c.uid: c for c in old}, {c.uid: c for c in new}
        self.added = [c.spoken for u, c in new_by.items() if u not in old_by]
        self.removed = [c.spoken for u, c in old_by.items()
                        if u not in new_by]
        self.renamed = [(old_by[u].spoken, c.spoken)
                        for u, c in new_by.items()
                        if u in old_by and old_by[u].spoken != c.spoken]
        self.hosts = [(c.spoken, old_by[u].host, c.host)
                      for u, c in new_by.items()
                      if u in old_by and old_by[u].host != c.host]

    @property
    def names_changed(self):
        return bool(self.added or self.removed or self.renamed)

    def __bool__(self):
        return self.names_changed or bool(self.hosts)

    def text(self):
        parts = []
        if self.added:
            parts.append("neu: {}".format(", ".join(self.added)))
        if self.removed:
            parts.append("weg: {}".format(", ".join(self.removed)))
        for old, new in self.renamed:
            parts.append("umbenannt: {} zu {}".format(old, new))
        return ", ".join(parts)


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
        """{uid: True/False/"offline"/None}; None = Zustand unbekannt,
        "offline" = Shelly nicht erreichbar."""
        hosts = sorted({c.host for c in comps})
        with ThreadPoolExecutor(max_workers=8) as pool:
            status = dict(zip(hosts, pool.map(self._status, hosts)))
        result = {}
        for c in comps:
            answer = status.get(c.host)
            result[c.uid] = "offline" if answer is None \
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


class SwitchLocks:
    """Sperrliste switch_locks.json: welcher Schalter per Sprache in welche
    Richtung geschaltet werden darf. Schlüssel = feste uid.

    Fehlt die Datei, wird sie angelegt; neue Schalter kommen als
    "switchable" dazu, Namen werden nachgeführt, verschwundene markiert.
    Ist die Datei kaputt, wird sie nie überschrieben und Schalten ist
    gesperrt (im Zweifel blockieren, nicht freigeben)."""

    MODES = ("switchable", "on_only", "off_only", "blocked")
    LABEL = {"on_only": "nur einschalten", "off_only": "nur ausschalten",
             "blocked": "gesperrt"}
    NOTE = "mode: switchable | on_only | off_only | blocked"

    def __init__(self, path, backup=None):
        self.path, self.backup = path, backup
        self.data, self.error, self.mtime = None, None, None

    def _mtime(self):
        try:
            return os.stat(self.path).st_mtime
        except OSError:
            return None

    def load(self):
        """Datei (neu) lesen, wenn sie sich geändert hat. True = gültig."""
        mtime = self._mtime()
        if mtime is None:
            self.data, self.error, self.mtime = None, None, None
            return False
        if mtime == self.mtime:
            return self.error is None and self.data is not None
        self.mtime = mtime
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data.get("switches", {}), dict):
                raise ValueError('"switches" ist kein Objekt')
            self.data, self.error = data, None
            for uid, entry in data.get("switches", {}).items():
                mode = (entry or {}).get("mode", "switchable")
                if mode not in self.MODES:
                    print('  !! switch_locks.json: unbekannter mode "{}" '
                          "bei {} – wird wie blocked behandelt".format(
                              mode, uid))
            return True
        except (OSError, ValueError, AttributeError) as e:
            self.data, self.error = None, str(e)
            print("  !! switch_locks.json fehlerhaft ({}) – Schalten "
                  "deaktiviert".format(e))
            return False

    @property
    def broken(self):
        self.load()
        return self.error is not None

    def mode(self, comp):
        """switchable/on_only/off_only/blocked; None = Datei kaputt."""
        if self.broken:
            return None
        entry = ((self.data or {}).get("switches") or {}).get(comp.uid) or {}
        mode = entry.get("mode", "switchable")
        return mode if mode in self.MODES else "blocked"

    def allowed(self, comp, target):
        mode = self.mode(comp)
        if mode is None or mode == "blocked":
            return False
        if mode == "on_only":
            return bool(target)
        if mode == "off_only":
            return not target
        return True

    def sync(self, comps):
        """Datei mit der Schalterliste abgleichen (nur Hauptthread)."""
        exists = self._mtime() is not None
        if exists and not self.load():
            return                       # kaputt: nicht anfassen
        data = self.data or {"_note": self.NOTE, "switches": {}}
        switches = data.setdefault("switches", {})
        present = {c.uid for c in comps}
        added = renamed = missing = 0
        for c in comps:
            entry = switches.get(c.uid)
            if entry is None:
                switches[c.uid] = {"name": c.spoken, "mode": "switchable"}
                added += 1
                continue
            if entry.get("name") != c.spoken:
                entry["name"] = c.spoken
                renamed += 1
            if entry.pop("missing", None):
                renamed += 1             # wieder da
        for uid, entry in switches.items():
            if uid not in present and not entry.get("missing"):
                entry["missing"] = True
                missing += 1
        if exists and not (added or renamed or missing):
            self._summary(switches)
            return
        if exists and self.backup:
            self.backup.snapshot(self.path)          # vorige Fassung
        tmp = self.path + ".part"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except OSError as e:
            print("  !! switch_locks.json nicht schreibbar: {}".format(e))
            return
        self.data, self.error, self.mtime = data, None, self._mtime()
        if exists:
            print("  switch_locks.json ergänzt: {} neu, {} geändert, {} "
                  "fehlen".format(added, renamed, missing))
        else:
            print("  switch_locks.json angelegt ({} Schalter)".format(
                len(switches)))

    def _summary(self, switches):
        counts = {}
        for entry in switches.values():
            mode = (entry or {}).get("mode", "switchable")
            counts[mode] = counts.get(mode, 0) + 1
        print("  switch_locks.json: {} Schalter{}".format(
            len(switches), "".join(", {} {}".format(n, self.LABEL[m])
                                   for m, n in sorted(counts.items())
                                   if m in self.LABEL)))


class SwitchReading:
    """Ergebnis einer Abfrage: erreichbar, Zustand, Fehler des Shelly."""

    ERRORS = {"overtemp": "Übertemperatur", "overpower": "Überlast",
              "overvoltage": "Überspannung", "undervoltage": "Unterspannung",
              "overcurrent": "Überstrom"}

    def __init__(self, reachable, output=None, errors=()):
        self.reachable, self.output = reachable, output
        self.errors = [self.ERRORS.get(e, e) for e in errors or ()]

    @classmethod
    def from_status(cls, status):
        return cls(True, status.get("output"), status.get("errors"))


class EnergyMeter:
    """Leistung live und Verbrauch "heute": Der Shelly zählt nur die
    Gesamtenergie seit seinem Start (aenergy.total, Wh). Der erste
    Zählerstand eines Tages wird je Schalter gemerkt (Hintergrund-Abgleich
    alle paar Minuten, also kurz nach Mitternacht); "heute" ist die
    Differenz dazu. Springt der Zähler zurück (Shelly neu gestartet), wird
    ab 0 weitergezählt."""

    def __init__(self, cache, skill_name, timeout=5):
        self.cache, self.skill_name, self.timeout = cache, skill_name, timeout
        self.bases = (cache.get(skill_name, "energy_base") if cache
                      else None) or {}

    @staticmethod
    def today():
        return time.strftime("%Y-%m-%d")

    def note(self, comps):
        """Zählerstände aus einer Abfrage merken (Hauptthread)."""
        changed = False
        for c in comps:
            if not c.metering or c.energy is None:
                continue
            base = self.bases.get(c.uid)
            if base is None or base.get("day") != self.today():
                self.bases[c.uid] = {"day": self.today(), "wh": c.energy,
                                     "since": time.time()}
                changed = True
            elif c.energy < base.get("wh", 0):
                base.update(wh=0.0)              # Shelly neu gestartet
                changed = True
        if changed and self.cache:
            self.cache.set(self.skill_name, "energy_base", self.bases)

    def read(self, comp):
        """(watt, zählerstand_wh) live; Ausnahme bei Fehler."""
        status = comp.rpc(self.timeout).status(comp.kind, comp.number)
        return status.get("apower"), (status.get("aenergy") or {}).get(
            "total")

    def used_today(self, comp, total):
        """(wh, seit_zeitpunkt) oder (None, None)."""
        if total is None:
            return None, None
        comp.energy = total
        self.note([comp])
        base = self.bases.get(comp.uid) or {}
        return max(0.0, total - base.get("wh", total)), base.get("since")


class SwitchControl:
    """Ein Schaltvorgang: Sperrliste prüfen, Zustand lesen und ansagen,
    Sicherheitsrückfrage, schalten, Zustand prüfen und ansagen – mit allen
    Randfällen (nicht erreichbar, unbekannt, Fehler, inzwischen geändert,
    langsames Relais, Zeitschaltung, kein Netz)."""

    VERB = {True: "einschalten", False: "ausschalten"}
    NOUN = {True: "Einschalten", False: "Ausschalten"}
    WORD = {True: "an", False: "aus"}
    SETTLE = 0.5                     # s bis zur ersten Kontrolle
    RECHECK = 1.5                    # s bis zur zweiten Kontrolle

    def __init__(self, skill, locks, timeout=5, confirm_timeout=8.0):
        self.skill, self.ctx, self.locks = skill, skill.ctx, locks
        self.timeout, self.confirm_timeout = timeout, confirm_timeout

    def _say(self, text):
        self.ctx.speech.say(text[:1].upper() + text[1:])

    # --- Lesen ---------------------------------------------------------
    def _query(self, comp):
        try:
            return SwitchReading.from_status(
                comp.rpc(self.timeout).status(comp.kind, comp.number))
        except (requests.RequestException, ValueError):
            return SwitchReading(False)

    def read(self, uid, rescan=True):
        """(komponente, SwitchReading). Antwortet der Shelly nicht, wird
        (rescan=True, Netz vorhanden) einmal das Netz durchsucht – neue IP
        per DHCP? – und mit der neuen Adresse erneut gefragt."""
        comp = self.skill.find(uid)
        if comp is None:
            return None, SwitchReading(False)
        reading = self._query(comp)
        if reading.reachable or not rescan or not self.ctx.network_ok():
            return comp, reading
        print("  {} nicht erreichbar unter {} – suche neu".format(
            comp.spoken, comp.host))
        self.ctx.speech.say_wait()
        self.skill.rescan(announce=False)
        fresh = self.skill.find(uid)
        if fresh is None or fresh.host == comp.host:
            return fresh or comp, reading
        return fresh, self._query(fresh)

    def _unreachable(self, comp):
        if not self.ctx.network_ok():
            return "Kein Netzwerk, {} ist nicht erreichbar.".format(
                comp.spoken)
        return "{} ist nicht erreichbar.".format(comp.spoken)

    def _errors(self, comp, reading):
        return " Achtung, {} meldet {}.".format(
            comp.spoken, " und ".join(reading.errors)) \
            if reading.errors else ""

    def _timer(self, comp, target):
        """Hinweis auf eine Zeitschaltung im Shelly (auto_off/auto_on)."""
        try:
            cfg = comp.rpc(self.timeout).config(comp.kind, comp.number)
        except (requests.RequestException, ValueError):
            return ""
        key = "auto_off" if target else "auto_on"
        if not cfg.get(key):
            return ""
        delay = float(cfg.get(key + "_delay") or 0)
        if delay >= 3600 and delay % 3600 == 0:
            amount = self.ctx.text.phrase(delay / 3600, "Stunde", "dat")
        elif delay >= 60:
            amount = self.ctx.text.phrase(round(delay / 60), "Minute", "dat")
        else:
            amount = self.ctx.text.phrase(delay, "Sekunde", "dat")
        return " und schaltet nach {} automatisch {}".format(
            amount, "aus" if target else "wieder ein")

    # --- Befehle -------------------------------------------------------
    def status(self, uid):
        comp, reading = self.read(uid)
        if comp is None:
            self._say("Dieser Schalter ist nicht mehr vorhanden.")
        elif not reading.reachable:
            self._say(self._unreachable(comp))
        elif reading.output is None:
            self._say("Zustand von {} ist unbekannt.{}".format(
                comp.spoken, self._errors(comp, reading)))
        else:
            self._say("{} ist {}.{}".format(
                comp.spoken, self.WORD[reading.output],
                self._errors(comp, reading)))

    def _denied(self, comp, target):
        mode = self.locks.mode(comp)
        if mode is None:
            return "Sperrliste fehlerhaft, Schalten ist deaktiviert."
        if mode == "blocked":
            return "{} darf per Sprache nicht geschaltet werden.".format(
                comp.spoken)
        return "{} darf per Sprache nicht {}.".format(
            comp.spoken, "eingeschaltet werden" if target
            else "ausgeschaltet werden")

    def request(self, uid, target):
        """target: True = ein, False = aus, None = umschalten."""
        comp = self.skill.find(uid)
        if comp is None:
            self._say("Dieser Schalter ist nicht mehr vorhanden.")
            return
        if self.locks.broken:
            self._say("Sperrliste fehlerhaft, Schalten ist deaktiviert.")
            return
        comp, reading = self.read(uid)
        if not reading.reachable:
            self._say(self._unreachable(comp))
            return
        if reading.output is None:
            self._say("Zustand von {} ist unbekannt, ich schalte nicht.{}"
                      .format(comp.spoken, self._errors(comp, reading)))
            return
        state = reading.output
        if target is None:
            target = not state
        if not self.locks.allowed(comp, target):
            self._say(self._denied(comp, target))
            return
        if state == target:
            self._say("{} ist bereits {}.{}".format(
                comp.spoken, self.WORD[state], self._errors(comp, reading)))
            return
        if reading.errors and target:
            self._say("{} kann wegen {} nicht eingeschaltet werden.".format(
                comp.spoken, " und ".join(reading.errors)))
            return
        verb = self.VERB[target]
        question = "{} ist {}.{} Zum {} sag: ja {}.".format(
            comp.spoken, self.WORD[state], self._errors(comp, reading),
            self.NOUN[target], verb)
        self.ctx.confirm(question[:1].upper() + question[1:], "ja " + verb,
                         lambda: self.switch(uid, target),
                         lambda: self.cancelled(uid, state),
                         self.confirm_timeout)

    def switch(self, uid, target):
        comp = self.skill.find(uid)
        if comp is None:
            self._say("Dieser Schalter ist nicht mehr vorhanden.")
            return
        if not self.locks.allowed(comp, target):      # Datei geändert?
            self._say(self._denied(comp, target))
            return
        comp, before = self.read(uid, rescan=False)
        if not before.reachable:
            self._say("{} ist nicht mehr erreichbar, nichts geschaltet."
                      .format(comp.spoken))
            return
        if before.output == target:
            self._say("{} ist inzwischen bereits {}.".format(
                comp.spoken, self.WORD[target]))
            return
        print("  schalte {} ({}) {}".format(comp.spoken, comp.uid,
                                            self.WORD[target]))
        sent = True
        try:
            comp.rpc(self.timeout).set_output(comp.kind, comp.number, target)
        except (requests.RequestException, ValueError) as e:
            sent = False
            print("  Schaltbefehl fehlgeschlagen: {}".format(e))
        time.sleep(self.SETTLE)
        comp, after = self.read(uid, rescan=False)
        if after.reachable and after.output != target:
            time.sleep(self.RECHECK)                  # langsames Relais
            comp, after = self.read(uid, rescan=False)
        errors = self._errors(comp, after)
        if not after.reachable:
            self._say("Geschaltet, aber der Zustand von {} ist unbekannt, "
                      "der Shelly antwortet nicht.".format(comp.spoken)
                      if sent else "Schalten fehlgeschlagen, {} ist nicht "
                      "erreichbar.".format(comp.spoken))
        elif after.output == target:
            self._say("{} ist jetzt {}{}.{}".format(
                comp.spoken, self.WORD[target], self._timer(comp, target),
                errors))
        elif after.output is None:
            self._say("Zustand von {} ist nach dem Schalten unbekannt.{}"
                      .format(comp.spoken, errors))
        else:
            self._say("Schalten fehlgeschlagen, {} ist weiterhin {}.{}"
                      .format(comp.spoken, self.WORD[after.output], errors))

    def sentences(self, comp):
        """Die häufigsten Sätze zu einem Schalter (zum Vorberechnen),
        genau so, wie sie später gesagt werden."""
        name = comp.spoken[:1].upper() + comp.spoken[1:]
        texts = []
        for state in (True, False):
            word, target = self.WORD[state], not state
            texts += [
                "{} ist {}.".format(name, word),
                "{} ist {}. Zum {} sag: ja {}.".format(
                    name, word, self.NOUN[target], self.VERB[target]),
                "{} ist jetzt {}.".format(name, word),
                "Abgebrochen. {} bleibt {}.".format(name, word),
            ]
        return texts

    def _midnight(self):
        t = time.localtime()
        return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0,
                            0, 0, -1))

    def power(self, uid):
        comp = self.skill.find(uid)
        if comp is None:
            self._say("Dieser Schalter ist nicht mehr vorhanden.")
            return
        try:
            watt, _ = self.skill.meter.read(comp)
        except (requests.RequestException, ValueError):
            self._say(self._unreachable(comp))
            return
        if watt is None:
            self._say("{} misst keine Leistung.".format(comp.spoken))
            return
        text = self.ctx.text.phrase(round(abs(watt)), "Watt")
        self._say("{}: {}{}.".format(comp.spoken, text,
                                     " Einspeisung" if watt < -1 else ""))

    def usage(self, uid):
        comp = self.skill.find(uid)
        if comp is None:
            self._say("Dieser Schalter ist nicht mehr vorhanden.")
            return
        try:
            _, total = self.skill.meter.read(comp)
        except (requests.RequestException, ValueError):
            self._say(self._unreachable(comp))
            return
        wh, since = self.skill.meter.used_today(comp, total)
        if wh is None:
            self._say("{} misst keinen Verbrauch.".format(comp.spoken))
            return
        if wh >= 1000:
            amount = self.ctx.text.phrase(wh / 1000.0, "Kilowattstunde",
                                          decimals=1)
        else:
            amount = self.ctx.text.phrase(round(wh), "Wattstunde")
        if since and since > self._midnight() + 15 * 60:
            t = time.localtime(since)
            when = "seit {}".format(self.ctx.text.clock(t.tm_hour, t.tm_min))
        else:
            when = "heute"
        self._say("{} {}: {}.".format(comp.spoken, when, amount))

    def cancelled(self, uid, state):
        comp = self.skill.find(uid)
        name = comp.spoken if comp else "der Schalter"
        self.ctx.speech.say("Abgebrochen. {} bleibt {}.".format(
            name[:1].upper() + name[1:], self.WORD[state]))


class SwitchSkill(Skill):
    name = "switches"
    title = "Schalter"
    devices = True                   # Liste direkt nach den Sensoren
    NONE = "Keine Schalter gefunden"
    FILTER_WORDS = {"an": True, "ein": True, "aus": False}
    ACTIONS = (("an", True), ("ein", True), ("einschalten", True),
               ("aus", False), ("ausschalten", False), ("umschalten", None))
    NOTICE_AFTER = 2.0               # s, danach Warte-Ansage
    GROUP = "schalter"
    DEVICE_GROUP = "schalter-geraete"

    def setup(self):
        cfg = self.config
        timeout = cfg.get("timeout", 5)
        self.inventory = SwitchInventory(self.ctx.text, timeout)
        self.cache = SwitchCache(self.ctx.path(
            cfg.get("cache", "switches_cache.json")))
        self.states = SwitchStates(cfg.get("state_timeout", 3))
        self.locks = SwitchLocks(self.ctx.path(
            cfg.get("locks", "switch_locks.json")), self.ctx.backup)
        self.control = SwitchControl(self, self.locks, timeout,
                                     float(cfg.get("confirm_timeout", 8)))
        self.refresh = float(cfg.get("refresh", 600))
        self.meter = EnergyMeter(self.ctx.cache, self.name, timeout)
        self.dispatcher = None
        self.lock = threading.Lock()
        self.busy = False
        self.update = None               # Ergebnis des Hintergrund-Abgleichs
        self.last_refresh = time.time()
        self.ctx.speech.preload([self.NONE, "Kein Schalter ist an.",
                                 "Kein Schalter ist aus."])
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
        if self.comps:
            self.locks.sync(self.comps)
        self.meter.note(self.comps)
        self._preload(self.comps)

    def _preload(self, comps):
        """Schalter-Sätze in Ruhephasen vorberechnen (erster Befehl ohne
        Rechenpause)."""
        texts = [t for c in comps for t in self.control.sentences(c)]
        if texts:
            self.ctx.speech.preload(texts, low=True)

    # --- Liste ---------------------------------------------------------
    def find(self, uid):
        with self.lock:
            for c in self.comps:
                if c.uid == uid:
                    return c
        return None

    def _missing_words(self, spoken):
        voc = self.ctx.vocabulary
        if not voc:
            return []
        return [w for w in spoken.split() if voc.adapt(w)[0] is None]

    def report(self):
        print("Shelly-Schalter{}:".format(
            " (aus Cache)" if self.from_cache else ""))
        for c in self.comps:
            line = "  {:<26} {} {:<3} ({}, {}) {}".format(
                c.spoken, "<-", c.state_text(), c.model, c.host, c.uid)
            if c.metering:
                line += "  [Messung]"
            mode = self.locks.mode(c)
            if mode is None:
                line += "  [Sperrliste fehlerhaft]"
            elif mode in SwitchLocks.LABEL:
                line += "  [{}]".format(SwitchLocks.LABEL[mode])
            bad = self._missing_words(c.spoken)
            if bad:
                line += "   !! Vosk kennt nicht: {}".format(", ".join(bad))
            print(line)
        for shelly in self.failed:
            print("  {:<16} {} – nicht abfragbar".format(
                shelly["host"], shelly.get("name") or shelly["id"]))
        if not self.comps:
            print("  keine schaltbaren Shellys gefunden")

    def _apply(self, comps, failed, generation=None, shellys=True):
        """Neue Liste übernehmen (nur im Hauptthread): Befehle tauschen,
        Cache speichern, Änderungen melden. Rückgabe: SwitchChanges."""
        comps = self.inventory.keep_offline(comps, failed, self.comps)
        changes = SwitchChanges(self.comps, comps)
        self.meter.note(comps)
        with self.lock:
            self.comps, self.failed = comps, failed
            self.from_cache = False
            if generation is not None:
                self.generation = generation
        if shellys:
            self.cache.save(comps)
        if changes:
            if changes.names_changed and self.dispatcher:
                self._register_devices(self.dispatcher)
                self.ctx.grammar_changed()
            for name, old, new in changes.hosts:
                print("  {}: neue Adresse {} -> {}".format(name, old, new))
            if changes.names_changed:
                print("  Schalter geändert: {}".format(changes.text()))
            self.report()
        if changes.names_changed and comps:
            self.locks.sync(comps)
            self._preload(comps)
        return changes

    def rescan(self, announce=True):
        """Netz neu durchsuchen und Liste übernehmen (Hauptthread)."""
        self.ctx.search_devices()
        generation, shellys = self.ctx.shellys()
        comps, failed = self.inventory.collect(shellys)
        return self._apply(comps, failed, generation, bool(shellys))

    # --- Befehle -------------------------------------------------------
    def register(self, dispatcher):
        self.dispatcher = dispatcher
        dispatcher.add_grammar(["ja einschalten", "ja ausschalten"])
        dispatcher.register_list("schalter", self.announce_list)
        for word, on in self.FILTER_WORDS.items():
            for phrase in ("liste schalter {}", "schalter listen {}"):
                dispatcher.register(phrase.format(word),
                                    lambda o=on: self.announce_filtered(o),
                                    listed=False, group=self.GROUP)
        for phrase in ("schalter suchen", "schalter aktualisieren"):
            dispatcher.register(phrase, self.search, listed=False,
                                group=self.GROUP)
        dispatcher.describe_group(
            self.GROUP, "liste schalter [an|aus], schalter suchen")
        self._register_devices(dispatcher)

    def _register_devices(self, dispatcher):
        """Schaltbefehle je Schalter; gebunden an die feste uid."""
        dispatcher.clear(self.DEVICE_GROUP)
        verbose, dispatcher.verbose = dispatcher.verbose, False
        skipped = []
        with self.lock:
            comps = list(self.comps)
        for c in comps:
            ok = False
            for word, target in self.ACTIONS:
                ok |= bool(dispatcher.register(
                    "{} {}".format(c.spoken, word),
                    lambda u=c.uid, t=target: self.control.request(u, t),
                    listed=False, group=self.DEVICE_GROUP))
            dispatcher.register("{} status".format(c.spoken),
                                lambda u=c.uid: self.control.status(u),
                                listed=False, group=self.DEVICE_GROUP)
            if c.metering:
                dispatcher.register("{} leistung".format(c.spoken),
                                    lambda u=c.uid: self.control.power(u),
                                    listed=False, group=self.DEVICE_GROUP)
                dispatcher.register("{} verbrauch".format(c.spoken),
                                    lambda u=c.uid: self.control.usage(u),
                                    listed=False, group=self.DEVICE_GROUP)
            if not ok:
                skipped.append(c.spoken)
        dispatcher.verbose = verbose
        dispatcher.describe_group(
            self.DEVICE_GROUP, "<schalter> an|aus|umschalten|status|"
            "leistung|verbrauch, "
            "z. B. {} an".format(comps[0].spoken if comps else "licht"))
        if skipped:
            print("  switches: nicht sprechbar (Wortschatz): {}".format(
                ", ".join(skipped)))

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
        items = ["{} {}".format(c.spoken, words.get(states.get(c.uid),
                                                    "unbekannt"))
                 for c in comps]
        self.ctx.speech.say("{}: {}.".format(
            self.ctx.text.phrase(len(comps), "Schalter"), ", ".join(items)))

    def announce_filtered(self, on):
        """Nur eingeschaltete (on=True) bzw. ausgeschaltete Schalter."""
        with self.lock:
            comps = list(self.comps)
        word = "an" if on else "aus"
        if not comps:
            self.ctx.speech.say(self.NONE)
            return
        states = self._fetch_states(comps)
        chosen = [c.spoken for c in comps if states.get(c.uid) is on]
        offline = sum(1 for c in comps if states.get(c.uid) == "offline")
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
        changes = self.rescan()
        with self.lock:
            count = len(self.comps)
        text = self.ctx.text.phrase(count, "Schalter")
        text += ", {}.".format(changes.text()) if changes.names_changed \
            else ", keine Änderung."
        self.ctx.speech.say(text)

    # --- Hintergrund ---------------------------------------------------
    def poll(self):
        """Hauptthread, im Ruhezustand: fertige Hintergrund-Ergebnisse
        übernehmen; nach einer Netzsuche oder alle `refresh` Sekunden die
        Shellys im Hintergrund neu abfragen (Namen, Adressen)."""
        update, self.update = self.update, None
        if update:
            self._apply(*update)
        generation, shellys = self.ctx.shellys()
        due = self.refresh > 0 and \
            time.time() - self.last_refresh >= self.refresh
        if self.busy or not shellys or \
                (generation == self.generation and not due):
            return
        self.busy, self.last_refresh = True, time.time()

        def worker():
            try:
                comps, failed = self.inventory.collect(shellys)
                self.update = (comps, failed, generation, True)
            finally:
                self.busy = False

        threading.Thread(target=worker, daemon=True).start()

    def help_text(self):
        return ("Schalter: <name> an, aus, umschalten, status, leistung "
                "oder verbrauch, liste schalter, schalter suchen")
