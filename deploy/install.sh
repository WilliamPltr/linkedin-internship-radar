#!/usr/bin/env bash
# Installs the Python environment, Chromium, the `radar` command and the systemd user units.
# Usage: deploy/install.sh [bin_dir]          (bin_dir defaults to ~/.local/bin)
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
BIN="${1:-$HOME/.local/bin}"
UNITS="$HOME/.config/systemd/user"

python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
"$DIR/.venv/bin/patchright" install chromium

mkdir -p "$BIN" "$UNITS"
printf '#!/bin/sh\ncd "%s" && exec "%s/.venv/bin/python" -m radar "$@"\n' "$DIR" "$DIR" > "$BIN/radar"
chmod 755 "$BIN/radar"
for unit in radar.service radar-report.service radar-report.timer; do
    sed "s|@DIR@|$DIR|g" "$DIR/deploy/systemd/$unit" > "$UNITS/$unit"
done
systemctl --user daemon-reload
[ -f "$DIR/config.local.toml" ] || cp "$DIR/examples/finance-paris.toml" "$DIR/config.local.toml"
[ -f "$DIR/secrets.env" ] || install -m 600 "$DIR/secrets.env.example" "$DIR/secrets.env"

if [ -d /etc/apparmor.d ] && [ ! -f /etc/apparmor.d/radar-chromium ]; then
    echo "Chromium sandbox on Ubuntu 24.04+: install the AppArmor profile with"
    echo "  sed 's|@HOME@|$HOME|' $DIR/deploy/apparmor/radar-chromium | sudo tee /etc/apparmor.d/radar-chromium >/dev/null"
    echo "  sudo apparmor_parser -r /etc/apparmor.d/radar-chromium"
fi
echo "Installed $BIN/radar. Next: edit secrets.env and config.local.toml, then radar login (docs/setup.md)."
