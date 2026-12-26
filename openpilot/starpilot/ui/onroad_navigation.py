from collections import OrderedDict
from datetime import datetime, timedelta
import hashlib
import math
import time

from openpilot.starpilot.ui.raylib import draw_circle_gradient_legacy, rl

from openpilot.starpilot.ui.appearance_preferences import CameraViewChoice
from openpilot.starpilot.ui.navigation_icons import ASSETS, MANIFEST, icon_name
from openpilot.starpilot.ui.navigation_state import distance_text
from openpilot.starpilot.ui.onroad_customization import NAV_CARD_SIZE
from openpilot.starpilot.ui.presentation import FontRole, Profile


FAR_TURN_M = 1500.
THEN_MAX_GAP_M = 400.
LANES_SHOW_M = 800.
NEEDED_SECONDS = 20.
NEEDED_RANGE_M = (300., 1000.)
PILL_SIZE = (236, 72)
CHIP_SIZE = 72
OPEN_S, CLOSE_S = .32, .45
GLASS = rl.Color(12, 10, 22, 236)
CHIP = rl.Color(12, 10, 22, 200)
SHADOW = rl.Color(0, 0, 0, 80)
GLASS_EDGE = rl.Color(196, 170, 255, 110)
GLASS_SHINE = rl.Color(170, 140, 240, 46)
# Local: the large card without a saved size is drawn 1.3x, matching the Carrot card; it grows left and down from
# the placed top-right corner. Galaxy can't size this widget on the comma layout, so a saved width/height is kept as is.
LARGE_CARD_SCALE = 1.3
# Local: larger guidance line in the large card (was 38), kept to one line so it stays inside the header.
LARGE_TEXT_SIZE = 48
LARGE_TRIP_SIZE = 36  # trip row (was 32)
LARGE_ETA_SIZE = 36   # arrival-time row beside the progress bar (was 32)
# Local 2026-12-10: card backgrounds are fully see-through (the user's choice); a dark outline keeps the text readable
# (large screen only).
OUTLINE = ((-2, -2), (2, -2), (-2, 2), (3, 3))
OUTLINE_SHADOW = rl.Color(0, 0, 0, 170)
# Local 2026-12-10: on the 2160 px road the lanes are drawn bottom centre (the user's choice), between the two cards, below
# the lead distance (ends y=675) and driver icon (688), above the torque bar at full torque (starts 851): x0, x1, y, height.
# 1.3x larger at the user's request; with six or more lanes the width between the cards sets the size.
CENTER_LANES = (685., 1475., 694., 148.)
# Local 2026-12-11: the lanes and the torque bar are centered on the screen, under the speed (the user's choice). A wide
# navigation card reaches into that room, so both get smaller, still centered, while one is shown.
SCREEN_CENTER_X = 1080.
_card_left = (0., -1e9)  # left edge of the large navigation card and when it was drawn


def note_card_left(x):
  global _card_left
  _card_left = (float(x), time.monotonic())


def center_room(gap):
  """How far centered things may reach from the screen centre without touching the navigation card on the right."""
  left, at = _card_left
  return max(left - gap - SCREEN_CENTER_X, 120.) if time.monotonic() - at < .25 else math.inf
CENTER_LANES_MIN_WIDTH = 2160
# Local 2026-12-11: the large card is only as wide as its text needs (the user's choice); every line starts at the same
# left edge beside the arrow, and the right edge stays where the card is placed.
FIT_PAD = 18


def steady_width(previous, needed):
  """Grow at once, shrink only when clearly too wide, so a changing digit does not make the card twitch."""
  return needed if previous is None or needed > previous or needed < previous - 24 else previous


