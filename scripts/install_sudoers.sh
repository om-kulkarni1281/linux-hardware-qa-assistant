#!/usr/bin/env bash
# One-time setup: lets YOUR user run exactly `dmidecode -t memory` as root, nothing else.
# The assistant itself never runs as root. Review the rule before installing.
#   install:   sudo ./scripts/install_sudoers.sh
#   uninstall: sudo ./scripts/install_sudoers.sh --uninstall
set -euo pipefail
RULE=/etc/sudoers.d/hw-assistant
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo: sudo $0 [--uninstall]"; exit 1; }
if [ "${1:-}" = "--uninstall" ]; then rm -f "$RULE" && echo "Removed $RULE"; exit 0; fi
USER_NAME="${SUDO_USER:-}"
{ [ -n "$USER_NAME" ] && [ "$USER_NAME" != root ]; } || { echo "Run via sudo from your normal account (not as root directly)."; exit 1; }
# Same lookup order as hwassist/executor.py (TRUSTED_DIRS), so the rule matches the exact path the app will call.
# (Debian/Ubuntu/Fedora: /usr/sbin/dmidecode.  Arch and others with merged bin: /usr/bin/dmidecode.)
BIN=""
for d in /usr/bin /usr/sbin /bin /sbin /usr/local/bin; do
  if [ -x "$d/dmidecode" ]; then BIN="$d/dmidecode"; break; fi
done
[ -n "$BIN" ] || { echo "dmidecode not found. Install it first: apt install dmidecode | dnf install dmidecode | pacman -S dmidecode"; exit 1; }
TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT
echo "$USER_NAME ALL=(root) NOPASSWD: $BIN -t memory" > "$TMP"
if command -v visudo >/dev/null; then
  visudo -cf "$TMP" >/dev/null || { echo "sudoers syntax check failed; nothing installed"; exit 1; }
fi
install -m 0440 -o root -g root "$TMP" "$RULE"
echo "Installed $RULE:"; cat "$RULE"
echo "Verify as your user:  sudo -n $BIN -t memory | head -3"
