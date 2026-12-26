"""Shared StarPilot torque bar with caller-qualified utilization."""

import time

from openpilot.starpilot.ui.raylib import rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.starpilot.ui.onroad_navigation import center_room
from openpilot.starpilot.ui.onroad_state import OnroadState
from openpilot.starpilot.ui.onroad_customization import COMPACT_TORQUE_SHIFT, offset as widget_offset, placement
from openpilot.starpilot.ui.onroad_torque_draw import TorqueBarPainter
from openpilot.starpilot.ui.onroad_torque_geometry import CAP_RADIUS, LARGE_CAP_RADIUS


# Local 2026-12-11: the large bar is centered on the screen (the user's choice) and gets smaller while a wide navigation
# card is shown, so the see-through cards have nothing behind their text. Saved x/y still shift it.
LARGE_FIT_SCALE = 0.66
LARGE_FIT_DOWN = 25.0  # lower, so full torque stays clear of the lanes drawn above it
LARGE_FIT_CENTER_X = 1040.0  # 1080 on screen with the saved placement, which adds 40
LARGE_HALF_WIDTH = 600.0  # half the bar's width before scaling, at full torque
# Local 2026-12-22: with the phone navigation card in the bottom-right corner, beside the bar (the user's layout), the bar
# keeps one size that clears the card at its widest. Shrinking and growing with the card's text made the same torque
# look different and left the bar under the card while it shrank. With the card above the bar, the 12-11 rule stays.
CARD_GAP = 14.0
BAR_TOP = 860.0  # the bar's top at full torque is ~880 on screen; a card reaching below this is beside it


def large_fit_scale(state, center_x: float) -> tuple[float, bool]:
  """(scale, fixed) of the large bar centered at center_x: fixed beside the phone navigation card, else smaller while a
  wide card is shown."""
  try:
    from openpilot.starpilot.ui.onroad_carrot_navi import card_rect
    x, y, _, h = card_rect(state)  # the card at its widest
  except Exception:
    x, y, h = 0.0, 0.0, 0.0  # no card
  if y + h > BAR_TOP:
    return max(0.0, min(LARGE_FIT_SCALE, (x - CARD_GAP - center_x) / LARGE_HALF_WIDTH)), True
  return min(LARGE_FIT_SCALE, center_room(CARD_GAP) / LARGE_HALF_WIDTH), False


class TorqueBarWidget:
  def __init__(self):
    self._torque_filter = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._alpha_filter = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._drive_frame = None
    self._demand_only = False
    self._last_ok = None
    self._last_utilization = 0.0
    self._fit_filter = FirstOrderFilter(LARGE_FIT_SCALE, 0.15, 1 / 60)
    self._painter = TorqueBarPainter()

  def prepare(self) -> None:
    self._painter.prepare()

  def render(self, rect: rl.Rectangle, state: OnroadState, screen_width: float) -> None:
    drive_frame = getattr(state, 'torque_drive_frame', None)
    available = bool(state.lateral_active and getattr(state, 'torque_source_available', True))
    # The unavailable placeholder reports torque_is_demand=False, so only compare the source kind while available.
    if drive_frame != self._drive_frame or (available and state.torque_is_demand != self._demand_only):
      self._torque_filter.x = self._alpha_filter.x = 0.0
      self._drive_frame = drive_frame
      self._last_ok = None
      if available:
        self._demand_only = state.torque_is_demand
    # Projected canvases use Large UI placements even when their width is 1860.
    profile = 'large' if screen_width >= 1860 else 'compact'
    enabled = placement(state.customization, profile, 'torque_bar')['enabled']
    now = time.monotonic()
    if available:
      self._last_ok = now
      self._last_utilization = max(-1.0, min(1.0, state.torque_utilization))
    elif self._last_ok is None or now - self._last_ok > 0.5:
      # Display only: hold through a UI frame that saw a stale input (the bar blinked at a stop), hide after 0.5 s.
      self._last_ok = None
      self._torque_filter.x = 0.0
      self._alpha_filter.x = 0.0
      return
    utilization = self._last_utilization
    torque = self._torque_filter.update(utilization)
    alpha = self._alpha_filter.update(1.0)
    if not enabled:
      return
    cap_radius = LARGE_CAP_RADIUS if screen_width == 2160 else CAP_RADIUS
    dx, dy = widget_offset(state.customization, profile, 'torque_bar')
    if screen_width != 2160:
      if profile == 'compact':
        # Operation Redshift keeps the original painter bounds. Saved placements are absolute.
        dx += COMPACT_TORQUE_SHIFT
      if state.horizon_layout and profile == 'large' and not (dx or dy):
        if self._painter.software_renderer:
          scale = .82
          x = state.viewport_width / 2 - 7 - scale * (rect.x + rect.width / 2)
          y = 900 + scale * (-rect.y - rect.height + 155)
          self._painter.render(rect, torque, alpha, screen_width, cap_radius, transform=(scale, x, y))
          return
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(state.viewport_width / 2 - 7, 900, 0)
          rl.rl_scalef(.82, .82, 1)
          rl.rl_translatef(-rect.x - rect.width / 2, -rect.y - rect.height + 155, 0)
          self._painter.render(rect, torque, alpha, screen_width, cap_radius, (0, 0))
        finally:
          rl.rl_pop_matrix()
      else:
        self._painter.render(rect, torque, alpha, screen_width, cap_radius, (dx, dy - 6 if profile == 'compact' else dy))
      return
    # Local 2026-12-11: comma 3 large screen keeps the user's centered, fitted bar.
    # The painter centres the arc at the content middle + 8 and hangs it from the content bottom.
    center, bottom = rect.x + rect.width / 2 + 8, rect.y + rect.height
    target, fixed = large_fit_scale(state, LARGE_FIT_CENTER_X + dx)
    if fixed:
      self._fit_filter.x = target
    scale = self._fit_filter.update(target)
    # The painter places the corners itself: a GL matrix needs a window, and the software renderer never sees it.
    x = LARGE_FIT_CENTER_X + dx - scale * (center + dx)
    y = bottom + dy + LARGE_FIT_DOWN - scale * (bottom + dy)
    self._painter.render(rect, torque, alpha, screen_width, cap_radius, (dx, dy), transform=(scale, x, y))

  def close(self) -> None:
    self._painter.close()
