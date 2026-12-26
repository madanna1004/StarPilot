"""Tells the driver when the light turns green while the car stands first in line. A notice only, never a launch.

At the stop line the signal hangs above what the driving model sees, so the model cannot tell. The whole wide camera
picture still has it. A small process looks at the lamps about four times a second, only below walking speed and with no
car ahead, and leaves one note when a red lamp goes out and a green one lights up beside it. The planner's "Green Light"
notice (GreenLightAlert) picks the note up. Nothing that drives the car reads it.

What counts, for Korean signals (lamps in a row, red on the left):
- the red lamp was lit for a second, and is out now;
- the green one is new and to the right of it. Below it is a pedestrian or a bicycle signal;
- no other red lamp is lit beside or above it: red with a left arrow stays red.

Off: turn GreenLightAlert off, or create /data/starpilot_green_light/disabled (then only the model's own notice is left).
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass

NOTE_PATH = "/dev/shm/starpilot_green_light.json"  # in memory, so gone after a reboot
INTERVAL_S = 0.25
WATCH_SPEED = 5.0       # m/s: the light may change while the car rolls the last meters
NOTE_MAX_AGE_NS = 3_000_000_000
CAR_AHEAD_M = 15.0      # with a car this close ahead, "the car ahead has left" is the notice
MAX_PICTURE_AGE_NS = 500_000_000

# the part of the picture where signals hang, as a share of its height and width
TOP, BOTTOM, LEFT, RIGHT = 0.05, 0.455, 0.12, 0.88
# colors measured on lit lamps: red V 164-228, green V 16-40; the dark lamps and the sky are V 97-131
RED_V, RED_U = 148, 176
GREEN_V, GREEN_U = 85, 186
MIN_AREA, MAX_AREA = 5, 700  # half-size pixels
MAX_PIXELS = 20000           # more color than this is not a street with a signal

STEADY_S = 1.0          # the red lamp was lit this long
CONFIRM = 3             # pictures with the green lamp and without the red one
CHANGE_S = 1.5          # from the last red picture to the first green one
OVERLAP_S = 0.3         # one picture can show both, the red one just going out
FORGET_S = 3.0
SAME_SIGNAL_PX = 150    # another red lamp this near belongs to our signal


@dataclass
class Lamp:
  x: float
  y: float
  area: float
  first: float
  last: float
  seen: int = 1

  @property
  def size(self) -> float:
    return math.sqrt(self.area * 4 / math.pi)


def follow(lamps: list[Lamp], spots, now: float, reach: float) -> list[Lamp]:
  """Each spot continues the nearest lamp of the pictures before, or starts a new one."""
  free = [lamp for lamp in lamps if now - lamp.last <= FORGET_S]
  out = []
  for x, y, area in sorted(spots, key=lambda spot: -spot[2]):
    near = min(free, key=lambda lamp: math.hypot(lamp.x - x, lamp.y - y), default=None)
    if near is not None and math.hypot(near.x - x, near.y - y) <= reach + near.size / 2:
      free.remove(near)
      near.x, near.y, near.area, near.last, near.seen = x, y, area, now, near.seen + 1
      out.append(near)
    else:
      out.append(Lamp(x, y, area, now, now))
  return out + free


class SignalWatch:
  """Red and green spots of one picture after the other -> True once, when our light turns green."""

  def __init__(self):
    self.red: list[Lamp] = []
    self.green: list[Lamp] = []

  def reset(self) -> None:
    self.red, self.green = [], []

  @staticmethod
  def beside(red: Lamp, green: Lamp) -> bool:
    size, across = max(red.size, green.size), green.x - red.x
    return (1.8 * size <= across <= 8.0 * size and abs(green.y - red.y) <= max(3.0, 0.3 * across) and
            0.4 <= green.area / red.area <= 4.0)

  def still_red(self, red: Lamp, now: float) -> bool:
    """Another head of the same signal in the same row, or a nearer signal: higher up and at least as big."""
    lit = [lamp for lamp in self.red if lamp is not red and now - lamp.last <= 0.6 and lamp.seen >= CONFIRM and
           abs(lamp.x - red.x) <= SAME_SIGNAL_PX]
    return any(lamp.area >= 0.5 * red.area if abs(lamp.y - red.y) <= 25 else lamp.y < red.y and lamp.area >= red.area for lamp in lit)

  def update(self, now: float, red, green, rolling: bool = False) -> bool:
    reach = 14.0 if rolling else 5.0
    self.red, self.green = follow(self.red, red, now, reach), follow(self.green, green, now, reach)
    for lamp in self.green:
      if lamp.last != now or lamp.seen < CONFIRM:
        continue
      for old in self.red:
        if (old.last - old.first >= STEADY_S and -OVERLAP_S <= lamp.first - old.last <= CHANGE_S and self.beside(old, lamp) and
            not self.still_red(old, now)):
          self.reset()
          return True
    return False


def spots(mask) -> list[tuple[float, float, int]]:
  """Connected patches the size and shape of a lamp: (x, y, area)."""
  import numpy as np
  pixels = np.flatnonzero(mask)
  if not MIN_AREA <= len(pixels) <= MAX_PIXELS:
    return []
  rows, columns = np.divmod(pixels, mask.shape[1])
  first = np.concatenate(([True], (np.diff(columns) != 1) | (np.diff(rows) != 0)))  # where a run of pixels in a row starts
  last = np.concatenate((first[1:], [True]))
  runs = list(zip(rows[first].tolist(), columns[first].tolist(), (columns[last] + 1).tolist(), strict=True))
  parent, above = list(range(len(runs))), 0  # each run belongs to the patch of the runs it touches in the row above

  def top(i):
    while parent[i] != i:
      parent[i] = i = parent[parent[i]]
    return i

  for i, (row, start, end) in enumerate(runs):
    while runs[above][0] < row - 1 or (runs[above][0] == row - 1 and runs[above][2] < start):
      above += 1
    k = above
    while runs[k][0] == row - 1 and runs[k][1] <= end:
      parent[top(k)] = top(i)
      k += 1
  patches: dict[int, list] = {}
  for i, run in enumerate(runs):
    patches.setdefault(top(i), []).append(run)
  out = []
  for patch in patches.values():
    area = sum(end - start for _, start, end in patch)
    w, h = max(end for _, _, end in patch) - min(start for _, start, _ in patch), patch[-1][0] - patch[0][0] + 1
    if MIN_AREA <= area <= MAX_AREA and 0.4 <= w / h <= 2.5 and area >= 0.45 * w * h:
      out.append((sum((start + end - 1) * (end - start) for _, start, end in patch) / 2 / area,
                  sum(row * (end - start) for row, start, end in patch) / area, area))
  return out


def lamps(u, v) -> tuple[list, list]:
  """Lit red and green lamps in the color planes (half size): (x, y, area)."""
  height, width = v.shape
  top, left = round(height * TOP), round(width * LEFT)
  part = (slice(top, round(height * BOTTOM)), slice(left, round(width * RIGHT)))
  u, v = u[part], v[part].copy()  # in one piece: much faster to compare
  red, green = v > RED_V, v < GREEN_V
  for mask, most in ((red, RED_U), (green, GREEN_U)):
    mask[mask] = u[mask] < most

  def lit(mask):
    return [(x + left, y + top, area) for x, y, area in spots(mask)]

  return lit(red), lit(green)


# --- the planner's side ---
def car_ahead(radar_state) -> bool:
  lead = radar_state.leadOne
  return bool(lead.present) and lead.modelProb >= 0.5 and 0.0 < lead.dRel < CAR_AHEAD_M


def read_note(path: str = NOTE_PATH) -> int:
  """When the light turned green (monotonic ns), 0 for never."""
  try:
    with open(path, encoding="utf-8") as f:
      value = json.load(f)["green_ns"]
    return value if type(value) is int and value > 0 else 0
  except (OSError, ValueError, KeyError, TypeError):
    return 0


def write_note(green_ns: int, path: str = NOTE_PATH) -> None:
  with open(path + ".new", "w", encoding="utf-8") as f:
    json.dump({"green_ns": green_ns}, f)
  os.replace(path + ".new", path)


class GreenNotice:
  """One notice for each stop, from the note. Same form as DepartureEpisode: (kind, model_ns)."""

  def __init__(self, read=read_note):
    self.read = read
    self.used = 0      # the note that was already told, or is not worth telling
    self.notice = (0, 0)

  def step(self, *, now_ns: int, model_ns: int, drive: int, waiting: bool, ahead: bool, enabled: bool, told: bool, duration_ns: int) -> tuple[int, int]:
    """waiting: stands in a forward gear, no pedal, no left turn signal. told: the model's own notice came at this stop."""
    if not waiting or not enabled:
      self.notice = (0, 0)
      return self.notice
    if self.notice[0]:
      return self.notice if 0 <= now_ns - self.notice[1] < duration_ns else (0, 0)
    green_ns = self.read()
    if green_ns > self.used and drive < green_ns <= now_ns and not ahead:
      self.used = green_ns
      if now_ns - green_ns <= NOTE_MAX_AGE_NS and not told and drive < model_ns <= now_ns:
        self.notice = (1, model_ns)
    return self.notice


