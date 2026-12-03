#!/bin/bash
# Schreibzugriffe auf die microSD verringern – jeder Schritt einzeln
# abgefragt, alles rückgängig zu machen. Für wenig RAM (Pi Zero 2 W,
# ~500 MB): alles im RAM ist fest begrenzt und belegt nur, was gerade
# wirklich darin liegt.
#
#   sudo ./tools/sd-protect.sh            Schritte einzeln abfragen
#   sudo ./tools/sd-protect.sh --status   aktuellen Zustand zeigen
#   sudo ./tools/sd-protect.sh --undo     alles rückgängig machen
#   ... --dry-run                         nur anzeigen, nichts ändern
#
# Schritte:
#   1 journald nur im RAM (max. 16 MB)       – Logs gehen beim Neustart verloren
#   2 rsyslog aus (größter Schreiber)         – Logs nur noch per journalctl
#   3 apt-daily/-upgrade und man-db aus       – Updates nur noch von Hand
#   4 /tmp im RAM (max. 32 MB)                – auch Piper-Zwischendateien
#   5 / mit noatime,commit=60                 – bis 60 s Datenverlust bei
#                                               Stromausfall möglich
# Nach Schritt 4 oder 5 ist ein Neustart nötig.
set -uo pipefail

ROOT="${ROOT:-}"                         # nur für Tests: anderes Wurzelverz.
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
JOURNALD_DIR="$ROOT/etc/systemd/journald.conf.d"
JOURNALD_FILE="$JOURNALD_DIR/90-audiopi-volatile.conf"
FSTAB="$ROOT/etc/fstab"
FSTAB_BAK="$ROOT/etc/fstab.audiopi-bak"
TIMERS="apt-daily.timer apt-daily-upgrade.timer man-db.timer"
TMP_LINE="tmpfs /tmp tmpfs defaults,noatime,nosuid,nodev,size=32M,mode=1777 0 0 # audiopi-sd-protect"
DRY=0
MODE="ask"

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY=1 ;;
        --status) MODE="status" ;;
        --undo) MODE="undo" ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        *) echo "Unbekannte Option: $arg"; exit 1 ;;
    esac
done

if [ "$DRY" -eq 0 ] && [ -z "$ROOT" ] && [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo starten (oder --dry-run)."
    exit 1
fi

run() {                                  # Befehl ausführen oder zeigen
    if [ "$DRY" -eq 1 ]; then echo "  [dry-run] $*"; else "$@"; fi
}

ask() {                                  # ask "Frage" -> 0 = ja
    local answer
    if [ -n "${ANSWERS:-}" ]; then       # nur für Tests: Antworten vorgeben
        answer="${ANSWERS:0:1}"; ANSWERS="${ANSWERS:1}"
        echo "$1 [j/N] $answer"
    else
        read -r -p "$1 [j/N] " answer </dev/tty
    fi
    [[ "$answer" =~ ^[jJyY] ]]
}

# --- Zustand ---------------------------------------------------------
journald_on() { [ -f "$JOURNALD_FILE" ]; }
rsyslog_off() { ! $SYSTEMCTL is-enabled rsyslog >/dev/null 2>&1; }
timers_off() {
    local t
    for t in $TIMERS; do
        $SYSTEMCTL is-enabled "$t" >/dev/null 2>&1 && return 1
    done
    return 0
}
tmp_on() { grep -q "audiopi-sd-protect" "$FSTAB" 2>/dev/null && grep -q "^tmpfs /tmp " "$FSTAB"; }
root_opts() { awk '$2 == "/" && $1 !~ /^#/ {print $4}' "$FSTAB" 2>/dev/null; }
root_on() { root_opts | grep -q "commit=60"; }

show() {   # show "Text" bedingung
    if "$2"; then printf "  [x] %s\n" "$1"; else printf "  [ ] %s\n" "$1"; fi
}

status() {
    echo "SD-Schutz (x = aktiv):"
    show "1 journald nur im RAM (16 MB)" journald_on
    show "2 rsyslog aus" rsyslog_off
    show "3 apt-daily/-upgrade, man-db aus" timers_off
    show "4 /tmp im RAM (32 MB)" tmp_on
    show "5 / mit noatime,commit=60  (aktuell: $(root_opts))" root_on
    awk '/mmcblk0 /{printf "  Geschrieben seit Boot: %.0f MB\n", $10*512/1048576}' \
        /proc/diskstats 2>/dev/null
    free -m | awk '/^Mem:/{printf "  RAM: %s MB gesamt, %s MB verfügbar\n", $2, $7}'
}

backup_fstab() {
    [ -f "$FSTAB_BAK" ] || run cp -p "$FSTAB" "$FSTAB_BAK"
}

check_fstab() {   # neue fstab prüfen, sonst Sicherung zurück
    [ "$DRY" -eq 1 ] && return 0
    if command -v findmnt >/dev/null && [ -z "$ROOT" ]; then
        if ! findmnt --verify --tab-file "$FSTAB" >/dev/null 2>&1; then
            echo "  !! fstab fehlerhaft – stelle Sicherung wieder her"
            cp -p "$FSTAB_BAK" "$FSTAB"
            return 1
        fi
    fi
    return 0
}

# --- Schritte: an ----------------------------------------------------
do_journald() {
    run mkdir -p "$JOURNALD_DIR"
    if [ "$DRY" -eq 1 ]; then
        echo "  [dry-run] schreibe $JOURNALD_FILE"
    else
        printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=16M\n' > "$JOURNALD_FILE"
    fi
    run $SYSTEMCTL restart systemd-journald
}

do_rsyslog() {
    run $SYSTEMCTL disable --now rsyslog
}

do_timers() {
    run $SYSTEMCTL disable --now $TIMERS
}

do_tmp() {
    backup_fstab
    if [ "$DRY" -eq 1 ]; then
        echo "  [dry-run] fstab: $TMP_LINE"
    else
        echo "$TMP_LINE" >> "$FSTAB"
        check_fstab
    fi
}

do_root() {
    backup_fstab
    if [ "$DRY" -eq 1 ]; then
        echo "  [dry-run] fstab: / bekommt noatime,commit=60"
        return
    fi
    awk 'BEGIN{OFS="\t"}
         $2 == "/" && $1 !~ /^#/ {
             n = split($4, o, ","); s = ""
             for (i = 1; i <= n; i++)
                 if (o[i] != "relatime" && o[i] != "atime" && o[i] != "noatime" && o[i] !~ /^commit=/)
                     s = s (s ? "," : "") o[i]
             $4 = s (s ? "," : "") "noatime,commit=60"
         } {print}' "$FSTAB" > "$FSTAB.part" && mv "$FSTAB.part" "$FSTAB"
    check_fstab
}

