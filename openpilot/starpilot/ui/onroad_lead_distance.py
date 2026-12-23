"""Lead-car distance card for the large onroad view (Bolt EV comma 3, 2026-12-07). Display only.

Replaces the stopped timer (its layout entry is switched off; this card sits in the left part of that area).
Data: radarState.leadOne from the UI's SubMaster. On the 2019 Bolt there is no front radar, so the distance is
the vision model's estimate. Nothing here feeds back into control.

Card: "앞차" + distance in whole metres (2026-12-23: 5 m steps from 30 m on kept one number up for 7.5 s, which
looked like a frozen screen), and one line underneath:
  moving   - closing/opening speed (or "같은 속도") and the time gap in seconds
  stopped  - "앞차 출발" in green when the lead pulls away, otherwise nothing
Colours: white; amber when closing with a time gap under 1.0 s; red under 0.6 s.

Safety:
- Draws only through the app's own Raylib binding (openpilot.starpilot.ui.raylib); never `pyray`.
- Same crash circuit breaker as the speed camera widget, in its own state directory.
- Hidden without a fresh lead, beyond 150 m, on MID/FULL alerts and with the reverse camera.
"""

import atexit
import os
import time

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl

STATE_DIR = "/data/starpilot_lead_distance"
MARKER_FILE = os.path.join(STATE_DIR, "drawing")
DISABLED_FILE = os.path.join(STATE_DIR, "disabled")
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"

CARD = (690.0, 495.0, 430.0, 180.0)  # 2026-12-10: 1.3x larger text at the user's request; x, y, w, h on the 2160x1080 screen, left of the road centre
MAX_DISTANCE_M = 150.0
HOLD_S = 0.5            # keep the last value through short dropouts
JUMP_M = 8.0            # a bigger step means a different lead: restart the smoothing
SMOOTH = 0.3            # per-frame weight of the new distance
SAME_SPEED_KPH = 3.0
AMBER_GAP_S, RED_GAP_S = 1.0, 0.6
LABEL_SIZE, DIST_SIZE, SUB_SIZE = 38, 94, 37

WHITE = rl.Color(255, 255, 255, 255)
GRAY = rl.Color(211, 209, 199, 255)
AMBER = rl.Color(250, 199, 117, 255)
RED = rl.Color(240, 120, 120, 255)
GREEN = rl.Color(151, 196, 89, 255)
SHADOW = rl.Color(0, 0, 0, 170)
# 2026-12-11: a thick even outline (all eight directions) so white text stays readable on a bright sky
def _ring(px: int) -> tuple:
  d = round(px * 0.7)
  return ((px, 0), (-px, 0), (0, px), (0, -px), (d, d), (d, -d), (-d, d), (-d, -d))


OUTLINE_LARGE, OUTLINE_SMALL = _ring(5), _ring(3)
OUTLINE_LARGE_FROM = 60  # text size


def boot_id() -> str:
  try:
    with open(BOOT_ID_FILE) as f:
      return f.read().strip()
  except OSError:
    return ""


def _writer_alive(marked: list[str]) -> bool:
  try:
    pid = int(marked[1])
  except (IndexError, ValueError):
    return False
  return pid != os.getpid() and os.path.exists(f"/proc/{pid}")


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
          pass
        elif current and marked[:1] == [current]:
          os.replace(MARKER_FILE, DISABLED_FILE)
          cloudlog.error("lead distance card disabled: previous UI exited while it was drawing")
        else:
          os.remove(MARKER_FILE)
      self.disabled = os.path.exists(DISABLED_FILE)
    except OSError:
      cloudlog.exception("lead distance card guard unavailable; staying off")
      self.disabled = True
    atexit.register(self.set_visible, False)

  def allowed(self, now: float) -> bool:
    if now - self._last_check > 5.0:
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


class LeadTracker:
  """Smoothed lead distance with a short hold; plain floats in, display values out."""

  def __init__(self):
    self.distance = None
    self.v_rel = 0.0
    self.last_seen = -1e9

  def update(self, now: float, present: bool, d_rel: float, v_rel: float) -> float | None:
    ok = present and d_rel == d_rel and v_rel == v_rel and 0.0 <= d_rel <= MAX_DISTANCE_M
    if ok:
      if self.distance is None or now - self.last_seen > HOLD_S or abs(d_rel - self.distance) > JUMP_M:
        self.distance, self.v_rel = d_rel, v_rel
      else:
        self.distance += SMOOTH * (d_rel - self.distance)
        self.v_rel += SMOOTH * (v_rel - self.v_rel)
      self.last_seen = now
    elif now - self.last_seen > HOLD_S:
      self.distance = None
    return self.distance


