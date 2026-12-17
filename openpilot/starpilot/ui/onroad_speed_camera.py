"""NDA (road-limit v2) speed camera widget for the large onroad view. Display only.

Placed under the MAX / speed-limit card, centered on the MAX column (it follows the card if it is moved in
onroad customization): a square speed-limit sign with the camera or section limit, and the remaining
distance in large white text below it. The ring turns amber above 85% of the limit (the threshold
selfdrived warns at) and pulses red above the limit. A running section shows two bars before the distance.

Safety:
- Draws only through the app's own Raylib binding (openpilot.starpilot.ui.raylib). The standalone
  `pyray` package is a separate Raylib copy with no window; drawing through it segfaults the UI.
- Self-disables after a UI crash that happened while it was on screen: a marker file (holding the kernel
  boot id) exists only while the widget is visible, and is removed on a clean exit. If the UI starts in the
  same boot and finds the marker, the previous UI process died mid-draw, so the widget turns itself off
  until DISABLED_FILE is deleted. A marker from an earlier boot means the device lost power or rebooted
  (e.g. ignition off cuts power), which is not a widget fault, so it is just cleared.
- Text is ASCII only (digits, "m", "km") so no fallback font is loaded while driving.
"""

import atexit
import os
import time

from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.navi_camera import nda_enforced_limit
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl

STATE_DIR = "/data/starpilot_speed_camera"
MARKER_FILE = os.path.join(STATE_DIR, "drawing")
DISABLED_FILE = os.path.join(STATE_DIR, "disabled")

NAVI_DATA_TIMEOUT_S = 2.0
SHOW_DISTANCE_M = 1000.0  # show a camera from this far out; sections show while running

# Layout (large profile, 2160x1080). Anchored to the MAX / speed-limit card.
DEFAULT_CARD = (88.0, 75.0)  # stock placement of 'cruise_limits'
MAX_CENTER_DX = 92.0         # MAX column center inside the card (draw_set_speed uses rect.x + 92)
CARD_GAP = 30.0
SET_STATUS_HALF_HEIGHT = 26.0  # half the OVERRIDE label height at large scale (measured ink ends ~y+240)
SET_COLUMN_FALLBACK = 245.0    # SET column extent below the card top if the constants can't be read
SIGN_RADIUS = 80
RING_WIDTH = 15
LIMIT_TEXT_SIZE = 84
LIMIT_TEXT_SIZE_3 = 64
DIST_TEXT_SIZE = 64
DIST_GAP = 14

WHITE = rl.Color(255, 255, 255, 255)
BLACK = rl.Color(20, 20, 20, 255)
SHADOW = rl.Color(0, 0, 0, 170)
RING_NORMAL = rl.Color(225, 30, 35, 255)
RING_WARN = rl.Color(255, 170, 0, 255)
# Pulse frames precomputed once: no per-frame struct construction.
RING_OVER = tuple(rl.Color(255, 40, 40, a) for a in (255, 235, 205, 170, 140, 170, 205, 235))


# 2026-12-11: a thick even outline (all eight directions) so white text stays readable on a bright sky
def _ring(px: int) -> tuple:
  d = round(px * 0.7)
  return ((px, 0), (-px, 0), (0, px), (0, -px), (d, d), (d, -d), (-d, d), (-d, -d))


OUTLINE_LARGE, OUTLINE_SMALL = _ring(5), _ring(3)
OUTLINE_LARGE_FROM = 60  # text size


BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"


