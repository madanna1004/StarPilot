"""CarrotPilot-style bottom-left HUD card for the large onroad view (Bolt EV comma 3, local). Display only.

One rounded, translucent black card with a white outline (CarrotPilot's hud_renderer look, 475 x 495 at the
bottom left), holding:
- top row: CPU temperature, memory use, and disk use alternating with the panda voltage, as green chips
  (a chip turns red above CPU 80 C / memory 85 % / disk 90 %);
- middle: the cruise set speed in large digits under "SET" (green while engaged, gray "--" when not set;
  2026-12-07: the current speed moved to StarPilot's top-centre current_speed widget), the gear in a green box,
  and the following distance as 1-3 bars;
- bottom row: the driving mode (EXP / CHILL / AOL / TRAF / OFF), the speed limit (NDA camera or section limit,
  labelled CAM and blinking; otherwise the NDA road limit, labelled LIMIT), and GPS (green with a fix).
While an NDA camera is ahead and the car is over its limit, the card background blinks red.

It replaces the separate current speed, cruise/MAX card and following distance widgets, which should be
switched off in the layout, and it takes over the NDA camera sign (onroad_speed_camera skips its own sign
while this card is on).

Turn it on or off with ENABLED_FILE (/data/starpilot_carrot_hud/enabled). Safety:
- Draws only through the app's Raylib binding (openpilot.starpilot.ui.raylib), never `pyray`.
- Crash guard like the speed camera widget: a "<boot id> <pid>" marker exists while the card is visible; if
  the UI restarts in the same boot and the writer is dead, the card turns itself off (DISABLED_FILE).
- ASCII text only, so no fallback font is loaded while driving. No params are written, nothing is sent.
"""

import atexit
import json
import os
import time

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.ui.onroad_card_cache import CardCache
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl

STATE_DIR = "/data/starpilot_carrot_hud"
ENABLED_FILE = os.path.join(STATE_DIR, "enabled")
MARKER_FILE = os.path.join(STATE_DIR, "drawing")
DISABLED_FILE = os.path.join(STATE_DIR, "disabled")
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
CARROT_STATE_FILE = "/dev/shm/carrot_navi.json"  # written by carrot_navi_ws (phone app guidance + speed)
CARROT_STALE_S = 3.0
CARROT_READ_EVERY_S = 0.25
CARROT_CAM_SHOW_M = 1000.0  # a point camera shows from this far out (as the NDA sign); a section while running

# Geometry on the 2160 x 1080 large screen (CarrotPilot: rect.x + 20, bottom 5 px above the content edge).
# Local 2026-12-17 (layout A, the user's choice): the card keeps only its two chip rows and sits in the bottom-left
# corner, its bottom above the horizon quick-access arrow. The set speed left the card (the MAX number by the current
# speed shows it); the gear chip and the following-distance bars moved to a small column right of the card.
CARD = (50.0, 708.0, 475.0, 268.0)
ROUNDNESS = 30.0 / 268.0
SIDE_GAP = 18.0
GEAR_BOX = (CARD[0] + CARD[2] + SIDE_GAP, CARD[1] + 4.0, 70.0, 80.0)  # x, y, w, h
BARS_TOP = GEAR_BOX[1] + GEAR_BOX[3] + 10.0  # three bars, 24 px apart, widest on top
BARS_HEIGHT = 72.0
DM_TOP = BARS_TOP + BARS_HEIGHT + 8.0  # where the driver monitor icon (saved layout) sits, under the bars
DRAWN = (CARD[0], CARD[1], GEAR_BOX[0] + GEAR_BOX[2] - CARD[0], CARD[3])  # card + side column
# Saved large-layout spot of StarPilot's driver monitor icon that puts it centred under the bars: the icon's ink is
# 68 x 92 at (x + 30, y + 17) for size 128 (measured with the layout preview, 2026-12-17). Set in the saved layout.
DM_PLACEMENT = (514, 865)
DM_INK = (DM_PLACEMENT[0] + 30.0, DM_PLACEMENT[1] + 17.0, 68.0, 92.0)
PAD = 20.0

MSG_TIMEOUT_S = 2.0
DEVICE_TIMEOUT_S = 5.0
CHIP_SWAP_S = 1.0
BLINK_HZ = 2.0

