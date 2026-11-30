#!/usr/bin/env bash
# wifi_watchdog.sh — keep Pi Zero W on the LAN when WiFi drops.
#
# Every run (timer every 2 min):
#   1. Ping the default gateway (router).
#   2. On failure: log SSID visibility + throttled flags.
#   3. Escalation by consecutive fail count:
#        fail 1: log only
#        fail 2: bounce wlan0 via NetworkManager
#        fail 3: restart NetworkManager
#        fail 4: reload WiFi driver (brcmfmac)
#        fail 5+: reboot (30 min cooldown)
#
# DRY_RUN=1 logs actions without changing the network.

set -uo pipefail

IFACE="${WIFI_IFACE:-wlan0}"
ROUTER="${WIFI_ROUTER:-}"
if [[ -z "$ROUTER" ]]; then
  ROUTER="$(ip -4 route show default 2>/dev/null | awk '/default/ {print $3; exit}')"
fi
ROUTER="${ROUTER:-192.168.0.1}"

WIFI_SSID="${WIFI_SSID:-}"
if [[ -z "$WIFI_SSID" ]]; then
  WIFI_SSID="$(nmcli -t -g 802-11-wireless.ssid connection show preconfigured 2>/dev/null || true)"
fi
WIFI_SSID="${WIFI_SSID:-dante}"

PING_COUNT="${PING_COUNT:-3}"
PING_WAIT="${PING_WAIT:-3}"
MAX_FAILS="${MAX_FAILS:-5}"
REBOOT_COOLDOWN_SEC="${REBOOT_COOLDOWN_SEC:-1800}"
STATE_DIR="${STATE_DIR:-/var/lib/wifi-watchdog}"
STATE_FILE="${STATE_DIR}/fail_count"
REBOOT_STAMP="${STATE_DIR}/last_reboot"
EVENTS_LOG="${STATE_DIR}/events.log"
EVENTS_MAX_LINES="${EVENTS_MAX_LINES:-500}"
DRY_RUN="${DRY_RUN:-0}"
LOG_TAG="wifi-watchdog"

log() {
  logger -t "$LOG_TAG" "$*" 2>/dev/null || true
  echo "$(date -Is) $*"
  if [[ -d "$STATE_DIR" ]]; then
    echo "$(date -Is) $*" >>"$EVENTS_LOG" 2>/dev/null || true
    if [[ -f "$EVENTS_LOG" ]]; then
      local lines
      lines="$(wc -l <"$EVENTS_LOG" 2>/dev/null || echo 0)"
      if [[ "$lines" -gt "$EVENTS_MAX_LINES" ]]; then
        tail -n "$EVENTS_MAX_LINES" "$EVENTS_LOG" >"${EVENTS_LOG}.tmp" 2>/dev/null \
          && mv "${EVENTS_LOG}.tmp" "$EVENTS_LOG" 2>/dev/null || true
      fi
    fi
  fi
}

router_ok() {
  ping -c "$PING_COUNT" -W "$PING_WAIT" -I "$IFACE" "$ROUTER" >/dev/null 2>&1 \
    || ping -c "$PING_COUNT" -W "$PING_WAIT" "$ROUTER" >/dev/null 2>&1
}

read_fails() {
  [[ -f "$STATE_FILE" ]] && cat "$STATE_FILE" || echo 0
}

write_fails() {
  echo "$1" >"$STATE_FILE"
}

bump_fails() {
  local n
  n="$(read_fails)"
  n=$((n + 1))
  write_fails "$n"
  echo "$n"
}

reset_fails() {
  write_fails 0
}

can_reboot() {
  if [[ ! -f "$REBOOT_STAMP" ]]; then
    return 0
  fi
  local last now
  last="$(cat "$REBOOT_STAMP" 2>/dev/null || echo 0)"
  now="$(date +%s)"
  [[ $((now - last)) -ge $REBOOT_COOLDOWN_SEC ]]
}

