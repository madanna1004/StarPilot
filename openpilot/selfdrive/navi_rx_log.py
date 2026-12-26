"""Local diagnostic (2026-12-10): log which source reports a speed camera, the NDA sender or the CarrotNavi app.

Logging only: called from road_speed_limiter after naviData is published, never read by any control code.
No position or road name is logged. swaglog event: nda_rx.
"""
import json
import os
import time

from openpilot.common.swaglog import cloudlog

CARROT_STALE_S = 5.0
NEAR_EVERY_S = 1.0    # while either source reports a camera or section
IDLE_EVERY_S = 30.0


def carrot_camera(path: str, now: float) -> tuple[int, int, bool]:
  """(limit_kph, distance_m, is_section) from the CarrotNavi receiver's state file, zeros when absent or stale."""
  try:
    with open(path, encoding="utf-8") as f:
      data = json.load(f)
    if not 0 <= now - float(data["mono"]) <= CARROT_STALE_S:
      return 0, 0, False
    speed = data.get("speed") or {}
    return int(speed.get("cam_limit_kph", 0)), int(speed.get("cam_distance_m", 0)), bool(speed.get("cam_section"))
  except (OSError, KeyError, TypeError, ValueError, AttributeError):
    return 0, 0, False


class NaviRxLog:
  def __init__(self, carrot_path: str | None = None):
    if carrot_path is None:
      from openpilot.starpilot.navigation.carrot_bridge import STATE_FILE
      carrot_path = STATE_FILE
    self.path = os.fspath(carrot_path)
    self.key = None
    self.last_log = -1e9
    self.last_read = -1e9
    self.carrot = (0, 0, False)

  def update(self, navi, v_ego: float, now: float | None = None) -> bool:
    """Log on a change of source or limit, else 1/s near a camera and 1/30 s otherwise. Returns True when logged."""
    now = time.monotonic() if now is None else now
    if now - self.last_read >= 0.5:
      self.last_read = now
      self.carrot = carrot_camera(self.path, now)
    nda_limit, nda_section = int(navi.camLimitSpeed), int(navi.sectionLimitSpeed)
    key = (int(navi.active), int(navi.camType), nda_limit, nda_section, self.carrot[0], self.carrot[2])
    every = NEAR_EVERY_S if nda_limit or nda_section or self.carrot[0] else IDLE_EVERY_S
    if key == self.key and now - self.last_log < every:
      return False
    self.key, self.last_log = key, now
    cloudlog.event('nda_rx', active=key[0], cam_type=key[1], cam_limit=nda_limit, cam_dist=int(navi.camLimitSpeedLeftDist),
                   rear_passed=bool(navi.camRearPassed), section_limit=nda_section, section_dist=int(navi.sectionLeftDist),
                   road_limit=int(navi.roadLimitSpeed), highway=bool(navi.isHighway), v=round(float(v_ego) * 3.6, 1),
                   carrot_limit=self.carrot[0], carrot_dist=self.carrot[1], carrot_section=self.carrot[2])
    return True
