"""Local Bolt patch (2026-12-10): slow down for speed cameras reported by the phone's CarrotNavi app.

The NDA sender reported no camera in three logged drives while CarrotNavi reported every one, with a distance that
matched the driven distance (0.98-1.00). Used only while NDA reports nothing. It can only lower the speed: route,
turns and sections stay display only.

The state file is rewritten every second even when the camera value has stopped updating, so its timestamp does not
prove the distance is fresh. The distance is therefore dead-reckoned, and dropped if it stays unchanged while driving.
Create DISABLED_FILE to turn this off from the next drive.
"""
import json
import math
import os
from dataclasses import dataclass

from openpilot.selfdrive.navi_camera import nda_camera_brake, nda_camera_margin

STATE_FILE = "/dev/shm/carrot_navi.json"  # carrot_bridge.STATE_FILE
DISABLED_FILE = "/data/starpilot_carrot_camera/disabled"
READ_EVERY_S = 0.25
FILE_STALE_S = 3.0
FILE_AHEAD_S = 0.5       # the planner's time is taken a little before the file is read: a state written in between is newer
                         # than that time. Refusing it dropped the camera for ~0.75 s in 15 of 18 approaches on 2026-12-11
MAX_DISTANCE_M = 1000.0
LIMIT_KPH = (20, 120)
CONFIRM_S = 0.5          # a camera must be reported this long before it counts
FROZEN_M = 40.0          # unchanged distance over max(this, FROZEN_S of driving) is not trusted
FROZEN_S = 4.0
HOLD_FROM_M = 60.0       # the app may drop the camera this close to it: then keep from speeding up until it is passed
PASSED_M = 15.0          # distance behind the camera where the hold ends
HOLD_MAX_S = 20.0
NEXT_CAMERA_M = 60.0     # a distance this much longer than expected is another camera
APPROACH_DECEL = 0.7     # m/s^2, comfortable approach profile (0.6 until 2026-12-13: big drops reached the limit late)
SOFT_BASE = 0.15         # braking is also limited to this + SOFT_GAIN * overspeed (m/s), so a small overspeed
SOFT_GAIN = 0.6          # just before the target point does not cause a jab
EARLY_S = 10.0           # the limit is reached this many seconds of driving (at the limit) before the camera, when the
                         # comfortable rate allows it: clearly early, without holding up the car behind for long
CEILING_SLACK = 0.3      # m/s: from the first report on, never speed up past the limit, or past the speed already held above it
BRAKE_ON_DECEL = 0.6     # needed deceleration that starts the camera's own braking (stronger than the cruise one)
RELEASE_STEP = 0.05      # m/s^2 per planner step (20 Hz, 1 m/s^3): the camera's braking fades out instead of letting go at once


def read_camera(path: str, now_s: float) -> tuple[float, float] | None:
  """(limit_kph, distance_m) of a point camera in the CarrotNavi state file, or None."""
  try:
    with open(path, encoding="utf-8") as f:
      data = json.load(f)
    if not -FILE_AHEAD_S <= now_s - float(data["mono"]) <= FILE_STALE_S:
      return None
    speed = data["speed"]
    limit, distance = float(speed["cam_limit_kph"]), float(speed["cam_distance_m"])
    if speed.get("cam_section") is not False:
      return None
  except (OSError, KeyError, TypeError, ValueError, AttributeError):
    return None
  if not (math.isfinite(limit) and math.isfinite(distance)):
    return None
  if not LIMIT_KPH[0] <= limit <= LIMIT_KPH[1] or not 0.0 < distance <= MAX_DISTANCE_M:
    return None
  return limit, distance


@dataclass(frozen=True)
class CameraTarget:
  limit_mps: float
  distance_m: float   # dead-reckoned, negative once passed
  hold: bool          # the app dropped it close by: only keep from speeding up


