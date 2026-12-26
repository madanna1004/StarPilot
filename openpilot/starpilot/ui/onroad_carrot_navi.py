"""Turn-by-turn card fed by the CarrotPilot phone app (see starpilot/navigation/carrot_bridge.py). Display only.

Drawn in the large onroad view, in the place and style of StarPilot's own "Turn-by-turn" card
(customization widget 'nav_card'), and only while StarPilot's own navigation card shows nothing there:
when that card is switched off in the layout, this card stays up even while StarPilot's route is guiding.

Safety:
- Draws only through the app's own Raylib binding (openpilot.starpilot.ui.raylib); never `pyray`.
- Korean text uses its own font atlas: the app's language font holds only the glyphs it first needed, so
  new road names would draw as boxes. This atlas holds ASCII plus every character seen so far and is
  rebuilt (at most once a second) when new characters arrive.
- Same crash circuit breaker as the speed camera widget, in its own state directory.
- Reads the bridge's state file at most 5 times a second, and ignores it once it is 3 s old.
"""

import atexit
import hashlib
import json
import os
import time
from importlib.resources import files
from pathlib import Path
from typing import Any

import numpy as np
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.ui.onroad_navigation import CENTER_LANES_MIN_WIDTH, FIT_PAD, draw_center_lanes, note_card_left, steady_width
from openpilot.starpilot.ui.onroad_card_cache import CardCache
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl

STATE_FILE = "/dev/shm/carrot_navi.json"
GUARD_DIR = "/data/starpilot_carrot_navi"
MARKER_FILE = os.path.join(GUARD_DIR, "drawing")
DISABLED_FILE = os.path.join(GUARD_DIR, "disabled")
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
FONT_DIR = Path(str(files("openpilot.selfdrive").joinpath("assets/fonts")))
# Local 2026-12-22: the Noto Sans CJK KR file here is a 766-glyph subset, so road names lost letters ("시흥IC" drew as
# "시?IC"). KaiGen Gothic KR Bold (shipped for the HUD, 9fd3669) has every Hangul syllable; it is bold, so the card's
# text is a little heavier (the user's choice). Its atlas builds in ~35 ms on the comma (Noto ~17 ms), only when new
# letters appear and at most once a second. Noto stays as the fallback.
FONT_FILES = (FONT_DIR / "KaiGenGothicKR-Bold.ttf", FONT_DIR / "NotoSansCJKkr-Regular.otf")
FONT_FILE = next((path for path in FONT_FILES if path.is_file()), FONT_FILES[-1])

STALE_S = 3.0
READ_EVERY_S = 0.2
FONT_SIZE = 80  # was 64: the 1.3x card draws its guidance line at ~78 px
FONT_REBUILD_MIN_S = 1.0
FONT_MAX_CHARS = 3000
NEXT_MAX_GAP_M = 1000

DEFAULT_PLACE = (1230.0, 355.0)  # stock 'nav_card' placement before the viewport shift
DEFAULT_SIZE = (560.0, 255.0)
BOTTOM_TEXT_SIZE = 48  # trip text in the bottom row (was 32); larger than 36 leaves no room for the '다음' chip
INK_CENTER = 0.79      # measured: glyph ink centre below the draw y, as a fraction of the drawn font size
CARD_SCALE = 1.3  # this card only (the user asked for it larger); grows left and down from the placed top-right corner

# CarrotPilot-style card (user's choice 2026-12-06): see-through black, thin white border, white text with a shadow
BORDER = rl.Color(255, 255, 255, 255)
BORDER_PX = 2
ROUNDNESS = .1
TEXT = rl.Color(255, 255, 255, 255)
SUBTLE = rl.Color(255, 255, 255, 255)
CHIP_TEXT = rl.Color(255, 255, 255, 255)
WHITE = rl.Color(255, 255, 255, 255)
SHADOW = rl.Color(0, 0, 0, 170)
SHADOW_PX = 3
# Local 2026-12-10: card backgrounds are fully see-through (the user's choice); a dark outline keeps the text readable
OUTLINE = ((-2, -2), (2, -2), (-2, 2), (SHADOW_PX, SHADOW_PX))

PHRASES = {
  ("turn", "left"): "좌회전", ("turn", "sharp left"): "급좌회전", ("turn", "right"): "우회전",
  ("turn", "sharp right"): "급우회전", ("turn", "uturn"): "유턴",
  ("off ramp", "slight left"): "왼쪽 출구", ("off ramp", "slight right"): "오른쪽 출구",
  ("fork", "left"): "왼쪽 방향", ("fork", "right"): "오른쪽 방향",
  ("arrive", "straight"): "목적지 도착", ("tollgate", "straight"): "톨게이트", ("notification", "straight"): "직진",
}
BASE_CHARS = set(map(chr, range(32, 127))) | set("·→…" + "".join(PHRASES.values()) + "다음분시간회전방향")