def _writer_alive(marked: list[str]) -> bool:
  """Whether the process that wrote the marker ("<boot id> <pid>") is still running, i.e. it did not crash.
  Another process importing this module (a test, a preview) must not mistake the live UI's marker for a crash."""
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
  """Crash circuit breaker. File I/O happens only when visibility changes, never per frame."""

  def __init__(self):
    self.disabled = False
    self.visible = False
    self._last_check = 0.0
    try:
      os.makedirs(STATE_DIR, exist_ok=True)
      if os.path.exists(MARKER_FILE):
        with open(MARKER_FILE) as f:
          marked = f.read().split()
        current = boot_id()
        if current and marked[:1] == [current] and _writer_alive(marked):
          pass  # another live process (the running UI) is drawing it: not a crash, leave its marker alone
        elif current and marked[:1] == [current]:
          # Same boot: the previous UI process died while this widget was on screen.
          os.replace(MARKER_FILE, DISABLED_FILE)
          cloudlog.error("speed camera widget disabled: previous UI exited while it was drawing")
        else:
          # Earlier boot: power loss / reboot while visible, not a widget fault.
          os.remove(MARKER_FILE)
          cloudlog.warning("speed camera widget: cleared marker left by a power loss or reboot")
      self.disabled = os.path.exists(DISABLED_FILE)
    except OSError:
      cloudlog.exception("speed camera widget guard unavailable; staying off")
      self.disabled = True
    atexit.register(self.set_visible, False)

  def allowed(self, now: float) -> bool:
    if now - self._last_check > 5.0:  # lets a user re-enable by deleting DISABLED_FILE
      self._last_check = now
      self.disabled = os.path.exists(DISABLED_FILE)
    return not self.disabled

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


_guard = _Guard()


def camera_state(sm, now: float):
  """Return (limit_kph, distance_m, is_section, speed_kph) or None when nothing should be shown."""
  if "naviData" not in sm.data or now - sm.recv_time["naviData"] > NAVI_DATA_TIMEOUT_S:
    return None
  navi = sm["naviData"]
  if not navi.active:
    return None
  limit, distance = nda_enforced_limit(navi, cam_max_distance_m=SHOW_DISTANCE_M)
  if limit <= 0:
    return None
  is_section = not (float(navi.camLimitSpeed) == limit and float(navi.camLimitSpeedLeftDist) == distance)
  speed_kph = 0.0
  if "carState" in sm.data:
    speed_kph = max(float(sm["carState"].vEgo), 0.0) * 3.6
  return limit, distance, is_section, speed_kph


def distance_text(distance_m: float) -> str:
  if distance_m >= 1000:
    return f"{distance_m / 1000:.1f}km"
  return f"{int(round(distance_m))}m"


def ring_color(speed_kph: float, limit_kph: float, now: float):
  if speed_kph > limit_kph:
    return RING_OVER[int(now * 16) % len(RING_OVER)]
  if speed_kph > limit_kph * 0.85:
    return RING_WARN
  return RING_NORMAL


def _card_mode(state) -> str | None:
  """The speed card's current mode ('split', 'limit_only', 'max_only', 'hidden'), as the card itself resolves it."""
  try:
    from openpilot.starpilot.ui.unified_speed_presentation import resolve_unified_speed
    return str(resolve_unified_speed(state).mode)
  except Exception:
    return None


def set_column_extent() -> float:
  """How far below the card top the SET column draws, whatever the card mode: its number and the OVERRIDE
  status row (SET_STATUS_ROW) are placed at fixed rows, so a short 'max_only' card still draws down to here."""
  try:
    from openpilot.starpilot.ui.large_speed_geometry import LARGE_SIGN_SCALE
    from openpilot.starpilot.ui.speed_limit_widget import SET_STATUS_ROW
    return float(SET_STATUS_ROW) * LARGE_SIGN_SCALE + SET_STATUS_HALF_HEIGHT
  except Exception:
    return SET_COLUMN_FALLBACK


def anchor(state) -> tuple[float, float]:
  """Sign center: directly under the speed card as drawn right now, on the MAX column, never over the SET
  number or its OVERRIDE status row. Falls back to the stock card position and full card height."""
  from openpilot.starpilot.ui.large_speed_geometry import CARD_HEIGHT, GAP, SOURCE_ROW_HEIGHT, SOURCE_TOP, card_height
  x, y = DEFAULT_CARD
  bottom = y + CARD_HEIGHT
  try:
    from openpilot.starpilot.ui.onroad_customization import placement
    doc = state.customization
    saved = placement(doc, "large", "cruise_limits")
    x, y = float(saved["x"]), float(saved["y"])
    mode = _card_mode(state)
    if mode == "hidden":
      bottom = y  # nothing drawn: take the card's place
    else:
      height = card_height(mode) if mode in ("split", "limit_only", "max_only") else CARD_HEIGHT
      if mode != "limit_only":  # SET column is drawn: clear its number and status row
        height = max(height, set_column_extent())
      bottom = y + height
      if doc.get("speedSources") is True:
        bottom = y + max(height, SOURCE_TOP) + (GAP if doc.get("speedSourcesCard") is True else 0) + SOURCE_ROW_HEIGHT
  except Exception:
    x, y = DEFAULT_CARD
    bottom = y + CARD_HEIGHT
  return x + MAX_CENTER_DX, bottom + CARD_GAP + SIGN_RADIUS


