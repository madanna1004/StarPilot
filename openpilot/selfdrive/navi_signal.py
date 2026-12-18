"""Local Bolt EV patch (2026-12-18): the traffic light ahead, as the CarrotNavi phone app reports it.

The receiver (starpilot/navigation/carrot_navi_ws.py) writes the app's `traffic_signal` item to SIGNAL_FILE.
NaviSignal.update() turns it into one answer for launch_confirm.py:
  True  - the light we are stopped at is green (and not red): a launch needs no gas tap
  False - it is red: stay stopped (the driver's gas tap or RES still launches)
  None  - unknown (no data, stale, too far away, only a turn arrow, ...): the driver confirms as before
It can only remove our own extra launch hold, never make the car go: the driving model must still want to go.
"""
import json
import os

SIGNAL_FILE = "/dev/shm/carrot_signal.json"
DISABLED_FILE = "/data/starpilot_carrot_signal/disabled"  # touch to switch the navi part off
READ_EVERY_S = 0.25
FILE_STALE_S = 3.0      # the app updates about once a second
FILE_AHEAD_S = 0.5      # the planner's clock is read a little before the file (see carrot_camera.py)
APP_AGE_MS = 2500       # the app's own age of its signal data
NEAR_M = 70.0           # 12-18 drive: stopped 38 m (first in line) and 61 m (behind a car) before the signal


def read_signal(path: str, now_s: float) -> dict | None:
  try:
    with open(path, encoding="utf-8") as f:
      data = json.load(f)
    if not -FILE_AHEAD_S <= now_s - float(data["mono"]) <= FILE_STALE_S:
      return None
    value = data.get("value")
  except (OSError, KeyError, TypeError, ValueError, AttributeError):
    return None
  return value if isinstance(value, dict) else None


def classify(value: dict | None) -> bool | None:
  if not isinstance(value, dict):
    return None
  try:
    distance = float(value.get("distance_m", -1))
    age = float(value.get("last_update_age_ms", 0))
    lights = value["lights"]
    red = lights.get("red") or {}
    green = lights.get("green") or {}
    red_on, green_on = red.get("on") is True, green.get("on") is True
  except (KeyError, TypeError, ValueError, AttributeError):
    return None
  if not (0.0 <= distance <= NEAR_M) or not (0.0 <= age <= APP_AGE_MS):
    return None
  if red_on:
    return False
  if green_on:
    return True
  return None  # turn arrows, yellow, dark: let the driver decide


class NaviSignal:
  def __init__(self, path: str = SIGNAL_FILE, disabled_file: str = DISABLED_FILE):
    self.path, self.disabled_file = path, disabled_file
    self.last_read = None
    self.state = None

  def update(self, now_s: float) -> bool | None:
    if self.last_read is not None and 0.0 <= now_s - self.last_read < READ_EVERY_S:
      return self.state
    self.last_read = now_s
    self.state = None if os.path.exists(self.disabled_file) else classify(read_signal(self.path, now_s))
    return self.state