class CarrotCamera:
  def __init__(self, path: str = STATE_FILE, reader=read_camera):
    self.path, self.reader = path, reader
    self.disabled = os.path.exists(DISABLED_FILE)
    self.last_now = self.last_read = None
    self._drop()
    self.candidate = None   # (limit, first seen)
    self.rejected = None    # a frozen reading, ignored until the app sends a different one

  def _drop(self) -> None:
    self.limit = None
    self.distance = 0.0     # dead-reckoned
    self.shown = 0.0        # last value from the app
    self.unchanged_m = 0.0
    self.unchanged_s = 0.0
    self.missing_s = 0.0

  def _take(self, raw) -> None:
    self._drop()
    self.limit, self.distance, self.shown = raw[0], raw[1], raw[1]

  def update(self, now_s: float, v_ego: float) -> CameraTarget | None:
    if self.disabled:
      return None
    dt = 0.0 if self.last_now is None else now_s - self.last_now
    self.last_now = now_s
    if not 0.0 <= dt <= 1.0:   # clock jump or a long gap: start over
      self._drop()
      self.candidate = None
      self.last_read = None
      dt = 0.0
    step = max(float(v_ego), 0.0) * dt
    if self.limit is not None:
      self.distance -= step
      self.unchanged_m += step
      if v_ego > 1.0:
        self.unchanged_s += dt
      if self.missing_s > 0.0 and v_ego > 1.0:
        self.missing_s += dt
    if self.last_read is None or now_s - self.last_read >= READ_EVERY_S:
      self.last_read = now_s
      self._read(self.reader(self.path, now_s), now_s)
    if self.limit is None:
      return None
    if self.distance < -PASSED_M or self.missing_s > HOLD_MAX_S:
      self._drop()
      return None
    return CameraTarget(self.limit / 3.6, self.distance, self.missing_s > 0.0 or self.distance <= 0.0)

  def _read(self, raw, now_s: float) -> None:
    if raw is not None and self.rejected is not None:
      if raw == self.rejected:
        raw = None
      else:
        self.rejected = None
    if raw is not None and self.limit is not None and raw[0] == self.limit and (
        raw[1] == self.shown or raw[1] <= self.distance + NEXT_CAMERA_M):
      # the camera being approached
      self.candidate = None
      if raw[1] != self.shown:
        self.distance = self.shown = raw[1]
        self.unchanged_m = self.unchanged_s = self.missing_s = 0.0
      elif self.unchanged_m > FROZEN_M and self.unchanged_s > FROZEN_S:
        self.rejected = raw
        self._lost()
      return
    if self.limit is not None:
      self._lost()
    if raw is None:
      self.candidate = None
      return
    if self.limit is not None:
      return   # still passing the previous camera; the next one is taken right after
    if self.candidate is None or self.candidate[0] != raw[0]:
      self.candidate = (raw[0], now_s)
    elif now_s - self.candidate[1] >= CONFIRM_S:
      self._take(raw)
      self.candidate = None

  def _lost(self) -> None:
    """The app stopped reporting this camera: hold while passing it, forget it when it was still far."""
    if self.distance > HOLD_FROM_M:
      self._drop()
    elif self.missing_s == 0.0:
      self.missing_s = 1e-3


class CameraSlowdown:
  """Speed cap and braking for one CameraTarget at a time."""

  def __init__(self):
    self.limit = None
    self.margin = 0.0
    self.ceiling = 0.0
    self.braking = False
    self.accel = 0.0

  def step(self, target: CameraTarget | None, v_ego: float) -> tuple[float | None, float]:
    """(cruise speed cap in m/s or None, acceleration <= 0 to add as a candidate)."""
    if target is None:
      self.limit, self.braking, self.accel = None, False, 0.0
      return None, 0.0
    if self.limit != target.limit_mps:
      self.limit, self.braking, self.accel = target.limit_mps, False, 0.0
      self.margin = nda_camera_margin(v_ego * 3.6)
      self.ceiling = v_ego
    if target.hold:
      self.braking, self.accel = False, 0.0
      return max(target.limit_mps, v_ego), 0.0
    limit = target.limit_mps
    self.ceiling = max(limit, min(self.ceiling, v_ego + CEILING_SLACK))
    early = max(self.margin, EARLY_S * limit)
    room = max(target.distance_m - early - 0.5 * v_ego, 0.0)
    cap = min(math.sqrt(limit ** 2 + 2.0 * APPROACH_DECEL * room), self.ceiling)
    # aim for the early point at the comfortable rate; brake harder only as needed for margin_m, as before 2026-12-11
    needed = min(max(nda_camera_brake(v_ego, limit, target.distance_m, early), -APPROACH_DECEL),
                 nda_camera_brake(v_ego, limit, target.distance_m, self.margin))
    self.braking = needed < 0.0 and (self.braking or needed <= -BRAKE_ON_DECEL or room <= 1.0)
    if self.braking:
      self.accel = max(needed, -(SOFT_BASE + SOFT_GAIN * max(v_ego - limit, 0.0)))
    else:
      self.accel = min(self.accel + RELEASE_STEP, 0.0) if v_ego > limit else 0.0
    return cap, self.accel
