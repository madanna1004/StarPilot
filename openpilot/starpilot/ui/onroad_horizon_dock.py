"""Horizon expands beside the stationary Big UI personality control."""
from pathlib import Path

from openpilot.starpilot.ui.onroad_compact_widgets import MiciSidebarWidgets, RailMotion
from openpilot.starpilot.ui.onroad_customization import offset
from openpilot.starpilot.ui.onroad_state import AlertSize, personality_bounds
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl

_CUES = ('lead', 'gibbous', 'curve', 'stop', 'boost', 'slowdown', 'chill', 'turn')

# Local (2026-12-24, the user's choice): open only for a reason. StarPilot also opens it for 5 s whenever the border
# colour, the set speed or the distance setting changes, which kept it open for 94-99 % of the time on this car.
REASONS = ('lead', 'stop', 'curve', 'slowdown', 'boost', 'speed', 'turn')
OPEN_AFTER_S = .5        # a reason must last this long: "car ahead" often shows for only 0.1-0.4 s
GAP_S = .3               # a shorter dropout does not start that time again
CLOSE_AFTER_S = 2.       # stays open, with the last reason, through short dropouts
STOP_CLOSE_AFTER_S = .5  # the red light does not stay once it is over


def smooth(t):
  t = min(1., max(0., t))
  return t * t * (3 - 2 * t)


class HorizonDock(MiciSidebarWidgets):
  def __init__(self, fonts):
    super().__init__(fonts)
    self.motion = RailMotion()
    self.atlas = self.capsule = None
    self.enabled = False
    self.extension = 0.
    self.reason = self.reason_since = self.reason_seen = None

  def prepare(self):
    # Warm both textures before engagement. The live sweep only changes the destination rectangles.
    if self.capsule is None:
      assets = Path(__file__).with_name('assets') / 'horizon'
      self.capsule = rl.load_texture(str(assets / 'capsule.png'))
      self.atlas = rl.load_texture(str(assets / 'dock.png'))
      rl.set_texture_filter(self.atlas, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)

  def _track_reason(self, state, now):
    motion = self.motion
    if motion.drive != state.drive_frame:
      self.motion = motion = RailMotion()
      motion.drive = state.drive_frame
      self.reason = self.reason_since = self.reason_seen = None
    if self.frame_cue in REASONS:
      if self.reason_since is None:
        self.reason_since = now
      self.reason, self.reason_seen = self.frame_cue, now
      show = motion.open or now - self.reason_since >= OPEN_AFTER_S
    else:
      show = motion.open and now - self.reason_seen < (STOP_CLOSE_AFTER_S if self.reason == 'stop' else CLOSE_AFTER_S)
      if not show and self.reason_since is not None and (motion.open or now - self.reason_seen > GAP_S):
        self.reason_since = None
      self.frame_cue = self.reason or self.frame_cue  # what it opened for, also while it closes
    if show != motion.open:
      motion.open, motion.started = show, now
      motion.from_rail, motion.from_pair = motion.rail, motion.pair

  def update(self, state, _edge, now):
    self.enabled = False
    self.extension = 0.
    if (not state.horizon_layout or state.right_hand_drive or state.viewport_width < 1860 or
        offset(state.customization, 'large', 'following_distance') != (0, 0) or
        offset(state.customization, 'large', 'driver_monitor') != (0, 0) or personality_bounds(Profile.LARGE, state) is None):
      return
    self.enabled = True
    self.frame_cue = self._cue_name(state)
    self._track_reason(state, now)
    motion = self.motion
    elapsed = now - motion.started
    if state.customization.get('reduceMotion'):
      motion.rail = 0. if motion.open else 64.
    elif motion.open and elapsed >= .48:
      motion.rail = 0.
    elif motion.open and motion.from_rail == 64:
      if elapsed <= .34:
        motion.rail = 64 - 70 * smooth(elapsed / .34)
      else:
        motion.rail = -6 * (1 - smooth((elapsed - .34) / .14))
    else:
      motion.animate(now, False, False)
    if state.alert.size != AlertSize.NONE or state.alert.critical or state.quick_select_open or motion.rail >= 64:
      return
    self.extension = 1 - motion.rail / 64
    if self.extension > 1:
      self.extension = 1 + (self.extension - 1) * .45

  def render_dock(self, state):
    if self.extension >= .003:
      pitch = 155
      length = round(2 * pitch * self.extension)
      self.prepare()
      assert self.capsule is not None
      tone = rl.Color(255, 255, 255, round(255 * min(1., self.extension * 3)))
      origin = rl.Vector2(0, 0)
      # Two fixed antialiased caps and a single stretched center row.
      rl.draw_texture_pro(self.capsule, rl.Rectangle(0, 0, 170, 85), rl.Rectangle(63, 835 - length, 170, 85), origin, 0, tone)
      rl.draw_texture_pro(self.capsule, rl.Rectangle(0, 85, 170, 1), rl.Rectangle(63, 920 - length, 170, length), origin, 0, tone)
      rl.draw_texture_pro(self.capsule, rl.Rectangle(0, 85, 170, 85), rl.Rectangle(63, 920, 170, 85), origin, 0, tone)
      for i in (1, 2):
        opacity = round(255 * smooth((length / pitch - i + .32) / .32))
        if not opacity:
          break
        tint = rl.Color(255, 255, 255, opacity)
        y = 920 - round((i - .5) * pitch)
        rl.draw_rectangle(115, y, 66, 2, rl.Color(172, 188, 203, opacity // 2))
        cy = round(920 - min(i * pitch, length))
        if i == 1:
          self.draw_cue(cy, state, tint)
        else:
          self._confidence_ball(rl.Rectangle(108, cy - 40, 80, 80), state, radius=40, tint=tint, seed=True)
    self.personality.render(state, art_scale=.82 if self.enabled else 1.)

  def draw_cue(self, y, state, tint):
    name = self.frame_cue
    if name not in _CUES:
      self._conditional(rl.Rectangle(88, y - 60, 120, 120), state)
      return
    assert self.atlas is not None
    signals = state.border_signals
    flip = name == 'turn' and signals and signals.left_blinker and not signals.right_blinker
    src = rl.Rectangle(200 * _CUES.index(name), 0, -200 if flip else 200, 200)
    rl.draw_texture_pro(self.atlas, src, rl.Rectangle(98, y - 50, 100, 100), rl.Vector2(0, 0), 0, tint)

  def close(self):
    if self.capsule is not None:
      rl.unload_texture(self.capsule)
      self.capsule = None
    if self.atlas is not None:
      rl.unload_texture(self.atlas)
      self.atlas = None
    super().close()