def _boot_id() -> str:
  try:
    with open(BOOT_ID_FILE) as f:
      return f.read().strip()
  except OSError:
    return ""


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


class _Guard:
  """Crash circuit breaker, as in onroad_speed_camera: file I/O only when visibility changes."""

  def __init__(self):
    self.disabled = False
    self.visible = False
    self._last_check = 0.0
    try:
      os.makedirs(GUARD_DIR, exist_ok=True)
      if os.path.exists(MARKER_FILE):
        with open(MARKER_FILE) as f:
          marked = f.read().split()
        current = _boot_id()
        if current and marked[:1] == [current] and _writer_alive(marked):
          pass  # another live process (the running UI) is drawing it: not a crash, leave its marker alone
        elif current and marked[:1] == [current]:
          os.replace(MARKER_FILE, DISABLED_FILE)
          cloudlog.error("carrot navi widget disabled: previous UI exited while it was drawing")
        else:
          os.remove(MARKER_FILE)
      self.disabled = os.path.exists(DISABLED_FILE)
    except OSError:
      cloudlog.exception("carrot navi widget guard unavailable; staying off")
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
          f.write(f"{_boot_id()} {os.getpid()}")
      elif os.path.exists(MARKER_FILE):
        os.remove(MARKER_FILE)
    except OSError:
      pass


class _StateReader:
  def __init__(self, path: str = STATE_FILE):
    self.path = path
    self._read_at = -1e9
    self._mtime = None
    self._data = None

  def get(self, now: float) -> dict | None:
    if now - self._read_at >= READ_EVERY_S:
      self._read_at = now
      try:
        mtime = os.stat(self.path).st_mtime_ns
        if mtime != self._mtime:
          with open(self.path, encoding="utf-8") as f:
            self._data = json.load(f)
          self._mtime = mtime
      except (OSError, ValueError):
        self._data, self._mtime = None, None
    data = self._data
    if not isinstance(data, dict):
      return None
    try:
      if not 0 <= now - float(data["mono"]) <= STALE_S or int(data["turn_type"]) < 0 or not data.get("maneuver"):
        return None
    except (KeyError, TypeError, ValueError):
      return None
    return data


class HangulFont:
  """A Korean font atlas (FONT_FILE) holding ASCII plus every character drawn so far."""

  def __init__(self, path: Path = FONT_FILE, size: int = FONT_SIZE):
    self.path, self.size = path, size
    self.font: Any = None
    self.failed = False  # a failed load is not retried: loading costs ~0.1 s, too much to repeat per frame
    self.scale = 1.0     # the UI profile's font_scale, as StarPilot's own text uses
    self.chars = set(BASE_CHARS)
    self._built_at = -1e9
    self._draw = getattr(rl, "_orig_draw_text_ex", rl.draw_text_ex)

  def ensure(self, *texts: str) -> bool:
    """Make sure the atlas exists (and, within the rebuild throttle, has these characters). False if unusable."""
    if self.failed:
      return False
    missing = set("".join(texts)) - self.chars
    if self.font is not None and not missing:
      return True
    now = time.monotonic()
    if self.font is not None and now - self._built_at < FONT_REBUILD_MIN_S:
      return True  # a later frame picks the new characters up
    if len(self.chars) + len(missing) > FONT_MAX_CHARS:
      self.chars = set(BASE_CHARS)
    self.chars |= missing
    self._built_at = now
    points = np.array(sorted(ord(c) for c in self.chars), dtype=np.int32)
    font = rl.load_font_ex(str(self.path), self.size, points, len(points))
    if font.texture.id in (0, rl.get_font_default().texture.id) or font.glyphCount == 0:
      if self.font is None:  # never loaded: give up; otherwise keep the old atlas, retry after the throttle
        self.failed = True
        cloudlog.error("carrot navi widget: Korean font unavailable; drawing without text")
      return self.font is not None
    rl.gen_texture_mipmaps(font.texture)
    rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
    if self.font is not None:
      rl.rl_draw_render_batch_active()  # draws already queued with the old atlas
      rl.unload_font(self.font)
    self.font = font
    return True

  def width(self, text: str, size: float) -> float:
    return rl.measure_text_ex(self.font, text, size * self.scale, 0).x  # noqa: TID251

  def draw(self, text: str, size: float, x: float, y: float, color) -> None:
    # a drop shadow keeps white text readable on the see-through card over a bright road
    for dx, dy in OUTLINE:
      self._draw(self.font, text, rl.Vector2(round(x) + dx, round(y) + dy), size * self.scale, 0, SHADOW)
    self._draw(self.font, text, rl.Vector2(round(x), round(y)), size * self.scale, 0, color)

  def fit(self, text: str, size: float, width: float) -> str:
    if self.width(text, size) <= width:
      return text
    while len(text) > 1 and self.width(text + "…", size) > width:
      text = text[:-1]
    return text + "…"