# --- Schritte: rückgängig --------------------------------------------
undo_all() {
    if journald_on; then
        run rm -f "$JOURNALD_FILE"
        run $SYSTEMCTL restart systemd-journald
        echo "  1 journald wieder wie vorher"
    fi
    if rsyslog_off; then
        run $SYSTEMCTL enable --now rsyslog
        echo "  2 rsyslog wieder an"
    fi
    if timers_off; then
        run $SYSTEMCTL enable --now $TIMERS
        echo "  3 apt-daily/-upgrade, man-db wieder an"
    fi
    if [ -f "$FSTAB_BAK" ]; then
        run cp -p "$FSTAB_BAK" "$FSTAB"
        run rm -f "$FSTAB_BAK"
        echo "  4/5 fstab aus Sicherung wiederhergestellt (Neustart nötig)"
    fi
}

# --- Ablauf ----------------------------------------------------------
case "$MODE" in
    status) status; exit 0 ;;
    undo) echo "Mache SD-Schutz rückgängig ..."; undo_all; status; exit 0 ;;
esac

status
echo
reboot_needed=0
step() {   # step "Frage" aktiv-prüfung aktion [neustart]
    if "$2"; then
        echo "  ($1 – schon aktiv)"
        return
    fi
    if ask "$1?"; then
        "$3"
        [ "${4:-0}" -eq 1 ] && reboot_needed=1
    fi
}
step "1 journald nur im RAM (max. 16 MB, Logs weg nach Neustart)" journald_on do_journald
step "2 rsyslog aus (Logs nur noch per journalctl)" rsyslog_off do_rsyslog
step "3 apt-daily/-upgrade und man-db aus (Updates von Hand)" timers_off do_timers
step "4 /tmp im RAM (max. 32 MB)" tmp_on do_tmp 1
step "5 / mit noatime,commit=60 (bis 60 s Verlust bei Stromausfall)" root_on do_root 1
echo
status
[ "$reboot_needed" -eq 1 ] && echo "Neustart nötig: sudo reboot"
if rsyslog_off && ! journald_on; then
    echo "Hinweis: rsyslog ist aus, journald schreibt aber evtl. auf die Karte –"
    echo "         Schritt 1 empfohlen."
fi
exit 0
