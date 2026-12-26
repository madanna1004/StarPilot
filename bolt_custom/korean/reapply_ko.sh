#!/bin/bash
# Reapply the Bolt custom Korean translations after an update (parked only).
# Saves the current app_ko.po first and restores it if anything fails.
HERE=$(cd "$(dirname "$0")" && pwd)
OP=/data/openpilot
F=$OP/openpilot/selfdrive/ui/translations/app_ko.po
B=/data/backup_before_reapply_ko_$(date +%Y%m%d-%H%M)
PY=/usr/local/venv/bin/python
export PYTHONPATH=$OP/openpilot:$OP
if [ "$(cat /data/params/d/IsOffroad 2>/dev/null)" != "1" ]; then echo "NOT PARKED - nothing changed"; exit 1; fi
mkdir -p "$B" && cp -p "$F" "$B/app_ko.po" || { echo "could not save a copy - nothing changed"; exit 1; }
echo "saved current file to $B/app_ko.po"
restore() { cp -p "$B/app_ko.po" "$F"; echo "RESTORED previous file: $1"; exit 1; }
TMP=$(mktemp /tmp/ko_add.XXXXXX.json)
"$PY" - "$HERE/ko_additions.po" "$TMP" <<'EOF' || restore "read additions"
import json, sys
from pathlib import Path
from openpilot.system.ui.lib.multilang import load_translations
m, _ = load_translations(Path(sys.argv[1]))
json.dump(m, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False)
EOF
"$PY" "$HERE/po_add.py" "$F" "$TMP" || restore "append"
rm -f "$TMP"
"$PY" "$HERE/test_ko_additions.py" || restore "test"
echo "DONE - reboot to see it, then run: bash /data/starpilot_backup/backup.sh"