class _Icons:
  def __init__(self):
    self._textures = {}

  def get(self, maneuver: str, modifier: str):
    from openpilot.starpilot.ui.navigation_icons import ASSETS, MANIFEST, icon_name
    name = icon_name(maneuver, modifier)
    if name not in self._textures:
      data = (ASSETS / name).read_bytes()
      expected = MANIFEST[name]
      if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
        raise ValueError("Navigation artwork differs from its manifest")
      texture = rl.load_texture(str(ASSETS / name))
      if not texture.id:
        raise RuntimeError("Unable to load navigation artwork")
      rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      self._textures[name] = texture
    return self._textures[name]


_guard = _Guard()
_state = _StateReader()
_font = HangulFont()
_icons = _Icons()


def distance_label(meters: float) -> str:
  if meters < 1000:
    step = 10 if meters < 100 else (25 if meters < 500 else 50)
    return f"{int(round(meters / step) * step)} m"
  km = meters / 1000
  return f"{km:.0f} km" if km >= 10 else f"{km:.1f} km"


def duration_label(seconds: float) -> str:
  minutes = max(1, int(seconds // 60))  # whole minutes left, rounded down like the phone app
  return f"{minutes // 60}시간 {minutes % 60}분" if minutes >= 60 else f"{minutes}분"


def trip_label(distance_m: float, seconds: float, now: float | None = None) -> str:
  """CarrotPilot-style trip row: '37분(19:25) · 46 km' (minutes left, arrival clock time, distance left).
  CarrotPilot also writes '도착:' and decimals; dropping them keeps the row near its 48 size on this card."""
  text = ""
  if seconds > 0:
    eta = time.localtime((time.time() if now is None else now) + seconds)  # noqa: TID251 -- an arrival time needs the wall clock
    text = f"{max(1, int(seconds // 60))}분({eta.tm_hour:02d}:{eta.tm_min:02d})"  # rounded down like the phone app
  if distance_m > 0:
    text = f"{text} · {distance_label(distance_m)}" if text else distance_label(distance_m)
  return text


def _draw_shadowed(fonts, text, role, size, x, y, color) -> None:
  for dx, dy in OUTLINE:
    fonts.draw(text, role, size, x + dx, y + dy, SHADOW)
  fonts.draw(text, role, size, x, y, color)


def headline(data: dict) -> str:
  """What to say under the distance: the app's guidance text, else the direction names, else the maneuver."""
  if data.get("text"):
    return data["text"]
  direction = data.get("far") or data.get("near")
  phrase = PHRASES.get((data.get("maneuver"), data.get("modifier")), "")
  if direction:
    return f"{phrase} → {direction}" if phrase else direction
  return phrase


def card_rect(state):
  try:
    placed = state.customization["layouts"]["large"].get("nav_card")
  except (AttributeError, KeyError, TypeError):
    placed = None
  # Position only: 'enabled' is StarPilot's switch for its own (Mapbox) card and is off by default.
  x, y = (float(placed["x"]), float(placed["y"])) if placed is not None else DEFAULT_PLACE
  x += float(getattr(state, "viewport_width", 2160.0)) - 1860.0
  w = float(placed.get("width", DEFAULT_SIZE[0])) if placed is not None else DEFAULT_SIZE[0]
  h = float(placed.get("height", DEFAULT_SIZE[1])) if placed is not None else DEFAULT_SIZE[1]
  sw, sh = float(round(w * CARD_SCALE)), float(round(h * CARD_SCALE))
  return x + w - sw, y, sw, sh


def _own_card_enabled(state) -> bool:
  """Whether StarPilot draws its own navigation card in the large layout (it does when no placement is saved)."""
  try:
    placed = state.customization["layouts"]["large"].get("nav_card")
  except (AttributeError, KeyError, TypeError):
    return True
  return placed is None or bool(placed.get("enabled", True))


def _lane_change_notice(alert) -> bool:
  """Lane-change and bookmark notices draw text-only between the cards (onroad_alerts), so the card stays up for them."""
  try:
    from openpilot.starpilot.ui.onroad_state import is_quiet_notice
    return bool(is_quiet_notice(alert))
  except Exception:
    return False


_fit = {"width": None, "title": None}  # the text column's width, kept steady while only digits change
_LANE_MODIFIERS = ("straight", "left", "right", "slight left", "slight right", "uturn")


def shown_lanes(data: dict) -> tuple:
  """The lanes carrot_navi_ws wrote, as (usable, (direction,), direction); () unless every entry is well formed."""
  lanes = data.get("lanes")
  if not isinstance(lanes, list) or not 2 <= len(lanes) <= 10:
    return ()
  out = []
  for lane in lanes:
    if not isinstance(lane, list) or len(lane) != 2 or lane[1] not in _LANE_MODIFIERS:
      return ()
    out.append((lane[0] is True, (lane[1],), lane[1]))
  return tuple(out)


last_rect = None  # (x, y, w, h) drawn last frame, None when hidden: onroad_alerts keeps lane-change text clear of it


def _hidden_by_state(state) -> bool:
  if getattr(state, "navigation", None) is not None and _own_card_enabled(state):
    return True  # StarPilot's own navigation card is drawn in this place
  alert = getattr(state, "alert", None)
  if alert is not None and getattr(alert, "size", "none") != "none" and not _lane_change_notice(alert):
    return True
  return bool(getattr(state, "reverse_driver_camera", False))


_memo: dict = {}


def _layout(fonts, rect, title, goal, arrived, distance, near_next, after) -> dict:
  """Measure the card: one left-aligned text column beside the arrow, only as wide as its widest line (2026-12-11)."""
  full_x, y, full_w, h = rect
  scale = full_w / DEFAULT_SIZE[0]
  pad = FIT_PAD * scale
  header = h * .66
  icon_size = min(122 * scale, header - 6)
  column = pad * 2 + icon_size
  text_max = full_w - column - pad
  dist_size, text_size, small, chip_size = 66 * scale, 48 * scale, BOTTOM_TEXT_SIZE * scale, 28 * scale
  has_font = _font.font is not None
  first_w = (_font.width("도착", dist_size) if has_font else 0.) if arrived else fonts.measure(distance, FontRole.BOLD, dist_size).width
  chip_w = label_w = 0.
  if near_next and has_font:
    label_w = _font.width("다음", chip_size - 4)
    chip_w = label_w + chip_size + fonts.measure(after, FontRole.SEMI_BOLD, chip_size - 4).width + 44 * scale
    if first_w + 18 * scale + chip_w > text_max:
      chip_w = 0.
  title = _font.fit(title, text_size, text_max) if title else ""
  # the trip as two rows (time with arrival, then distance): the same letter size on a much narrower card
  rows = goal.split(" · ") if goal else []
  row_w = [_font.width(row, small) for row in rows]
  chip_after = row_w[-1] if len(rows) > 1 else first_w  # the next maneuver goes beside the shortest row
  needed = max([first_w, *row_w, _font.width(title, text_size) if title else 0, chip_after + 18 * scale + chip_w if chip_w else 0])
  _fit["width"] = steady_width(_fit["width"] if _fit["title"] == title else None, needed)
  _fit["title"] = title
  w = min(full_w, column + _fit["width"] + pad + 4)
  x = full_x + full_w - w  # the right edge stays where the card is placed
  return {"x": x, "w": w, "scale": scale, "pad": pad, "header": header, "icon_size": icon_size, "column": column, "dist_size": dist_size,
              "text_size": text_size, "small": small, "chip_size": chip_size, "has_font": has_font, "arrived": arrived, "distance": distance,
              "title": title, "rows": rows, "chip_w": chip_w, "label_w": label_w, "chip_after": chip_after, "after": after}


def _paint(fonts, lay: dict, y: float, h: float, icons) -> None:
  x, w, scale, pad, header, icon_size = lay["x"], lay["w"], lay["scale"], lay["pad"], lay["header"], lay["icon_size"]
  dist_size, text_size, small, chip_size = lay["dist_size"], lay["text_size"], lay["small"], lay["chip_size"]
  rows, title, chip_w = lay["rows"], lay["title"], lay["chip_w"]
  rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x, y, w, h), ROUNDNESS, 12, BORDER_PX, BORDER)
  icon, nxt = icons
  for off, tint in ((4, SHADOW), (0, WHITE)):
    rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                        rl.Rectangle(x + pad + off, y + (header - icon_size) / 2 + off, icon_size, icon_size), rl.Vector2(0, 0), 0, tint)

  tx = x + lay["column"]
  if not lay["arrived"]:
    _draw_shadowed(fonts, lay["distance"], FontRole.BOLD, dist_size, tx, y + 12 * scale, WHITE)
  elif lay["has_font"]:
    _font.draw("도착", dist_size, tx, y + 12 * scale, WHITE)
  if title:
    _font.draw(title, text_size, tx, y + 12 * scale + dist_size + 6 * scale, TEXT)
  centres = (y + h - 78 * scale, y + h - 30 * scale) if len(rows) > 1 else (y + header + (h - header) / 2,)
  for row, centre in zip(rows, centres, strict=False):
    # centre the glyph ink on the row: Noto Sans CJK KR ink sits ~0.79 of the drawn size below the draw y
    _font.draw(row, small, tx, centre - INK_CENTER * small * _font.scale, SUBTLE)
  if chip_w and nxt is not None:  # the next maneuver when it follows closely
    cx = tx + lay["chip_after"] + 18 * scale
    cy = (centres[-1] if len(rows) > 1 else y + 12 * scale + dist_size / 2 + 6 * scale) - (chip_size + 8) / 2
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(cx, cy, chip_w, chip_size + 8), .5, 8, BORDER_PX, BORDER)
    _font.draw("다음", chip_size - 4, cx + 12 * scale, cy + 6, CHIP_TEXT)
    ix = cx + lay["label_w"] + 20 * scale
    rl.draw_texture_pro(nxt, rl.Rectangle(0, 0, nxt.width, nxt.height), rl.Rectangle(ix, cy + 4, chip_size, chip_size),
                        rl.Vector2(0, 0), 0, WHITE)
    _draw_shadowed(fonts, lay["after"], FontRole.SEMI_BOLD, chip_size - 4, ix + chip_size + 8 * scale, cy + 5, CHIP_TEXT)


