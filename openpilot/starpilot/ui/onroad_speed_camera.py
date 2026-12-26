"""Speed camera widget for the large onroad view. Display only.

The camera comes from NDA (road-limit v2, naviData) or else from the phone app (TMAP through carrot_navi_ws).
A square speed-limit sign with the camera or section limit, centered with its text under the current speed
(follows that widget if it is moved in onroad customization), and to its right the remaining distance and
"과속 카메라" / "구간 단속". The ring turns amber above 85% of the limit (the threshold selfdrived warns at) and
pulses red above the limit.

Local 2026-12-22: always under the current speed. Its old place under the MAX / speed-limit card raised
ImportError on every frame once upstream dropped SOURCE_TOP / card_height from large_speed_geometry (so the sign
never showed without the HUD card), and it lay under the phone navigation card, which is drawn after it.

Safety:
- Draws only through the app's own Raylib binding (openpilot.starpilot.ui.raylib). The standalone
  `pyray` package is a separate Raylib copy with no window; drawing through it segfaults the UI.
- Self-disables after a UI crash that happened while it was on screen: a marker file (holding the kernel
  boot id) exists only while the widget is visible, and is removed on a clean exit. If the UI starts in the
  same boot and finds the marker, the previous UI process died mid-draw, so the widget turns itself off
  until DISABLED_FILE is deleted. A marker from an earlier boot means the device lost power or rebooted
  (e.g. ignition off cuts power), which is not a widget fault, so it is just cleared.
- The Korean label's letters are all in the UI's Korean translations, so its font atlas holds them from the
  start and no atlas rebuild happens while driving (test_screen_layout checks this).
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
  """Centre x and bottom y of the current-speed widget (layout A, 2026-12-17: the sign sits right under the speed).
  The widget moves with the wider road only when centered (widget_anchor_shift, as the widget itself places it)."""
  cx, bottom = 1080.0, 250.0
  try:
    from openpilot.starpilot.ui.onroad_customization import placement, widget_anchor_shift, widget_size
    doc = state.customization
    shift = float(getattr(state, "viewport_width", 2160.0)) - 1860.0
    speed = placement(doc, "large", "current_speed")
    width, height = widget_size(doc, "large", "current_speed")
    if speed["enabled"]:
      cx = float(speed["x"]) + shift * widget_anchor_shift(doc, "current_speed") + width / 2
      bottom = float(speed["y"]) + height
  except Exception:
    pass
  return cx, bottom


def current_camera(sm, state, now: float):
  """The camera to show, as camera_state returns it: NDA's, else the phone app's; None while a full alert or the
  reversing camera is up."""
  cam = camera_state(sm, now)
  try:
    from openpilot.starpilot.ui.onroad_carrot_hud import phone_camera, visible_for
    if cam is None:
      cam = phone_camera(sm, now)
    if state is None or not visible_for(state):
      return None
  except Exception:
    pass
  return cam


def sign_center(state, text_width: float) -> tuple[float, float]:
  """Centre of the square sign; the sign and its text are centered as one group under the speed."""
  cx, bottom = speed_anchor(state)
  group = 2 * CLOCK_SIGN_RADIUS + TEXT_GAP + text_width
  return cx - group / 2 + CLOCK_SIGN_RADIUS, bottom + SPEED_GAP + CLOCK_SIGN_RADIUS


def _draw_under_speed(fonts, state, limit: float, distance: float, is_section: bool, speed_kph: float, now: float) -> None:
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
  cam = current_camera(sm, state, now)
  if cam is None:
    _guard.set_visible(False)
    return
  _guard.set_visible(True)
  limit, distance, is_section, speed_kph = cam
  _draw_under_speed(fonts, state, limit, distance, is_section, speed_kph, now)
