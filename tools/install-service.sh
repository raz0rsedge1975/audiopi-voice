#!/bin/sh
# Installiert audiopi-voice als systemd-Dienst und startet ihn sofort.
#
#   sudo ./tools/install-service.sh              installieren + starten
#   sudo ./tools/install-service.sh --uninstall  stoppen + entfernen
#
# Benutzer, Programmordner und Python-Pfad werden automatisch ermittelt.
set -e

SERVICE=audiopi-voice
UNIT="${UNIT_DIR:-/etc/systemd/system}/$SERVICE.service"
# Eng begrenzte sudo-Regel: der Dienst darf nur neu starten (Sprachbefehl
# "system neu starten"), sonst nichts
SUDOERS="${SUDOERS_DIR:-/etc/sudoers.d}/$SERVICE"
REBOOT=/sbin/reboot

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo ausführen: sudo $0 $*"
    exit 1
fi

if [ "$1" = "--uninstall" ]; then
    systemctl disable --now "$SERVICE" 2>/dev/null || true
    rm -f "$UNIT" "$SUDOERS"
    systemctl daemon-reload
    echo "Dienst $SERVICE entfernt."
    exit 0
fi

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
if [ ! -f "$APP_DIR/voice_commands.py" ]; then
    echo "voice_commands.py nicht gefunden in $APP_DIR"
    exit 1
fi

RUN_USER=${SUDO_USER:-$(stat -c %U "$APP_DIR")}
RUN_HOME=$(getent passwd "$RUN_USER" | cut -d: -f6)
PYTHON=$(command -v python3)

# Nur Gruppen eintragen, die es auf diesem System gibt
GROUPS=""
for g in audio spi gpio; do
    getent group "$g" >/dev/null && GROUPS="$GROUPS $g"
done
GROUPS=$(echo $GROUPS)

echo "Dienst:    $SERVICE"
echo "Benutzer:  $RUN_USER ($RUN_HOME)"
echo "Ordner:    $APP_DIR"
echo "Python:    $PYTHON"
echo "Gruppen:   ${GROUPS:-keine}"

cat > "$UNIT" <<EOF
[Unit]
Description=audiopi-voice Sprachassistent
Wants=network-online.target
After=network-online.target sound.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$APP_DIR
Environment=HOME=$RUN_HOME
Environment=PYTHONUNBUFFERED=1
ExecStart=$PYTHON -u $APP_DIR/voice_commands.py
SupplementaryGroups=$GROUPS
# Absturz -> Neustart; ein normales "stop" bleibt gestoppt
Restart=on-failure
RestartSec=10
# Keine Ausgaben ins Journal/Syslog (microSD schonen); mit "debug": true
# in config.json schreibt das Programm direkt auf die Terminals des Benutzers
StandardOutput=null
StandardError=null
# Sauber beenden (mpv, LEDs, Piper) wie mit Strg+C
KillSignal=SIGINT
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
EOF

# sudo-Regel nur für den Neustart; vor dem Aktivieren mit visudo prüfen
TMP_SUDO=$(mktemp)
echo "$RUN_USER ALL=(root) NOPASSWD: $REBOOT" > "$TMP_SUDO"
if command -v visudo >/dev/null && visudo -cf "$TMP_SUDO" >/dev/null; then
    install -m 0440 "$TMP_SUDO" "$SUDOERS"
    echo "sudo-Regel: $RUN_USER darf $REBOOT ($SUDOERS)"
else
    echo "!! sudo-Regel nicht geprüft/angelegt – 'system neu starten' geht nicht"
fi
rm -f "$TMP_SUDO"

systemctl daemon-reload
systemctl enable --now "$SERVICE"
sleep 2
systemctl --no-pager --lines=5 status "$SERVICE" || true

cat <<EOF

Installiert und gestartet. Bedienung:
  sudo systemctl stop|start|restart|status $SERVICE
  Ausgaben: in config.json "debug": true, dann restart -> erscheinen
            auf deinem Terminal (tty/SSH), sobald du angemeldet bist
  sudo systemctl disable $SERVICE     # Autostart aus (zusammen mit stop)
  sudo $APP_DIR/tools/install-service.sh --uninstall   # ganz entfernen
EOF