def draw_center_lanes(icon_for, lanes):
  """The lanes over the road: usable ones on a lit cell, the rest as outlined white arrows with no fill."""
  if not lanes:
    return
  x0, x1, y, height = CENTER_LANES
  half = min((x1 - x0) / 2, center_room(16.))
  x0, x1 = SCREEN_CENTER_X - half, SCREEN_CENTER_X + half
  gap = 12.
  cell = min(height * 1.15, (x1 - x0 + gap) / len(lanes) - gap)
  size = min(height, cell) * .8
  y, height = y + (height - min(height, cell * 1.3)) / 2, min(height, cell * 1.3)
  left = (x0 + x1 - (cell + gap) * len(lanes) + gap) / 2
  for i, (active, directions, chosen) in enumerate(lanes):
    box = rl.Rectangle(left + i * (cell + gap), y, cell, height)
    if active:
      rl.draw_rectangle_rounded(box, .3, 6, rl.Color(98, 74, 170, 215))
      rl.draw_rectangle_rounded_lines_ex(box, .3, 6, 3, rl.Color(199, 174, 247, 255))
    icon = icon_for(chosen if active and chosen else (directions[0] if directions else 'straight'))
    ix, iy = box.x + (cell - size) / 2, y + (height - size) / 2
    for dx, dy, tint in (*((dx, dy, OUTLINE_SHADOW) for dx, dy in OUTLINE), (0, 0, rl.WHITE if active else rl.Color(255, 255, 255, 190))):
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height), rl.Rectangle(ix + dx, iy + dy, size, size),
                          rl.Vector2(0, 0), 0, tint)


def _quiet(alert) -> bool:
  from openpilot.starpilot.ui.onroad_state import is_quiet_notice
  return is_quiet_notice(alert)


def _overlaps_slc_actions(rect, profile, state) -> bool:
  from openpilot.starpilot.ui.onroad_state import slc_action_occludes
  return slc_action_occludes(profile, state, (rect.x, rect.y, rect.x + rect.width, rect.y + rect.height))


def arrival_time(remaining_seconds: float, now: datetime) -> str:
  arrival = now + timedelta(seconds=max(0, remaining_seconds))
  return arrival.strftime('%I:%M %p').lstrip('0')


def maneuver_needed(nav, speed_mps) -> bool:
  """The next maneuver is close enough for turn slowdown, turn intents or lane guidance to matter."""
  if nav.arrived:
    return True
  speed = speed_mps if speed_mps is not None and math.isfinite(speed_mps) and speed_mps > 0 else 0.
  window = min(NEEDED_RANGE_M[1], max(NEEDED_RANGE_M[0], speed * NEEDED_SECONDS))
  return nav.distance_m <= window or (bool(nav.lanes) and nav.distance_m <= LANES_SHOW_M)


