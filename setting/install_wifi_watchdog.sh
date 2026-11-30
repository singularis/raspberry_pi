#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
sudo mkdir -p /var/lib/wifi-watchdog
sudo chown dante:dante /var/lib/wifi-watchdog
chmod +x "$ROOT/wifi_watchdog.sh"
sudo cp "$ROOT/wifi-watchdog.service" /etc/systemd/system/
sudo cp "$ROOT/wifi-watchdog.timer" /etc/systemd/system/
if [[ -f "$ROOT/journald-size.conf" ]]; then
  sudo mkdir -p /etc/systemd/journald.conf.d
  sudo cp "$ROOT/journald-size.conf" /etc/systemd/journald.conf.d/size.conf
  sudo systemctl restart systemd-journald || true
fi
sudo systemctl daemon-reload
sudo systemctl enable --now wifi-watchdog.timer
sudo systemctl start wifi-watchdog.service || true
echo "Installed."
systemctl status wifi-watchdog.timer --no-pager || true
systemctl list-timers wifi-watchdog.timer --no-pager || true
echo "Logs: journalctl -t wifi-watchdog -f"
echo "Events: /var/lib/wifi-watchdog/events.log"
