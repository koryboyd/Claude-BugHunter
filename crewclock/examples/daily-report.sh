#!/usr/bin/env bash
# Mail yesterday's start times. Run from cron, e.g. 30 8 * * 1-6
set -euo pipefail
CONFIG=${CONFIG:-/opt/crewclock/config.yaml}
TO=${TO:-you@example.com}
OUT=$(mktemp /tmp/crewclock-XXXX.txt)
crewclock -c "$CONFIG" report yesterday > "$OUT"
crewclock -c "$CONFIG" range --days 7 >> "$OUT"
mail -s "Crew start times $(date -d yesterday +%F)" "$TO" < "$OUT"
rm -f "$OUT"