diag() {
  local ssid_seen="no" throttled="n/a" scan
  if command -v vcgencmd >/dev/null 2>&1; then
    throttled="$(vcgencmd get_throttled 2>/dev/null || echo n/a)"
  fi
  scan="$(sudo nmcli -t -f SSID device wifi list --rescan yes 2>/dev/null || true)"
  if printf '%s\n' "$scan" | grep -Fxq "$WIFI_SSID"; then
    ssid_seen="yes"
  fi
  echo "ssid=${WIFI_SSID} visible=${ssid_seen} ${throttled}"
}

bounce_wifi() {
  if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY_RUN: would bounce $IFACE (nmcli disconnect/connect)"
    return
  fi
  log "bouncing $IFACE (nmcli disconnect/connect)"
  sudo nmcli device disconnect "$IFACE" 2>/dev/null || true
  sleep 2
  sudo nmcli radio wifi on 2>/dev/null || true
  # Prefer reconnecting the known profile — bare "device connect" needs AP path.
  sudo nmcli connection up preconfigured 2>/dev/null \
    || sudo nmcli device connect "$IFACE" 2>/dev/null \
    || sudo nmcli networking on 2>/dev/null \
    || true
  sleep 8
}

restart_nm() {
  if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY_RUN: would restart NetworkManager"
    return
  fi
  log "restarting NetworkManager"
  sudo systemctl restart NetworkManager
  sleep 12
}

reload_wifi_driver() {
  if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY_RUN: would reload WiFi driver brcmfmac"
    return
  fi
  log "reloading WiFi driver brcmfmac"
  sudo modprobe -r brcmfmac 2>/dev/null || true
  sleep 3
  sudo modprobe brcmfmac 2>/dev/null || true
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if ip link show "$IFACE" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  sudo nmcli radio wifi on 2>/dev/null || true
  sudo nmcli connection up preconfigured 2>/dev/null || true
  sleep 8
}

reboot_pi() {
  if ! can_reboot; then
    log "reboot skipped — cooldown active (${REBOOT_COOLDOWN_SEC}s)"
    return
  fi
  if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY_RUN: would reboot — WiFi still down after ${MAX_FAILS} cycles (router=${ROUTER})"
    return
  fi
  date +%s | sudo tee "$REBOOT_STAMP" >/dev/null
  log "REBOOTING — WiFi still down after ${MAX_FAILS} cycles (router=${ROUTER})"
  sleep 2
  sudo systemctl reboot
}

mkdir -p "$STATE_DIR" 2>/dev/null || sudo mkdir -p "$STATE_DIR"
sudo chown "$(id -u):$(id -g)" "$STATE_DIR" 2>/dev/null || true

if router_ok; then
  if [[ "$(read_fails)" != "0" ]]; then
    log "router ${ROUTER} reachable again — clearing fail counter"
  fi
  reset_fails
  exit 0
fi

fails="$(bump_fails)"
diag_info="$(diag)"
log "router ${ROUTER} UNREACHABLE via ${IFACE} (fail ${fails}/${MAX_FAILS}) ${diag_info}"

case "$fails" in
  1)
    log "fail 1 — log only, waiting for next check"
    ;;
  2)
    bounce_wifi
    if router_ok; then
      log "wifi bounce restored connectivity to ${ROUTER}"
      reset_fails
      exit 0
    fi
    log "still unreachable after wifi bounce"
    ;;
  3)
    restart_nm
    if router_ok; then
      log "NetworkManager restart restored connectivity to ${ROUTER}"
      reset_fails
      exit 0
    fi
    log "still unreachable after NetworkManager restart"
    ;;
  4)
    reload_wifi_driver
    if router_ok; then
      log "WiFi driver reload restored connectivity to ${ROUTER}"
      reset_fails
      exit 0
    fi
    log "still unreachable after WiFi driver reload"
    ;;
  *)
    if [[ "$fails" -ge "$MAX_FAILS" ]]; then
      reboot_pi
    fi
    ;;
esac

exit 1
