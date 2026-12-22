"""Put the Bolt EV's big-screen layout back (2026-12-22, the user's): after a reinstall or a reset the comma draws
StarPilot's default layout, as it did when the 12-17 layout was lost.

  clock (24 h, with date) top left, speed-limit card right of it, current speed centred at the top,
  steering wheel top right, phone (TMAP) navigation card bottom right; StarPilot's own Mapbox card off;
  torque bar centred (x 467; its size beside the card is set in onroad_torque.large_fit_scale).

Run on the comma while parked:
  cd /data/openpilot && PYTHONPATH=/data/openpilot /usr/local/venv/bin/python bolt_custom/layout/restore_layout.py

It saves the way StarPilot's own layout editor does (commit_exact, only while parked); the UI reads it within a second.
A layout already saved is copied to /data/onroad_customizations_backup.json first."""
import json
import sys
from pathlib import Path

from openpilot.common.params import Params
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.onroad_customization import MAX_BYTES, PARAM_KEY, read_customization, validate_document

LAYOUT_FILE = Path(__file__).with_name("onroad_layout.json")
BACKUP_FILE = Path("/data/onroad_customizations_backup.json")


def main() -> int:
  params = Params()
  if not params.get_bool("IsOffroad"):
    print("The car is not parked: not saved.")
    return 1
  document = validate_document(json.loads(LAYOUT_FILE.read_text(encoding="utf-8")))
  encoded = json.dumps(document, separators=(",", ":"), allow_nan=False).encode()
  source, readable = read_saved(params, PARAM_KEY, MAX_BYTES)
  if not readable:
    print("The saved layout cannot be read: not saved.")
    return 1
  if source == encoded:
    print("Already in place.")
    return 0
  if source is not None:
    BACKUP_FILE.write_bytes(source)
  result = commit_exact(params, key=PARAM_KEY, max_bytes=MAX_BYTES, raw=encoded, expected=source,
                        authorized=lambda: params.get_bool("IsOffroad"), temp_prefix=".onroad-layout-")
  if not (result.committed and result.verified):
    print("Not saved (the car moved, or the layout changed meanwhile).")
    return 1
  print("Saved:", {key: read_customization(params)["layouts"]["large"][key] for key in ("clock", "current_speed", "cruise_limits")})
  return 0


if __name__ == "__main__":
  sys.exit(main())
