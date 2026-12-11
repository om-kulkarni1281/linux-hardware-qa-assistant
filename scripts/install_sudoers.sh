#!/usr/bin/env bash
# One-time setup: lets YOUR user run exactly `dmidecode -t memory` as root, nothing else.
# The assistant itself never runs as root. Review the rule before installing; undo with:
#   sudo rm /etc/sudoers.d/hw-assistant
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo: sudo $0"; exit 1; }
USER_NAME="${SUDO_USER:?run via sudo from your normal account}"
BIN=/usr/sbin/dmidecode
[ -x "$BIN" ] || { echo "dmidecode not found at $BIN. Install it first (e.g. sudo apt install dmidecode)."; exit 1; }
TMP="$(mktemp)"
echo "$USER_NAME ALL=(root) NOPASSWD: $BIN -t memory" > "$TMP"
visudo -cf "$TMP" >/dev/null || { echo "sudoers syntax check failed; nothing installed"; rm -f "$TMP"; exit 1; }
install -m 0440 -o root -g root "$TMP" /etc/sudoers.d/hw-assistant && rm -f "$TMP"
echo "Installed /etc/sudoers.d/hw-assistant:"; cat /etc/sudoers.d/hw-assistant