WHITE = rl.Color(255, 255, 255, 255)
GRAY = rl.Color(175, 180, 185, 255)
DIM = rl.Color(70, 75, 80, 200)
SHADOW = rl.Color(0, 0, 0, 170)
# Local 2026-12-10: card backgrounds are fully see-through (the user's choice); a dark outline keeps the text readable
OUTLINE = ((-2, -2), (2, -2), (-2, 2), (3, 3))
CARD_FILL = rl.Color(0, 0, 0, 0)
CARD_ALERT = rl.Color(255, 0, 0, 180)
GREEN = rl.Color(0, 203, 0, 255)
CHIP_CLEAR = rl.Color(0, 0, 0, 0)
CHIP_RED = rl.Color(255, 40, 40, 210)
BOX_DARK = rl.Color(0, 0, 0, 0)
BOX_ALERT = rl.Color(0, 0, 0, 170)  # behind the red camera text while the card flashes red
CAM_RED = rl.Color(255, 40, 40, 255)
CAM_YELLOW = rl.Color(255, 200, 0, 255)
LIMIT_RED = rl.Color(255, 60, 60, 255)
BLUE = rl.Color(70, 140, 255, 255)

GEARS = {"park": "P", "drive": "D", "neutral": "N", "reverse": "R", "low": "L", "brake": "B", "sport": "S",
         "eco": "E", "manumatic": "M"}


def _writer_alive(marked: list[str]) -> bool:
  if len(marked) < 2 or not marked[1].isdigit() or int(marked[1]) == os.getpid():
    return False
  try:
    os.kill(int(marked[1]), 0)
  except ProcessLookupError:
    return False
  except PermissionError:
    return True
  return True


def boot_id() -> str:
  try:
    with open(BOOT_ID_FILE) as f:
      return f.read().strip()
  except OSError:
    return ""


class _Guard:
  """Crash circuit breaker plus the on/off switch. File I/O at most every 5 s or on visibility changes."""

  def __init__(self):
    self.disabled = False
    self.enabled = False
    self.visible = False
    self._last_check = -1e9
    try:
      os.makedirs(STATE_DIR, exist_ok=True)
      if os.path.exists(MARKER_FILE):
        with open(MARKER_FILE) as f:
          marked = f.read().split()
        current = boot_id()
        if current and marked[:1] == [current] and _writer_alive(marked):
          pass  # the running UI is drawing it (this is a test or preview process)
        elif current and marked[:1] == [current]:
          os.replace(MARKER_FILE, DISABLED_FILE)
          cloudlog.error("carrot hud card disabled: previous UI exited while it was drawing")
        else:
          os.remove(MARKER_FILE)
    except OSError:
      cloudlog.exception("carrot hud card guard unavailable; staying off")
      self.disabled = True
    atexit.register(self.set_visible, False)

  def allowed(self, now: float) -> bool:
    if now - self._last_check > 5.0:
      self._last_check = now
      self.disabled = self.disabled or os.path.exists(DISABLED_FILE)
      self.enabled = os.path.exists(ENABLED_FILE)
    return self.enabled and not self.disabled

  def set_visible(self, visible: bool) -> None:
    if visible == self.visible:
      return
    self.visible = visible
    try:
      if visible:
        with open(MARKER_FILE, "w") as f:
          f.write(f"{boot_id()} {os.getpid()}")
      elif os.path.exists(MARKER_FILE):
        os.remove(MARKER_FILE)
    except OSError:
      pass


_guard = None


def _get_guard() -> _Guard:
  global _guard
  if _guard is None:
    _guard = _Guard()
  return _guard


def takes_camera_sign() -> bool:
  """onroad_speed_camera asks this: while the card is on, the camera sign moves under the clock (and also uses the
  phone app's cameras), since the card covers the sign's usual place under the MAX card."""
  try:
    return _get_guard().allowed(time.monotonic())
  except Exception:
    return False


# ---------- data (pure functions, tested without a screen) ----------

def _fresh(sm, name: str, now: float, timeout: float) -> bool:
  try:
    return name in sm.data and now - sm.recv_time[name] <= timeout
  except Exception:
    return False


def gear_letter(sm, now: float) -> str:
  if not _fresh(sm, "carState", now, MSG_TIMEOUT_S):
    return "-"
  return GEARS.get(str(sm["carState"].gearShifter), "-")


# The car's 12 V comes from peripheralState (the comma's own supply sensor). On this comma 3 the dos panda's
# pandaStates.voltage reads ~0.2 V, so it is never used. The UI's SubMaster has no peripheralState, so the card
# keeps its own subscriber, polled without blocking at most once a second.
VOLT_RANGE = (6.0, 16.0)
_periph = {"sm": None, "failed": False, "polled": -1e9}


