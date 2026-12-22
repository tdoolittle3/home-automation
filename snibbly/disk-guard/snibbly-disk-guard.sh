#!/bin/bash
# Disk guard for snibbly's root volume (models, vision frames, everything).
# Reports to the "Snibbly storage" Uptime Kuma push monitor on ladybird: up
# while healthy, an ACTIVE down carrying the reason otherwise, so the phone
# alert says what is wrong. Silence (hung timer, dead box) is the fallback.
# Same pattern as ladybird's stacks/net/disk-guard.sh.
# This script ALERTS ONLY - it never deletes anything. The vision worker has
# its own free-space floor (storage.min_free_gb) and pauses ingest below it.
#
# Added 2026-12-22: on 12-20 runaway vision frames filled the disk to 100%
# and nothing said so until a CI deploy failed two days later.
set -uo pipefail

CONF=/etc/snibbly-disk-guard/disk-guard.conf
[ -r "$CONF" ] && . "$CONF"

: "${ROOT:=/}"
: "${WARN_PCT:=80}"
: "${CRIT_PCT:=90}"
: "${CLEAR_MARGIN_PCT:=2}"   # a warning clears only below WARN_PCT - this (no flapping)
: "${MIN_FREE_GB:=60}"       # above the vision worker's 50 GB floor, so this fires first
: "${KUMA_URL_FILE:=/etc/snibbly-disk-guard/kuma-push-url.txt}"
: "${STATE_DIR:=/var/lib/snibbly-disk-guard}"

read -r _fs SIZE_B USED_B AVAIL_B _pct _mnt < <(df -PB1 "$ROOT" | tail -1)
DISK_PCT=$(( USED_B * 100 / SIZE_B ))
FREE_GB=$(awk -v b="$AVAIL_B" 'BEGIN{printf "%.1f", b/1000000000}')

LAST_STATUS=$(cat "$STATE_DIR/last-status" 2>/dev/null || echo ok)
CLEAR_PCT=$(( WARN_PCT - CLEAR_MARGIN_PCT ))
STATUS=ok
REASON=""
add_reason() { REASON="${REASON:+$REASON; }$1"; }

if [ "$DISK_PCT" -ge "$CRIT_PCT" ]; then
  STATUS=critical; add_reason "disk ${DISK_PCT}% >= ${CRIT_PCT}%"
elif [ "$DISK_PCT" -ge "$WARN_PCT" ]; then
  STATUS=warning; add_reason "disk ${DISK_PCT}% >= ${WARN_PCT}%"
elif [ "$LAST_STATUS" != ok ] && [ "$DISK_PCT" -ge "$CLEAR_PCT" ]; then
  STATUS=warning; add_reason "disk ${DISK_PCT}% (warning holds until < ${CLEAR_PCT}%)"
fi
if awk -v a="$MIN_FREE_GB" -v b="$FREE_GB" 'BEGIN{exit !(a>b)}'; then
  STATUS=critical; add_reason "free ${FREE_GB}GB < ${MIN_FREE_GB}GB floor"
fi
[ -z "$REASON" ] && REASON="all thresholds nominal"

mkdir -p "$STATE_DIR" && echo "$STATUS" > "$STATE_DIR/last-status"

if [ -s "$KUMA_URL_FILE" ]; then
  if [ "$STATUS" = ok ]; then
    PUSH_STATUS=up; PUSH_MSG="ok: disk ${DISK_PCT}% free ${FREE_GB}GB"
  else
    PUSH_STATUS=down; PUSH_MSG="snibbly storage ${STATUS}: ${REASON} (free ${FREE_GB}GB)"
  fi
  # curl >= 8 rejects raw spaces in a URL; jq is on snibbly, so encode with it
  PUSH_MSG=$(jq -rn --arg s "$PUSH_MSG" '$s|@uri')
  curl -fsS --max-time 10 "$(head -1 "$KUMA_URL_FILE")&status=${PUSH_STATUS}&msg=${PUSH_MSG}" \
    -o /dev/null || echo "snibbly-disk-guard: Kuma push failed" >&2
else
  echo "snibbly-disk-guard: no push URL in $KUMA_URL_FILE (see docs/uptime-kuma.md)" >&2
fi

echo "snibbly-disk-guard: $STATUS | disk ${DISK_PCT}% | free ${FREE_GB}GB | $REASON"
[ "$STATUS" = ok ]
