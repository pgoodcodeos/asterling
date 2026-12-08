#!/usr/bin/env bash
set -euo pipefail

project="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
app_data="${XDG_DATA_HOME:-$HOME/.local/share}"
application="$app_data/asterling-finance"
desktop_dir="$app_data/applications"
icons_dir="$app_data/icons/hicolor/128x128/apps"
python="${ASTERLING_PYTHON:-/usr/bin/python3}"

if ! "$python" - <<'PY'
import sys

if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 or later is required")

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

if (Gtk.get_major_version(), Gtk.get_minor_version()) < (4, 8):
    raise SystemExit("GTK 4.8 or later is required")
PY
then
    echo "Install Python 3.10+, Python GObject bindings, and GTK 4.8+ using your distribution's package manager." >&2
    exit 1
fi

"$python" -m venv --system-site-packages "$application/venv"
"$application/venv/bin/python" -m pip install --upgrade "${project}[reports]"
install -d "$desktop_dir" "$icons_dir"
install -m 644 "$project/assets/asterling.png" "$icons_dir/org.asterling.Finance.png"

"$application/venv/bin/python" "$project/scripts/install_linux_desktop.py" \
    "$application" "$desktop_dir" "$project/linux/packaging/org.asterling.Finance.desktop"

if command -v update-desktop-database >/dev/null; then
    update-desktop-database "$desktop_dir"
fi