def _own_peripheral_mv(now: float) -> float | None:
  if _periph["failed"]:
    return None
  try:
    if _periph["sm"] is None:
      import openpilot.cereal.messaging as messaging
      _periph["sm"] = messaging.SubMaster(["peripheralState"])
    psm = _periph["sm"]
    if now - _periph["polled"] >= 1.0:
      _periph["polled"] = now
      psm.update(0)
    if psm.recv_frame["peripheralState"] > 0 and psm.alive["peripheralState"]:
      return float(psm["peripheralState"].voltage)
  except Exception:
    _periph["failed"] = True
    cloudlog.exception("carrot hud card: peripheralState unavailable; VOLT chip off")
  return None


def battery_volts(sm, now: float) -> float | None:
  """Car 12 V in volts, or None when unknown or implausible."""
  if _fresh(sm, "peripheralState", now, MSG_TIMEOUT_S):
    mv = float(sm["peripheralState"].voltage)
  else:
    mv = _own_peripheral_mv(now)
  if mv is None:
    return None
  volt = mv / 1000.0
  return volt if VOLT_RANGE[0] <= volt <= VOLT_RANGE[1] else None


def device_chips(sm, now: float) -> list[tuple[str, str, bool]]:
  """[(label, value, alarm)] for CPU / MEM / DISK-or-VOLT; values '--' when deviceState is stale."""
  if not _fresh(sm, "deviceState", now, DEVICE_TIMEOUT_S):
    return [("CPU", "--", False), ("MEM", "--", False), ("DISK", "--", False)]
  dev = sm["deviceState"]
  temps = [float(t) for t in dev.cpuTempC]
  cpu = sum(temps) / len(temps) if temps else 0.0
  mem = float(dev.memoryUsagePercent)
  chips = [("CPU", f"{cpu:.0f}C", cpu > 80.0), ("MEM", f"{mem:.0f}%", mem > 85.0)]
  volt = battery_volts(sm, now)
  if volt is not None and int(now / CHIP_SWAP_S) % 2:
    chips.append(("VOLT", f"{volt:.1f}", volt < 11.8))
  else:
    disk = 100.0 - float(dev.freeSpacePercent)
    chips.append(("DISK", f"{disk:.0f}%", disk > 90.0))
  return chips


def gps_fix(sm, now: float) -> bool:
  for name in ("gpsLocationExternal", "gpsLocation"):
    if _fresh(sm, name, now, MSG_TIMEOUT_S) and bool(sm[name].hasFix):
      return True
  return False


_carrot = {"read_at": -1e9, "mtime": None, "data": None}


def carrot_speed(now: float) -> dict:
  """The phone's 'speed' data from the receiver's state file, {} when missing or stale. File read at most 4x/s."""
  if now - _carrot["read_at"] >= CARROT_READ_EVERY_S:
    _carrot["read_at"] = now
    try:
      mtime = os.stat(CARROT_STATE_FILE).st_mtime_ns
      if mtime != _carrot["mtime"]:
        with open(CARROT_STATE_FILE, encoding="utf-8") as f:
          _carrot["data"] = json.load(f)
        _carrot["mtime"] = mtime
    except (OSError, ValueError):
      _carrot["data"], _carrot["mtime"] = None, None
  data = _carrot["data"]
  try:
    if not isinstance(data, dict) or not 0 <= now - float(data["mono"]) <= CARROT_STALE_S:
      return {}
  except (KeyError, TypeError, ValueError):
    return {}
  speed = data.get("speed")
  return speed if isinstance(speed, dict) else {}


def _carrot_camera(speed: dict):
  """(limit_kph, distance_m, is_section) of the phone's nearest speed enforcement, or None."""
  try:
    limit, distance = int(speed["cam_limit_kph"]), float(speed.get("cam_distance_m", 0))
  except (KeyError, TypeError, ValueError):
    return None
  section = bool(speed.get("cam_section"))
  if not 0 < limit <= 200 or (not section and not 0 < distance <= CARROT_CAM_SHOW_M):
    return None
  return limit, distance, section


def phone_camera(sm, now: float):
  """The phone's camera as onroad_speed_camera.camera_state returns NDA's: (limit, distance, is_section, speed_kph)."""
  cam = _carrot_camera(carrot_speed(now))
  if cam is None:
    return None
  speed_kph = max(float(sm["carState"].vEgo), 0.0) * 3.6 if _fresh(sm, "carState", now, MSG_TIMEOUT_S) else 0.0
  return float(cam[0]), cam[1], cam[2], speed_kph