class NavigationCard:
  def __init__(self, fonts, *, clock=None, monotonic=None):
    self.fonts = fonts
    self.clock = clock or (lambda: datetime.now().astimezone())
    self.monotonic = monotonic or time.monotonic
    self.collapsed = False
    self._shown = None
    self._override = None
    self._progress = 1.
    self._tick = None
    self._alpha = 1.
    self._eased = 1.
    self._glass = False
    self._key = None
    self._press = None
    self._textures = OrderedDict()
    self._text_layout = None
    self._total = 0.
    self._fit_width = None
    self._scale = 1.

  def bounds(self, state):
    if (state.navigation is None or (state.alert.size != 'none' and not _quiet(state.alert)) or state.reverse_driver_camera or
        state.appearance.camera_view in (CameraViewChoice.DRIVER, CameraViewChoice.NONE)):
      return None
    if state.navigation.key != self._key:
      self._key, self.collapsed, self._total = state.navigation.key, False, 0.
      self._shown = self._override = self._tick = None
      self._progress = 1.
      self._fit_width = None
    if self._auto_hide(state):
      self.collapsed = self._auto_collapsed(state)
    rect = self._fitted(self._placed(state), state)
    # A live SLC decision keeps its touch priority only where its buttons actually sit on the card.
    if rect is not None and _overlaps_slc_actions(rect, self.fonts.profile, state):
      return None
    return rect

  def _fitted(self, rect, state):
    """The large card cut down to its widest line, keeping the right edge."""
    if rect is None or self.fonts.profile == Profile.COMPACT:
      return rect
    self._scale = rect.width / (112 if self.collapsed else NAV_CARD_SIZE[0])
    if self.collapsed or (not self._lanes_centered(state) and self._near_lanes(state.navigation)):
      return rect
    height = rect.height / self._scale
    self._fit_width = steady_width(self._fit_width, self._fit_lines(state, height))
    width = min(rect.width, self._fit_width * self._scale)
    return rl.Rectangle(rect.x + rect.width - width, rect.y, width, rect.height)

  @staticmethod
  def _trip_text(nav, metric):
    return f'{distance_text(nav.remaining_distance_m, metric)} | {max(1, round(nav.remaining_seconds / 60))} min'

  def _fit_lines(self, state, height):
    nav = state.navigation
    size = min(122, height * .66 - 6)
    measure = self.fonts.measure
    first = measure('Arrived' if nav.arrived else distance_text(nav.distance_m, state.metric), FontRole.BOLD, 66).width
    widths = [measure(nav.text, FontRole.SEMI_BOLD, LARGE_TEXT_SIZE).width + 2]
    if not nav.arrived:
      widths.append(measure(self._trip_text(nav, state.metric), FontRole.MEDIUM, LARGE_TRIP_SIZE).width)
      now = self.clock()
      if now is not None:
        widths.append(measure(f'ETA {arrival_time(nav.remaining_seconds, now)}', FontRole.SEMI_BOLD, LARGE_ETA_SIZE).width)
      if self._has_then(nav):
        first += 18 + measure('Then', FontRole.SEMI_BOLD, 24).width + 56
    return FIT_PAD * 3 + size + max(first, *widths) + 4

  def _placed(self, state):
    if self.fonts.profile == Profile.COMPACT:
      placed = state.customization["layouts"]["compact"].get("nav_card")
      if placed is not None and not placed["enabled"]:
        return None
      x, y = (placed["x"], placed["y"]) if placed is not None else (96, 16)
      if self._auto_hide(state):
        card = rl.Rectangle(x, y, 368, 142)
        if self.collapsed:
          return self._chip_rect(state) or rl.Rectangle(-1000, -1000, 0, 0)
        return self._pill_rect(state, card) if self._pill(state) else card
      return rl.Rectangle(x + 148, y + 2, 72, 72) if self.collapsed else rl.Rectangle(x, y, 368, 142)
    # The card follows the right edge; legacy callers without a placement keep its fixed spot.
    placed = state.customization["layouts"]["large"].get("nav_card")
    if placed is not None and not placed["enabled"]:
      return None
    x, y = (placed["x"], placed["y"]) if placed is not None else (1230, 355)
    x += state.viewport_width - 1860
    width, height = (placed.get('width', NAV_CARD_SIZE[0]), placed.get('height', NAV_CARD_SIZE[1])) if placed else NAV_CARD_SIZE
    if placed is None or 'width' not in placed:
      scaled = round(width * LARGE_CARD_SCALE)
      x, width, height = x + width - scaled, scaled, round(height * LARGE_CARD_SCALE)
    icon_size = 112 * width / NAV_CARD_SIZE[0]
    return rl.Rectangle(x + width - icon_size, y, icon_size, icon_size) if self.collapsed else rl.Rectangle(x, y, width, height)

  def press(self, x, y, state):
    self.cancel()
    rect = self.bounds(state)
    if rect is not None and rect.x <= x <= rect.x + rect.width and rect.y <= y <= rect.y + rect.height:
      self._press = (x, y, state.navigation.key)
      return True
    return False

  def move(self, x, y, state):
    if self._press is not None:
      px, py, key = self._press
      if abs(x - px) > 5 or abs(y - py) > 5 or self.bounds(state) is None or state.navigation.key != key:
        self.cancel()

  def release(self, x, y, state):
    self.move(x, y, state)
    if self._press is not None:
      if self._auto_hide(state) and state.navigation is not None:
        self._override = (self._maneuver(state.navigation), not self.collapsed)
      self.collapsed = not self.collapsed
    self.cancel()

  def _auto_hide(self, state):
    return self.fonts.profile == Profile.COMPACT and state.customization.get('navAutoHide') is True

  @staticmethod
  def _maneuver(nav):
    return nav.key, nav.maneuver_type, nav.modifier, nav.text

  def _auto_collapsed(self, state):
    nav = state.navigation
    maneuver = self._maneuver(nav)
    if self._override is not None:
      if self._override[0] == maneuver:
        return self._override[1]
      self._override = None
    if maneuver_needed(nav, state.speed_mps):
      self._shown = maneuver
    return self._shown != maneuver

  @staticmethod
  def _pill(state):
    return state.customization.get('navPopout') == 'pill'

  @staticmethod
  def _chip_rect(state):
    placed = state.customization["layouts"]["compact"].get("nav_chip")
    if placed is None or not placed["enabled"]:
      return None
    return rl.Rectangle(placed["x"], placed["y"], CHIP_SIZE, CHIP_SIZE)

  def _pill_rect(self, state, card):
    anchor = self._chip_rect(state) or rl.Rectangle(card.x, card.y, CHIP_SIZE, CHIP_SIZE)
    width, height = PILL_SIZE
    x = anchor.x if anchor.x + width <= 536 else max(0., anchor.x + CHIP_SIZE - width)
    return rl.Rectangle(x, anchor.y, width, height)

  def cancel(self):
    self._press = None

  def _icon(self, name):
    if name not in self._textures:
      data = (ASSETS / name).read_bytes()
      expected = MANIFEST[name]
      if len(data) != expected['bytes'] or hashlib.sha256(data).hexdigest() != expected['sha256']:
        raise ValueError('Navigation artwork differs from its manifest')
      texture = rl.load_texture(str(ASSETS / name))
      if not texture.id:
        raise RuntimeError('Unable to load navigation artwork')
      rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      self._textures[name] = texture
      if len(self._textures) > 16:
        rl.unload_texture(self._textures.popitem(last=False)[1])
    self._textures.move_to_end(name)
    return self._textures[name]

  def _lines(self, text, width, size, max_lines=2):
    key = (text, width, size, max_lines)
    if self._text_layout is not None and self._text_layout[0] == key:
      return self._text_layout[1]
    words, lines, line = text.split(), [], ''
    for word in words:
      candidate = f'{line} {word}'.strip()
      if line and self.fonts.measure(candidate, FontRole.SEMI_BOLD, size).width > width:
        lines.append(line)
        line = word
      else:
        line = candidate
    lines.append(line)
    if len(lines) > max_lines:
      lines = lines[:max_lines]
      lines[-1] += '...'
    for i, line in enumerate(lines):
      while len(line) > 3 and self.fonts.measure(line, FontRole.SEMI_BOLD, size).width > width:
        line = line[:-4] + '...' if line.endswith('...') else line[:-1] + '...'
      lines[i] = line
    self._text_layout = key, tuple(lines)
    return self._text_layout[1]

  def _fade(self, color):
    return color if self._alpha >= 1 else rl.Color(color.r, color.g, color.b, int(color.a * self._alpha))

  def _animate(self, state):
    now = self.monotonic()
    if self._tick is not None and 0 <= now - self._tick < .005:
      return self._eased
    dt = 0. if self._tick is None else min(max(now - self._tick, 0.), .1)
    self._tick = now
    if state.customization.get('reduceMotion') is True:
      self._progress = 0. if self.collapsed else 1.
    elif self.collapsed:
      self._progress = max(0., self._progress - dt / CLOSE_S)
    else:
      self._progress = min(1., self._progress + dt / OPEN_S)
    p = self._progress
    self._eased = p * p * (3 - 2 * p)
    return self._eased

  def _glass_layer(self, state, chip_layer):
    """Auto-hide look: a frosted chip at its own spot that blooms into a pill or a translucent card."""
    if self.bounds(state) is None:
      self.cancel()
      return
    placed = state.customization["layouts"]["compact"].get("nav_card")
    card = rl.Rectangle(*((placed["x"], placed["y"]) if placed is not None else (96, 16)), 368, 142)
    chip = self._chip_rect(state)
    eased = self._animate(state)
    self._glass = True
    try:
      if chip_layer and self._pill(state):
        self._render_pill(state, self._pill_rect(state, card), chip, eased)
      elif chip_layer:
        if chip is not None and eased < 1:
          self._alpha = 1 - eased
          self._render_chip(state, rl.Rectangle(chip.x, chip.y - 10 * eased, CHIP_SIZE, CHIP_SIZE))
      elif not self._pill(state) and eased > 0:
        self._alpha = eased
        scale = .82 + .18 * eased
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(card.x + card.width / 2, card.y + 38, 0)
          rl.rl_scalef(scale, scale, 1)
          rl.rl_translatef(-card.width / 2, -38 + 8 * (1 - eased), 0)
          self._render_card(state, rl.Rectangle(0, 0, card.width, card.height))
        finally:
          rl.rl_pop_matrix()
    finally:
      self._alpha, self._glass = 1., False

  def render_chip(self, state):
    if self._auto_hide(state) and state.navigation is not None:
      self._glass_layer(state, True)

  def _render_pill(self, state, rect, chip, eased):
    if chip is None and eased <= 0:
      return
    nav = state.navigation
    self._alpha = 1. if chip is not None else eased
    width = CHIP_SIZE + (rect.width - CHIP_SIZE) * eased
    left = rect.x if chip is None or rect.x == chip.x else rect.x + rect.width - width
    pill = rl.Rectangle(left, rect.y, width, rect.height)
    if eased <= 0:
      self._render_chip(state, pill)
      return
    roundness = 1.
    rl.draw_rectangle_rounded(rl.Rectangle(pill.x - 1, pill.y + 3, pill.width + 2, pill.height), roundness, 16, self._fade(SHADOW))
    rl.draw_rectangle_rounded(pill, roundness, 16, self._fade(GLASS))
    rl.draw_rectangle_gradient_v(int(pill.x + 24), int(pill.y + 2), max(1, int(pill.width - 48)), int(pill.height * .45),
                                 self._fade(GLASS_SHINE), self._fade(rl.Color(0, 0, 0, 0)))
    rl.draw_rectangle_rounded_lines_ex(pill, roundness, 16, 1.5, self._fade(GLASS_EDGE))
    icon = self._icon(icon_name('arrive' if nav.arrived else nav.maneuver_type, nav.modifier))
    size = 42
    rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                        rl.Rectangle(pill.x + 15, pill.y + (pill.height - size) / 2, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))
    if eased < .7:
      return
    alpha, self._alpha = self._alpha, self._alpha * (eased - .7) / .3
    x, room = pill.x + 68, pill.x + pill.width - 22 - (pill.x + 68)
    distance = 'Arrived' if nav.arrived else distance_text(nav.distance_m, state.metric)
    self.fonts.draw(distance, FontRole.BOLD, 28, x, pill.y + 9, self._fade(rl.WHITE))
    line = self._lines(nav.text, room, 16, max_lines=1)[0]
    self.fonts.draw(line, FontRole.SEMI_BOLD, 16, x, pill.y + 42, self._fade(rl.Color(222, 214, 244, 255)))
    self._alpha = alpha

  def _render_chip(self, state, rect):
    nav = state.navigation
    center = rl.Vector2(rect.x + rect.width / 2, rect.y + rect.height / 2)
    rl.draw_circle_v(rl.Vector2(center.x, center.y + 3), rect.width / 2 + 1, self._fade(SHADOW))
    rl.draw_circle_v(center, rect.width / 2, self._fade(CHIP))
    shine, clear = self._fade(GLASS_SHINE), self._fade(rl.Color(0, 0, 0, 0))
    try:
      rl.draw_circle_gradient(rl.Vector2(center.x, center.y - 8), rect.width / 2 - 4, shine, clear)
    except (RuntimeError, TypeError):
      draw_circle_gradient_legacy(int(center.x), int(center.y - 8), rect.width / 2 - 4, shine, clear)
    rl.draw_ring(center, rect.width / 2 - 1.5, rect.width / 2, 0, 360, 48, self._fade(GLASS_EDGE))
    icon = self._icon(icon_name('arrive' if nav.arrived else nav.maneuver_type, nav.modifier))
    size = 42
    rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                        rl.Rectangle(center.x - size / 2, center.y - size / 2, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))

  def render(self, state):
    rect = self.bounds(state)
    if rect is None:
      self.cancel()
      return
    if self._auto_hide(state):
      self._glass_layer(state, False)
      return
    if self._lanes_centered(state):
      self._center_lanes(self._near_lanes(state.navigation))
    scale = self._scale if self.fonts.profile != Profile.COMPACT else 1
    if self.fonts.profile != Profile.COMPACT:
      note_card_left(rect.x)
    if scale != 1:
      rl.rl_push_matrix()
      try:
        rl.rl_translatef(rect.x, rect.y, 0)
        rl.rl_scalef(scale, scale, 1)
        self._render_card(state, rl.Rectangle(0, 0, rect.width / scale, rect.height / scale))
      finally:
        rl.rl_pop_matrix()
    else:
      self._render_card(state, rect)

  def _text(self, text, role, size, x, y, color):
    if self.fonts.profile != Profile.COMPACT:
      for dx, dy in OUTLINE:
        self.fonts.draw(text, role, size, x + dx, y + dy, self._fade(OUTLINE_SHADOW))
    self.fonts.draw(text, role, size, x, y, color)

  def _render_card(self, state, rect):
    nav = state.navigation
    compact = self.fonts.profile == Profile.COMPACT
    if compact:
      rl.draw_rectangle_rounded(rect, .2, 8, self._fade(rl.Color(15, 13, 23, 255)))
    # Local 2026-12-10: no fill on the large screen (see-through card), outline only.
    rl.draw_rectangle_rounded_lines_ex(rect, .2, 8, 2, self._fade(rl.Color(160, 126, 220, 190)))
    icon = self._icon(icon_name('arrive' if nav.arrived else nav.maneuver_type, nav.modifier))
    if self.collapsed:
      size = 64 if compact else 100
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(rect.x + (rect.width - size) / 2, rect.y + (rect.height - size) / 2, size, size),
                          rl.Vector2(0, 0), 0, self._fade(rl.WHITE))
      return
    self._total = max(self._total, nav.remaining_distance_m)
    lanes = () if self._lanes_centered(state) else self._near_lanes(nav)
    fit = not compact and not lanes  # one left-aligned text column beside the arrow
    padding = 18 if compact else (FIT_PAD if fit else 24)
    header = rect.height * ((.52 if lanes else .64) if compact else (.55 if lanes else .66))
    size = min(84 if compact else 122, header - 6)
    if not lanes:
      if not compact:
        rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                            rl.Rectangle(rect.x + padding + 4, rect.y + (header - size) / 2 + 4, size, size), rl.Vector2(0, 0), 0, self._fade(OUTLINE_SHADOW))
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(rect.x + padding, rect.y + (header - size) / 2, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))
    x = rect.x + padding * (1 if lanes else 2) + (0 if lanes else size)
    width = rect.x + rect.width - padding - x
    distance_size, text_size = (32, 20) if compact else (66, LARGE_TEXT_SIZE)
    distance = 'Arrived' if nav.arrived else distance_text(nav.distance_m, state.metric)
    far = not nav.arrived and nav.distance_m > FAR_TURN_M
    y = rect.y + (8 if compact else 12)
    self._text(distance, FontRole.BOLD, distance_size, x, y, self._fade(rl.WHITE))
    if fit and not nav.arrived:
      self._then(nav, x + self.fonts.measure(distance, FontRole.BOLD, distance_size).width + 18, y + 24, 28)
    y += distance_size + (2 if compact else 4)
    lines = self._lines(nav.text, width, text_size, max_lines=1 if far or lanes or not compact else 2)
    for i, text in enumerate(lines):
      self._text(text, FontRole.SEMI_BOLD, text_size, x, y + i * (text_size + 2), self._fade(rl.Color(222, 214, 244, 255)))
    if nav.arrived:
      return
    top = rect.y + header
    now = self.clock()
    eta = f'ETA {arrival_time(nav.remaining_seconds, now)}' if now is not None else ''
    right = rect.x + rect.width - padding
    bar_center = rect.y + rect.height - (11 if compact else 21)
    eta_size = 19 if compact else LARGE_ETA_SIZE
    bar_right = right
    if eta:
      eta_width = self.fonts.measure(eta, FontRole.SEMI_BOLD, eta_size).width
      self._text(eta, FontRole.SEMI_BOLD, eta_size, x if fit else right - eta_width,
                      bar_center - eta_size * (.55 if compact else .6) - (0 if compact else 4), self._fade(rl.Color(235, 225, 255, 255)))
      bar_right = x - padding if fit else bar_right - eta_width - (12 if compact else 18)
    if lanes:
      lane_top = top + (6 if compact else 9)
      self._lane_strip(lanes, rect.x + padding, lane_top, right, bar_center - (8 if compact else 12) - 6 - lane_top)
    else:
      chip = 20 if compact else 28
      if compact:
        self._then(nav, rect.x + padding, top + 7, chip)
      else:
        trip = self._trip_text(nav, state.metric)
        left = x
        trip_size = LARGE_TRIP_SIZE
        trip_width = self.fonts.measure(trip, FontRole.MEDIUM, trip_size).width
        if trip_width > right - left:  # a long trip shrinks to stay inside the card
          trip_size *= (right - left) / trip_width * .97
        # lifted into the header's free space (its guidance line is a single line now) so both 36 rows fit
        self._text(trip, FontRole.MEDIUM, trip_size, left, top - 6, self._fade(rl.Color(214, 210, 226, 255)))
    if self._total > 0:
      thick = 5 if compact else 6
      bar = rl.Rectangle(rect.x + padding, bar_center - thick / 2, bar_right - (rect.x + padding), thick)
      rl.draw_rectangle_rounded(bar, 1., 4, self._fade(rl.Color(160, 126, 220, 60)))
      done = min(1., max(0., 1 - nav.remaining_distance_m / self._total))
      if done > 0:
        rl.draw_rectangle_rounded(rl.Rectangle(bar.x, bar.y, max(thick, bar.width * done), thick), 1., 4, self._fade(rl.Color(178, 150, 255, 255)))

  @staticmethod
  def _near_lanes(nav):
    return () if nav.arrived or nav.distance_m > LANES_SHOW_M else nav.lanes

  def _lanes_centered(self, state):
    return self.fonts.profile != Profile.COMPACT and state.viewport_width >= CENTER_LANES_MIN_WIDTH

  def _center_lanes(self, lanes):
    draw_center_lanes(lambda direction: self._icon(icon_name('turn', direction)), lanes)

  def _lane_strip(self, lanes, x, y, right, height):
    """One cell per lane with the maneuver artwork for its arrow: usable lanes lit, the rest dim."""
    gap = max(4., height * .12)
    cell = min(height * 1.2, (right - x + gap) / len(lanes) - gap)
    x += (right - x - (cell + gap) * len(lanes) + gap) / 2
    size = height * .8
    compact = self.fonts.profile == Profile.COMPACT
    for i, (active, directions, chosen) in enumerate(lanes):
      box = rl.Rectangle(x + i * (cell + gap), y, cell, height)
      fill = rl.Color(78, 62, 128, 255 if compact else 150) if active else rl.Color(34, 30, 46, 255 if compact else 0)
      rl.draw_rectangle_rounded(box, .3, 6, self._fade(fill))
      direction = chosen if active and chosen else (directions[0] if directions else 'straight')
      icon = self._icon(icon_name('turn', direction))
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(box.x + (box.width - size) / 2, box.y + (box.height - size) / 2, size, size),
                          rl.Vector2(0, 0), 0, self._fade(rl.WHITE) if active else self._fade(rl.Color(112, 104, 134, 255)))

  @staticmethod
  def _has_then(nav):
    return bool(nav.then_type) and nav.then_distance_m is not None and 1 < nav.then_distance_m - nav.distance_m <= THEN_MAX_GAP_M

  def _then(self, nav, x, y, size):
    """A "Then <arrow>" chip when the turn after this one comes soon after it."""
    if not self._has_then(nav):
      return None
    label = 'Then'
    label_width = self.fonts.measure(label, FontRole.SEMI_BOLD, size - 4).width
    chip = rl.Rectangle(x, y - 4, label_width + size + 28, size + 8)
    self._draw_then(nav, chip, label, label_width, x, y, size)
    return chip.x + chip.width

  def _draw_then(self, nav, chip, label, label_width, x, y, size):
    if self.fonts.profile == Profile.COMPACT:
      rl.draw_rectangle_rounded(chip, .5, 8, self._fade(rl.Color(44, 37, 70, 255)))
    else:
      rl.draw_rectangle_rounded_lines_ex(chip, .5, 8, 2, self._fade(rl.Color(160, 126, 220, 190)))
    self._text(label, FontRole.SEMI_BOLD, size - 4, x + 12, y + 1, self._fade(rl.Color(199, 174, 247, 255)))
    icon = self._icon(icon_name(nav.then_type, nav.then_modifier))
    rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                        rl.Rectangle(x + label_width + 18, y - 1, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))

  def close(self):
    for texture in self._textures.values():
      rl.unload_texture(texture)
    self._textures.clear()