# Local 2026-12-07: while the CarrotPilot-style HUD card is on, the sign sits under the clock, with the distance
# and what it is ("과속 카메라" / "구간 단속") to its right. Kept above the HUD card (y 550).
# 2026-12-10: 1.3x larger at the user's request (radius 70 -> 91), centred between the clock and the HUD card.
CLOCK_SIGN_RADIUS = 91
CLOCK_RING_WIDTH = 17
CLOCK_OUTLINE_WIDTH = 5  # 2026-12-07: concentric dark outline instead of an offset shadow
CLOCK_LIMIT_SIZE, CLOCK_LIMIT_SIZE_3 = 94, 69
CLOCK_DIST_SIZE = 83
CLOCK_LABEL_SIZE = 39
CLOCK_GAP = 8.0
SPEED_GAP = 8.0  # between the bottom of the current-speed widget and the sign
TEXT_GAP = 22.0  # between the sign and its distance text


def speed_anchor(state) -> tuple[float, float]:
  """Centre x and bottom y of the current-speed widget (layout A, 2026-12-17: the sign sits right under the speed)."""
  cx, bottom = 1080.0, 250.0
  try:
    from openpilot.starpilot.ui.onroad_customization import ANCHOR_SHIFT, placement, widget_size
    doc = state.customization
    shift = float(getattr(state, "viewport_width", 2160.0)) - 1860.0
    speed = placement(doc, "large", "current_speed")
    width, height = widget_size(doc, "large", "current_speed")
    if speed["enabled"]:
      cx = float(speed["x"]) + shift * ANCHOR_SHIFT.get("current_speed", 0) + width / 2
      bottom = float(speed["y"]) + height
  except Exception:
    pass
  return cx, bottom


def sign_center(state, text_width: float) -> tuple[float, float]:
  """Centre of the square sign; the sign and its text are centred as one group under the speed."""
  cx, bottom = speed_anchor(state)
  group = 2 * CLOCK_SIGN_RADIUS + TEXT_GAP + text_width
  return cx - group / 2 + CLOCK_SIGN_RADIUS, bottom + SPEED_GAP + CLOCK_SIGN_RADIUS


def _draw_under_clock(fonts, state, limit: float, distance: float, is_section: bool, speed_kph: float, now: float) -> None:
  label = "구간 단속" if is_section else "과속 카메라"
  dist = distance_text(distance)
  text_width = max(fonts.measure(dist, FontRole.BOLD, CLOCK_DIST_SIZE).width,
                   fonts.measure(label, FontRole.SEMI_BOLD, CLOCK_LABEL_SIZE).width)
  cx, cy = sign_center(state, text_width)
  r = CLOCK_SIGN_RADIUS
  _square(cx, cy, r, SHADOW, SIGN_CORNER)
  _square(cx, cy, r - CLOCK_OUTLINE_WIDTH, ring_color(speed_kph, limit, now), SIGN_CORNER - CLOCK_OUTLINE_WIDTH)
  _square(cx, cy, r - CLOCK_OUTLINE_WIDTH - CLOCK_RING_WIDTH, WHITE, SIGN_CORNER - CLOCK_OUTLINE_WIDTH - CLOCK_RING_WIDTH)
  limit_text = str(int(round(limit)))
  size = CLOCK_LIMIT_SIZE if len(limit_text) < 3 else CLOCK_LIMIT_SIZE_3
  left, right = fonts.horizontal_ink(limit_text, FontRole.BOLD, size)
  top, bottom = fonts.vertical_ink(limit_text, FontRole.BOLD, size)
  fonts.draw(limit_text, FontRole.BOLD, size, round(cx - (left + right) / 2), round(cy - (top + bottom) / 2), BLACK)
  x = cx + r + TEXT_GAP
  top = cy - (CLOCK_DIST_SIZE + 6 + CLOCK_LABEL_SIZE) / 2
  _text(fonts, dist, CLOCK_DIST_SIZE, x, top, WHITE)
  y = top + CLOCK_DIST_SIZE + 6
  _text(fonts, label, CLOCK_LABEL_SIZE, x, y, WHITE, FontRole.SEMI_BOLD)


