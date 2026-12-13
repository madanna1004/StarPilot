"""Shared StarPilot torque bar with caller-qualified utilization."""

from openpilot.starpilot.ui.raylib import rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.starpilot.ui.onroad_navigation import center_room
from openpilot.starpilot.ui.onroad_state import OnroadState
from openpilot.starpilot.ui.onroad_customization import offset as widget_offset, placement
from openpilot.starpilot.ui.onroad_torque_draw import TorqueBarPainter
from openpilot.starpilot.ui.onroad_torque_geometry import CAP_RADIUS, LARGE_CAP_RADIUS


# Local 2026-12-11: the large bar is centred on the screen (the user's choice) and gets smaller while a wide navigation
# card is shown, so the see-through cards have nothing behind their text. Saved x/y still shift it.
LARGE_FIT_SCALE = 0.66
LARGE_FIT_DOWN = 25.0  # lower, so full torque stays clear of the lanes drawn above it
LARGE_FIT_CENTER_X = 1040.0  # 1080 on screen with the saved placement, which adds 40
LARGE_HALF_WIDTH = 600.0  # half the bar's width before scaling, at full torque


class TorqueBarWidget:
  def __init__(self):
    self._torque_filter = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._alpha_filter = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._drive_frame = None
    self._demand_only = False
    self._fit_filter = FirstOrderFilter(LARGE_FIT_SCALE, 0.15, 1 / 60)
    self._painter = TorqueBarPainter()

  def prepare(self) -> None:
    self._painter.prepare()

  def render(self, rect: rl.Rectangle, state: OnroadState, screen_width: float) -> None:
    drive_frame = getattr(state, 'torque_drive_frame', None)
    if drive_frame != self._drive_frame or state.torque_is_demand != self._demand_only:
      self._torque_filter.x = self._alpha_filter.x = 0.0
      self._drive_frame = drive_frame
      self._demand_only = state.torque_is_demand
    # Projected canvases use Large UI placements even when their width is 1860.
    profile = 'large' if screen_width >= 1860 else 'compact'
    enabled = placement(state.customization, profile, 'torque_bar')['enabled']
    if not state.lateral_active or not getattr(state, 'torque_source_available', True):
      self._torque_filter.x = 0.0
      self._alpha_filter.x = 0.0
      return
    utilization = max(-1.0, min(1.0, state.torque_utilization))
    torque = self._torque_filter.update(utilization)
    alpha = self._alpha_filter.update(1.0)
    if not enabled:
      return
    cap_radius = LARGE_CAP_RADIUS if screen_width == 2160 else CAP_RADIUS
    dx, dy = widget_offset(state.customization, profile, 'torque_bar')
    if screen_width != 2160:
      self._painter.render(rect, torque, alpha, screen_width, cap_radius, (dx, dy))
      return
    # The painter centres the arc at the content middle + 8 and hangs it from the content bottom.
    center, bottom = rect.x + rect.width / 2 + 8, rect.y + rect.height
    scale = self._fit_filter.update(min(LARGE_FIT_SCALE, center_room(14.0) / LARGE_HALF_WIDTH))
    rl.rl_push_matrix()
    try:
      rl.rl_translatef(LARGE_FIT_CENTER_X + dx, bottom + dy + LARGE_FIT_DOWN, 0)
      rl.rl_scalef(scale, scale, 1)
      rl.rl_translatef(-center, -bottom, 0)
      self._painter.render(rect, torque, alpha, screen_width, cap_radius)
    finally:
      rl.rl_pop_matrix()

  def close(self) -> None:
    self._painter.close()