def limit_info(sm, now: float, speed_kph: float):
  """(label, value_kph, None, over) or None: the road limit (NDA, else the phone app).

  Local 2026-12-07: cameras and sections are no longer shown here; onroad_speed_camera draws them as a round sign
  under the clock while this card is on."""
  phone = carrot_speed(now)
  if _fresh(sm, "naviData", now, MSG_TIMEOUT_S):
    navi = sm["naviData"]
    road = int(navi.roadLimitSpeed)
    if navi.active and 0 < road < 200:
      return "LIMIT", road, None, speed_kph > road + 2
  road = phone.get("road_limit_kph")
  if isinstance(road, int) and 10 <= road <= 200:
    return "LIMIT", road, None, speed_kph > road + 2
  return None


def camera_overspeed(sm, now: float) -> bool:
  """Local 2026-12-10: the card flashes red with the camera sign: same camera (NDA, else the phone app), over its limit.
  The rounded speed counts, so it does not flicker while the car holds the limit."""
  try:
    from openpilot.starpilot.ui.onroad_speed_camera import camera_state
    cam = camera_state(sm, now) or phone_camera(sm, now)
    return cam is not None and round(cam[3]) > cam[0]
  except Exception:
    return False


def mode_text(state) -> tuple[str, object]:
  try:
    from openpilot.starpilot.ui.onroad import driving_mode_description
    text = driving_mode_description(state)
  except Exception:
    return "--", GRAY
  table = (("Experimental", "EXP", rl.Color(255, 150, 60, 255)), ("Chill", "CHILL", GREEN),
           ("Traffic", "TRAF", rl.Color(230, 60, 70, 255)), ("Switchback", "SWB", rl.Color(160, 120, 230, 255)),
           ("Override", "OVR", GRAY), ("Always On", "AOL", rl.Color(10, 200, 195, 255)),
           ("AOL Armed", "AOL", GRAY), ("Stock", "STOCK", GRAY), ("Disengaged", "OFF", GRAY))
  for key, short, color in table:
    if key in text:
      return short, color
  return text.split()[0][:5].upper(), GRAY


def speed_values(state, sm, now: float) -> tuple[str, str, bool, float]:
  """(current speed text, set speed text, set speed active, current speed kph)."""
  factor = 3.6 if getattr(state, "metric", True) else 2.2369362921
  speed_mps = getattr(state, "display_speed_mps", None)
  if speed_mps is None and _fresh(sm, "carState", now, MSG_TIMEOUT_S):
    speed_mps = float(sm["carState"].vEgo)
  speed_mps = max(float(speed_mps or 0.0), 0.0)
  speed = str(round(speed_mps * factor))
  cruise_kph = getattr(state, "cruise_kph", None)
  active = bool(getattr(state, "longitudinal_active", False)) and cruise_kph is not None and 0 < cruise_kph < 250
  if cruise_kph is not None and 0 < cruise_kph < 250:
    set_text = str(round(cruise_kph if getattr(state, "metric", True) else cruise_kph / 1.609344))
  else:
    set_text = "--"
  return speed, set_text, active, speed_mps * 3.6


def visible_for(state) -> bool:
  try:
    from openpilot.starpilot.ui.onroad_state import AlertSize
    if state.alert.size == AlertSize.FULL or getattr(state, "reverse_driver_camera", False):
      return False
  except Exception:
    pass
  return True


# ---------- drawing ----------

def _rect(x, y, w, h):
  return rl.Rectangle(float(x), float(y), float(w), float(h))


def _box(x, y, w, h, fill, outline=WHITE, thick=2.0, roundness=0.25):
  if fill.a:
    rl.draw_rectangle_rounded(_rect(x, y, w, h), roundness, 8, fill)
  if outline is not None:
    rl.draw_rectangle_rounded_lines_ex(_rect(x, y, w, h), roundness, 8, thick, outline)


def _text_center(fonts, text, role, size, cx, cy, color, shadow=True):
  """Draw text with its ink centred on (cx, cy)."""
  width = fonts.measure(text, role, size).width
  top, bottom = fonts.vertical_ink(text, role, size)
  x = cx - width / 2
  y = cy - (top + bottom) / 2
  for dx, dy in OUTLINE:  # every label: there is no fill behind it any more
    fonts.draw(text, role, size, round(x) + dx, round(y) + dy, SHADOW)
  fonts.draw(text, role, size, round(x), round(y), color)