# --- the watching process ---
class Watcher:
  def __init__(self, camera, note=write_note, log=None):
    self.camera, self.note = camera, note
    self.log = log or (lambda text: None)
    self.watch = SignalWatch()
    self.ahead_since = None
    self.active = False

  def step(self, now: float, speed: float, ahead: bool) -> bool:
    """One look. False: nothing to watch now."""
    self.ahead_since = (self.ahead_since if self.ahead_since is not None else now) if ahead else None
    queue = self.ahead_since is not None and now - self.ahead_since >= 2.0
    if speed > WATCH_SPEED or queue:
      if self.active:
        self.watch.reset()
      self.active = False
      return False
    self.active = True
    planes = self.camera()
    if planes is not None and self.watch.update(now, *lamps(*planes), rolling=speed > 0.1):
      self.note(int(now * 1e9))
      self.log("green_light: red to green")
    return True


class WideCamera:
  """The newest picture of the wide camera: its two color planes, read in place."""

  def __init__(self):
    self.client = None

  def __call__(self):
    import numpy as np
    from msgq.visionipc import VisionIpcClient
    from openpilot.cereal.visionipc import VisionStreamType
    if self.client is None:
      self.client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_WIDE_ROAD, True)  # one for the whole drive: see bev_link on places
    client = self.client
    if not client.is_connected() and not client.connect(False):
      return None
    buffer = client.recv(100)
    if buffer is None or not 0 <= time.clock_gettime_ns(time.CLOCK_BOOTTIME) - client.timestamp_eof <= MAX_PICTURE_AGE_NS:
      return None
    stride, width, height, start = client.stride, client.width, client.height, client.uv_offset
    raw = np.frombuffer(buffer.data, dtype=np.uint8)
    if stride < width or raw.size < start + stride * (height // 2):
      return None
    colors = raw[start:start + stride * (height // 2)].reshape(height // 2, stride)[:, :width]
    return colors[:, 0::2], colors[:, 1::2]


def main() -> None:
  try:
    os.nice(10)
    os.sched_setaffinity(0, {0, 1, 2})  # the small cores without driving work
  except OSError:
    pass
  from openpilot.cereal import messaging
  from openpilot.common.swaglog import cloudlog
  watcher = Watcher(WideCamera(), log=cloudlog.info)
  sm = messaging.SubMaster(["carState", "radarState"])
  while True:
    started = time.monotonic()
    sm.update(0)
    looking = False
    if sm.seen["carState"] and sm.seen["radarState"] and time.monotonic() - sm.recv_time["carState"] < 1.0:
      looking = watcher.step(started, sm["carState"].vEgo, car_ahead(sm["radarState"]))
    time.sleep(max(0.05, (INTERVAL_S if looking else 0.5) - (time.monotonic() - started)))


if __name__ == "__main__":
  main()