# 2026-12-11: the sign is a white square with slightly rounded corners (the user's choice), as wide as the circle was.
SIGN_CORNER = 30  # corner radius of the outermost square; the inner ones follow it concentrically


def _square(x: float, y: float, half: float, color, corner: float) -> None:
  rect = rl.Rectangle(float(round(x - half)), float(round(y - half)), float(round(half * 2)), float(round(half * 2)))
  rl.draw_rectangle_rounded(rect, max(corner, 0.0) / half, 16, color)


def _text(fonts, text: str, size: int, x: float, y: float, color, role=FontRole.BOLD) -> None:
  for dx, dy in OUTLINE_LARGE if size >= OUTLINE_LARGE_FROM else OUTLINE_SMALL:
    fonts.draw(text, role, size, round(x) + dx, round(y) + dy, SHADOW)
  fonts.draw(text, role, size, round(x), round(y), color)


def render_speed_camera(fonts, content, sm, state=None) -> None:
  now = time.monotonic()
  if not _guard.allowed(now):
    _guard.set_visible(False)
    return
  cam = camera_state(sm, now)
  under_clock = False
  try:  # Local: while the CarrotPilot-style HUD card is on, the sign goes under the clock and also takes the phone's cameras
    from openpilot.starpilot.ui.onroad_carrot_hud import phone_camera, takes_camera_sign, visible_for
    if takes_camera_sign():
      under_clock = True
      if cam is None:
        cam = phone_camera(sm, now)
      if state is None or not visible_for(state):
        cam = None
  except Exception:
    pass
  if cam is None:
    _guard.set_visible(False)
    return
  _guard.set_visible(True)
  limit, distance, is_section, speed_kph = cam
  if under_clock:
    _draw_under_clock(fonts, state, limit, distance, is_section, speed_kph, now)
    return
  cx, cy = anchor(state)

  # speed-limit sign
  _square(cx + 3, cy + 4, SIGN_RADIUS + 2, SHADOW, SIGN_CORNER)
  _square(cx, cy, SIGN_RADIUS, ring_color(speed_kph, limit, now), SIGN_CORNER)
  _square(cx, cy, SIGN_RADIUS - RING_WIDTH, WHITE, SIGN_CORNER - RING_WIDTH)
  limit_text = str(int(round(limit)))
  size = LIMIT_TEXT_SIZE if len(limit_text) < 3 else LIMIT_TEXT_SIZE_3
  w = fonts.measure(limit_text, FontRole.BOLD, size).width
  fonts.draw(limit_text, FontRole.BOLD, size, round(cx - w / 2), round(cy - size / 2), BLACK)

  # remaining distance below the sign, large white text like the stock HUD
  label = distance_text(distance)
  label_w = fonts.measure(label, FontRole.BOLD, DIST_TEXT_SIZE).width
  bar_w = 9.0
  glyph_w = bar_w * 3 + 12 if is_section else 0.0
  left = cx - (label_w + glyph_w) / 2
  top = cy + SIGN_RADIUS + DIST_GAP
  if is_section:
    h = DIST_TEXT_SIZE * 0.62
    by = top + (DIST_TEXT_SIZE - h) / 2
    for bx in (left, left + bar_w * 2):
      rl.draw_rectangle_rec(rl.Rectangle(float(bx + 3), float(by + 3), bar_w, float(h)), SHADOW)
      rl.draw_rectangle_rec(rl.Rectangle(float(bx), float(by), bar_w, float(h)), WHITE)
  _text(fonts, label, DIST_TEXT_SIZE, left + glyph_w, top, WHITE)