def _fit(fonts, text, role, size, max_width):
  width = fonts.measure(text, role, size).width
  return size if width <= max_width else max(10, int(size * max_width / width))


def card_content(state, sm, now: float) -> tuple:
  """Everything the card shows, as a hashable tuple (the card cache repaints only when it changes)."""
  _, _, _, speed_kph = speed_values(state, sm, now)
  limit = limit_info(sm, now, speed_kph)
  blink = int(now * BLINK_HZ * 2) % 2 == 0
  overspeed = camera_overspeed(sm, now)
  chips = tuple(tuple(chip) for chip in device_chips(sm, now))
  if limit is not None:
    limit = tuple(limit)
  # the blink phase only matters while something blinks
  blinking = overspeed or any(alarm for _, _, alarm in chips) or (limit is not None and limit[0] == "CAM")
  mode, mode_color = mode_text(state)
  bars = max(0, min(3, int(getattr(state, "personality", 1)) + 1))
  mode_color = (mode_color.r, mode_color.g, mode_color.b, mode_color.a)  # a plain tuple: hashable and comparable
  return (limit, blink if blinking else False, overspeed, chips, gear_letter(sm, now), bars, mode, mode_color,
          gps_fix(sm, now))


def draw_card(fonts, state, sm, now: float) -> None:
  paint_card(fonts, card_content(state, sm, now))


def paint_card(fonts, content: tuple) -> None:
  limit, blink, overspeed, chips, gear, bars, mode, mode_color, fix = content
  mode_color = rl.Color(*mode_color)
  x0, y0, w, h = CARD
  alert = blink and overspeed
  _box(x0, y0, w, h, CARD_ALERT if alert else CARD_FILL, WHITE, 2.0, ROUNDNESS)

  # Row A: device chips (3 x 135 x 90)
  chip_w, chip_h, chip_gap = 135.0, 90.0, 15.0
  cy0 = y0 + PAD
  for i, (label, value, alarm) in enumerate(chips):
    cx = x0 + PAD + i * (chip_w + chip_gap)
    _box(cx, cy0, chip_w, chip_h, CHIP_RED if alarm and blink else CHIP_CLEAR, GREEN, 3.0, 0.3)
    _text_center(fonts, label, FontRole.SEMI_BOLD, 22, cx + chip_w / 2, cy0 + 24, WHITE, shadow=False)
    _text_center(fonts, value, FontRole.BOLD, 36, cx + chip_w / 2, cy0 + 62, WHITE, shadow=False)

  # Side column right of the card: gear chip, then the following-distance bars (layout A, 2026-12-17)
  gx, gy, gw, gh = GEAR_BOX
  _box(gx, gy, gw, gh, GREEN if gear == "D" else BOX_DARK, WHITE, 2.0, 0.25)
  _text_center(fonts, gear, FontRole.BOLD, 52, gx + gw / 2, gy + gh / 2, WHITE, shadow=False)
  for i in range(3):
    by = BARS_TOP + BARS_HEIGHT - (i + 1) * 24 + 4
    bw = 30 + i * 14
    _box(gx + gw - bw, by, bw, 16, GREEN if i < bars else DIM, None, roundness=0.4)

  # Row C: mode / limit / GPS boxes
  top_c = y0 + h - PAD - 95            # 930
  box_w, box_h, box_gap = 135.0, 95.0, 15.0
  bx = x0 + PAD
  _box(bx, top_c, box_w, box_h, BOX_DARK, WHITE, 2.0, 0.25)
  _text_center(fonts, "MODE", FontRole.SEMI_BOLD, 20, bx + box_w / 2, top_c + 20, GRAY, shadow=False)
  _text_center(fonts, mode, FontRole.BOLD, _fit(fonts, mode, FontRole.BOLD, 40, box_w - 16), bx + box_w / 2, top_c + 60,
               mode_color, shadow=False)

  bx += box_w + box_gap
  if limit is None:
    _box(bx, top_c, box_w, box_h, BOX_DARK, WHITE, 2.0, 0.25)
    _text_center(fonts, "LIMIT", FontRole.SEMI_BOLD, 20, bx + box_w / 2, top_c + 20, GRAY, shadow=False)
    _text_center(fonts, "--", FontRole.BOLD, 40, bx + box_w / 2, top_c + 60, GRAY, shadow=False)
  else:
    label, value, distance, over = limit
    if label == "CAM":
      edge = CAM_RED if blink else CAM_YELLOW
      dist = f"{distance / 1000:.1f}km" if distance >= 1000 else f"{int(round(distance))}m"
      _box(bx, top_c, box_w, box_h, BOX_ALERT if alert else BOX_DARK, edge, 4.0, 0.25)
      _text_center(fonts, f"CAM {dist}", FontRole.SEMI_BOLD, _fit(fonts, f"CAM {dist}", FontRole.SEMI_BOLD, 20, box_w - 12),
                   bx + box_w / 2, top_c + 20, edge, shadow=False)
    else:
      _box(bx, top_c, box_w, box_h, BOX_ALERT if alert else BOX_DARK, WHITE, 2.0, 0.25)
      _text_center(fonts, "LIMIT", FontRole.SEMI_BOLD, 20, bx + box_w / 2, top_c + 20, GRAY, shadow=False)
    _text_center(fonts, str(value), FontRole.BOLD, 46, bx + box_w / 2, top_c + 62, LIMIT_RED if over else WHITE, shadow=False)

  bx += box_w + box_gap
  _box(bx, top_c, box_w, box_h, BOX_DARK, WHITE, 2.0, 0.25)
  _text_center(fonts, "GPS", FontRole.BOLD, 40, bx + box_w / 2, top_c + box_h / 2, GREEN if fix else GRAY, shadow=False)