def distance_text(d: float) -> str:
  return f"{int(round(d))} m"


def describe(distance: float, v_rel: float, v_ego: float) -> tuple[str, rl.Color, str, rl.Color]:
  """(main text, main colour, sub line, sub colour)."""
  closing_kph = -v_rel * 3.6
  main = distance_text(distance)
  if v_ego < 0.5:
    if v_rel > 1.0:
      return main, WHITE, "앞차 출발", GREEN
    return main, WHITE, "", GRAY
  gap = distance / max(v_ego, 0.1)
  if abs(closing_kph) < SAME_SPEED_KPH:
    sub = "같은 속도"
  elif closing_kph > 0:
    sub = f"접근 {int(round(closing_kph))} km/h"
  else:
    sub = f"멀어짐 {int(round(-closing_kph))} km/h"
  sub += f" · {gap:.1f}초"
  color = WHITE
  if closing_kph >= SAME_SPEED_KPH and gap < AMBER_GAP_S:
    color = RED if gap < RED_GAP_S else AMBER
  return main, color, sub, (GRAY if color == WHITE else color)


def lead_inputs(sm) -> tuple[bool, float, float, float]:
  """(present, dRel, vRel, vEgo) from the SubMaster; no lead when radarState is not alive."""
  try:
    if not sm.alive["radarState"]:
      return False, 0.0, 0.0, 0.0
    lead = sm["radarState"].leadOne
    v_ego = float(sm["carState"].vEgo)
    return bool(lead.present), float(lead.dRel), float(lead.vRel), v_ego
  except Exception:
    return False, 0.0, 0.0, 0.0


def hidden_by_state(state) -> bool:
  if state is None:
    return True
  if getattr(state, "reverse_driver_camera", False):
    return True
  size = str(getattr(getattr(state, "alert", None), "size", "none"))
  return size in ("mid", "full")


_guard = _Guard()
_tracker = LeadTracker()


def _draw_text(fonts, text: str, role, size: int, x: float, y: float, color) -> None:
  for dx, dy in OUTLINE_LARGE if size >= OUTLINE_LARGE_FROM else OUTLINE_SMALL:
    fonts.draw(text, role, size, round(x) + dx, round(y) + dy, SHADOW)
  fonts.draw(text, role, size, round(x), round(y), color)


def draw_card(fonts, main: str, color, sub: str, sub_color) -> None:
  x, y, w, h = CARD
  if color != WHITE:
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x, y, w, h), 0.25, 12, 4.0, color)
  label_color = color if color != WHITE else GRAY
  top, _ = fonts.vertical_ink("앞차", FontRole.SEMI_BOLD, LABEL_SIZE)
  _draw_text(fonts, "앞차", FontRole.SEMI_BOLD, LABEL_SIZE, x + 22, y + 22 - top, label_color)
  width = fonts.measure(main, FontRole.BOLD, DIST_SIZE).width
  t, b = fonts.vertical_ink(main, FontRole.BOLD, DIST_SIZE)
  main_y = y + (h - (SUB_SIZE + 14 if sub else 0)) / 2 - (t + b) / 2 + (6 if sub else 0)
  _draw_text(fonts, main, FontRole.BOLD, DIST_SIZE, x + (w - width) / 2 + 40, main_y, color)
  if sub:
    sw = fonts.measure(sub, FontRole.SEMI_BOLD, SUB_SIZE).width
    st, sb = fonts.vertical_ink(sub, FontRole.SEMI_BOLD, SUB_SIZE)
    _draw_text(fonts, sub, FontRole.SEMI_BOLD, SUB_SIZE, x + (w - sw) / 2, y + h - 18 - sb, sub_color)


def render_lead_distance(fonts, content, sm, state=None) -> None:
  now = time.monotonic()
  if not _guard.allowed(now):
    _guard.set_visible(False)
    return
  present, d_rel, v_rel, v_ego = lead_inputs(sm)
  distance = _tracker.update(now, present, d_rel, v_rel)
  if distance is None or hidden_by_state(state):
    _guard.set_visible(False)
    return
  _guard.set_visible(True)
  main, color, sub, sub_color = describe(distance, _tracker.v_rel, v_ego)
  draw_card(fonts, main, color, sub, sub_color)