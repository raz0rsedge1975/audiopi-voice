"""Skill: Neustart – des Programms (Dienst) oder des ganzen Systems.
Beides nur nach Sicherheitsrückfrage ("ja neustarten").

Befehle: "programm neu starten"   Dienst neu (Fehlercode -> systemd startet
                                  ihn nach 10 s neu; kein sudo nötig)
         "system neu starten"     Raspberry Pi neu (hilft bei fragmentiertem
                                  RAM, hängenden Treibern)

Für "system neu starten" legt tools/install-service.sh eine eng begrenzte
sudo-Regel an (/etc/sudoers.d/audiopi-voice: nur /sbin/reboot).
"""
import subprocess


class RebootPermission:
    """Darf der Dienst-Benutzer ohne Passwort neu starten?"""

    COMMAND = "/sbin/reboot"

    def allowed(self):
        try:
            return subprocess.run(
                ["sudo", "-n", "-l", self.COMMAND],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def reboot(self):
        return subprocess.run(["sudo", "-n", self.COMMAND],
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0


class RestartSkill(Skill):
    name = "restart"
    title = "Neustart"
    GROUP = "neustart"
    ACCEPT = "ja neustarten"

    def setup(self):
        self.permission = RebootPermission()

    def _cancelled(self):
        self.ctx.speech.say("Abgebrochen. Kein Neustart.")

    # --- Programm ------------------------------------------------------
    def program(self):
        note = "" if self.ctx.is_service() else \
            "Ich laufe nicht als Dienst und starte danach nicht von selbst. "
        self.ctx.confirm("{}Soll ich das Programm neu starten? Zum "
                         "Neustarten sag: {}.".format(note, self.ACCEPT),
                         self.ACCEPT, self._restart_program, self._cancelled)

    def _restart_program(self):
        print("  Neustart des Programms angefordert")
        if self.ctx.is_service():
            self.ctx.speech.say("Ich starte neu, bis gleich.")
            self.ctx.exit_program(3)
        else:
            self.ctx.speech.say("Ich beende mich.")
            self.ctx.exit_program(0)

    # --- System --------------------------------------------------------
    def system(self):
        if not self.permission.allowed():
            print("  Neustart verweigert: keine sudo-Regel für {}".format(
                RebootPermission.COMMAND))
            self.ctx.speech.say("Neustart des Systems ist nicht erlaubt. "
                                "Bitte install-service.sh erneut "
                                "ausführen.")
            return
        self.ctx.confirm("Soll ich das ganze System neu starten? Zum "
                         "Neustarten sag: {}.".format(self.ACCEPT),
                         self.ACCEPT, self._reboot, self._cancelled)

    def _reboot(self):
        print("  Neustart des Systems")
        self.ctx.speech.say("Ich starte das System neu, bis gleich.")
        if not self.permission.reboot():
            self.ctx.speech.say("Neustart des Systems ist fehlgeschlagen.")

    def register(self, dispatcher):
        dispatcher.add_grammar([self.ACCEPT])
        g = self.GROUP
        dispatcher.register("programm neu starten", self.program,
                            listed=False, group=g)
        dispatcher.register("system neu starten", self.system, listed=False,
                            group=g)
        dispatcher.describe_group(g, "programm neu starten, system neu "
                                     "starten")

    def help_text(self):
        return "Neustart: programm neu starten, system neu starten"
