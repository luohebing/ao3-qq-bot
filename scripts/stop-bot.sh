#!/usr/bin/env bash
set -euo pipefail

if command -v systemctl >/dev/null 2>&1 && systemctl cat ao3-qq-bot >/dev/null 2>&1; then
  sudo systemctl stop ao3-qq-bot
  echo "AO3 bot stopped; NapCat/QQ and Mihomo were left running."
  exit 0
fi

echo "No enabled ao3-qq-bot systemd service was found."
echo "For the documented deployment, run: sudo systemctl stop ao3-qq-bot"
exit 1