_cache = CardCache("carrot hud")
CACHE_BOX = (DRAWN[0] - 6, DRAWN[1] - 6, DRAWN[2] + 12, DRAWN[3] + 12)  # the 2 px outline reaches past the card edge

last_rect = None  # (x, y, w, h) drawn last frame, None when hidden: onroad_alerts keeps lane-change text clear of it

# Local 2026-12-17: the paddle5 05a98e7 horizon layout draws a quick-access arrow at the bottom-left corner of the road
# (content x + 21, bottom - 61, 43 px). The card now ends above it (layout A); the shell still skips the arrow if the
# card ever covers that spot. Tapping the corner opens quick access either way.
QUICK_ACCESS_ARROW = (51.0, 989.0, 43.0, 43.0)


def covers_corner_hint() -> bool:
  """Whether the card was drawn last frame over the spot of the quick-access arrow."""
  if last_rect is None:
    return False
  x, y, w, h = last_rect
  ax, ay, aw, ah = QUICK_ACCESS_ARROW
  return x < ax + aw and ax < x + w and y < ay + ah and ay < y + h


# Local 2026-12-17: paddle5 05a98e7 moved the model source (chestnut) icon to viewport - 367, 920, which is inside the
# navigation card's trip line on this layout. It sits left of the steering wheel, level with it (the user's choice), so
# the map below can grow up to the wheel.
MODEL_SOURCE_SCALE = 0.5  # upstream 104/180
MODEL_SOURCE_Y = 171.0  # the wheel's centre height
MODEL_SOURCE_FROM_RIGHT = 324.0  # icon right edge 8 px left of the wheel widget box (its ink is 44 px further right)

# Saved large-layout spot of the map (the user's choice, 2026-12-17): 710 x 458 from under the wheel down to the
# navigation card, about 1.6 times the old 560 x 360. On screen x is 300 more on the 2160 viewport (anchor shift 1).
NAV_MAP_PLACEMENT = {"x": 1080, "y": 240, "width": 710, "height": 458}


def model_source_origin(viewport_width: float) -> tuple[float, float]:
  """Screen point of the icon centre (the icon is drawn centred on the local origin)."""
  return float(viewport_width) - MODEL_SOURCE_FROM_RIGHT, MODEL_SOURCE_Y


def model_source_box(viewport_width: float, icon_w: float = 225.0, icon_h: float = 132.0) -> tuple[float, float, float, float]:
  """Screen box of the icon (widest artwork), for layout checks."""
  cx, cy = model_source_origin(viewport_width)
  s = MODEL_SOURCE_SCALE
  return cx + (90.0 - icon_w) * s, cy - icon_h / 2 * s, icon_w * s, icon_h * s


def render_carrot_hud(fonts, content, sm, state=None) -> None:
  global last_rect
  now = time.monotonic()
  guard = _get_guard()
  if not guard.allowed(now) or state is None or not visible_for(state):
    last_rect = None
    guard.set_visible(False)
    return
  guard.set_visible(True)
  last_rect = DRAWN
  content = card_content(state, sm, now)
  _cache.draw(content, CACHE_BOX, lambda: paint_card(fonts, content))