_cache = CardCache("carrot navi")


def render_carrot_navi(fonts, content, state=None) -> None:
  global last_rect
  now = time.monotonic()
  if not _guard.allowed(now):
    last_rect = None
    _guard.set_visible(False)
    return
  data = _state.get(now)
  rect = card_rect(state) if data is not None and state is not None and not _hidden_by_state(state) else None
  last_rect = rect
  if rect is None or data is None:
    _guard.set_visible(False)
    return
  _guard.set_visible(True)
  full_x, y, full_w, h = rect
  title = headline(data)
  goal = trip_label(float(data.get("goal_distance_m", 0) or 0), float(data.get("goal_seconds", 0) or 0)) \
    if data.get("goal_distance_m", 0) > 0 else ""
  _font.scale = float(getattr(getattr(fonts, "profile", None), "font_scale", 1.0))
  if not _font.ensure(title, goal, "다음", "도착"):
    title = goal = ""  # Korean font unavailable: icon and distances only
  arrived = data["maneuver"] == "arrive"
  distance = "" if arrived else distance_label(data["distance_m"])
  gap = data.get("next_distance_m", 0) - data["distance_m"]
  near_next = bool(data.get("next_maneuver") and 1 < gap <= NEXT_MAX_GAP_M and not arrived)
  after = distance_label(gap) if near_next else ""
  # Local 2026-12-17: everything the card shows; the layout is measured and the card painted again only when it changes
  inputs = (tuple(rect), title, goal, arrived, distance, data["maneuver"], data["modifier"], near_next, after,
            data.get("next_maneuver"), data.get("next_modifier"), _font.scale, _font.font is not None, id(_font.font))
  if _memo.get("inputs") != inputs:
    _memo["layout"] = _layout(fonts, rect, title, goal, arrived, distance, near_next, after)
    _memo["inputs"] = inputs
  lay = _memo["layout"]
  x, w = lay["x"], lay["w"]
  last_rect = (x, y, w, h)
  note_card_left(x)
  icons = (_icons.get(data["maneuver"], data["modifier"]),
           _icons.get(data["next_maneuver"], data["next_modifier"]) if lay["chip_w"] else None)
  _cache.draw(inputs, (x - 8, y - 8, w + 16, h + 16), lambda: _paint(fonts, lay, y, h, icons))

  # the app's lanes for the junction ahead, in the same bottom-centre place as StarPilot's own (display only)
  # any alert that would cover them has already hidden the whole card above
  if float(getattr(state, "viewport_width", 0.0)) >= CENTER_LANES_MIN_WIDTH:
    draw_center_lanes(lambda direction: _icons.get("turn", direction), shown_lanes(data))
