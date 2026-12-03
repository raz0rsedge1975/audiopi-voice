#!/bin/bash
# Konfiguration aus backup/ wiederherstellen.
#
#   ./tools/config-restore.sh                        Sicherungen auflisten
#   ./tools/config-restore.sh switch_locks.json      neueste gültige zurück
#   ./tools/config-restore.sh switch_locks.json 2026-12-03_175712
#
# Vor dem Zurückholen wird die aktuelle Fassung gesichert (backup/
# name.JJJJ-MM-TT_HHMMSS), damit auch das Zurückholen rückgängig geht.
# Danach: sudo systemctl restart audiopi-voice
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_DIR="$APP_DIR/backup"

valid_json() { python3 -c 'import json,sys; json.load(open(sys.argv[1], encoding="utf-8"))' "$1" 2>/dev/null; }

if [ ! -d "$BACKUP_DIR" ]; then
    echo "Keine Sicherungen in $BACKUP_DIR"
    exit 1
fi

if [ $# -eq 0 ]; then
    echo "Sicherungen in $BACKUP_DIR:"
    for name in $(ls "$BACKUP_DIR" | grep -v '\.part$' | sed -E 's/\.[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{4,6}(-[0-9]+)?$//' | sort -u); do
        echo "  $name"
        for f in $(ls -r "$BACKUP_DIR"/"$name".* 2>/dev/null | grep -v '\.part$'); do
            stamp="${f##*.}"
            if valid_json "$f"; then state="ok"; else state="UNGÜLTIG"; fi
            printf "    %-20s %6s Bytes  %s\n" "$stamp" "$(stat -c %s "$f")" "$state"
        done
    done
    exit 0
fi

name="$(basename "$1")"
target="$APP_DIR/$name"
if [ $# -ge 2 ]; then
    source="$BACKUP_DIR/$name.$2"
    [ -f "$source" ] || { echo "Sicherung $source nicht gefunden"; exit 1; }
    valid_json "$source" || { echo "Sicherung $source ist kein gültiges JSON"; exit 1; }
else
    source=""
    for f in $(ls -r "$BACKUP_DIR"/"$name".* 2>/dev/null | grep -v '\.part$'); do
        if valid_json "$f"; then source="$f"; break; fi
    done
    [ -n "$source" ] || { echo "Keine gültige Sicherung von $name"; exit 1; }
fi

if [ -f "$target" ]; then
    if cmp -s "$source" "$target"; then
        echo "$name ist bereits identisch mit $(basename "$source")"
        exit 0
    fi
    keep="$BACKUP_DIR/$name.$(date +%Y-%m-%d_%H%M%S)"
    cp -p "$target" "$keep"
    echo "Aktuelle Fassung gesichert: $(basename "$keep")"
fi
cp "$source" "$target.part" && mv "$target.part" "$target"
echo "Wiederhergestellt: $name <- $(basename "$source")"
echo "Neu starten: sudo systemctl restart audiopi-voice"
