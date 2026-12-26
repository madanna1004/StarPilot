"""Local (Bolt EV comma 3, 2026-12-17): draw our on-road cards from a stored picture while their content is unchanged.

On comma 3 the UI runs on the small cores below the driving processes, so a frame that takes a few ms longer slips to the
next display refresh: after the paddle5 05a98e7 update the onroad UI fell from ~20 to ~15 fps. Our cards repaint the same
text every frame; with this they repaint only when what they show changes and otherwise cost one textured quad.

A card passes a hashable key of everything it shows, its screen rectangle and a paint callback. While the key and the
rectangle stay the same, the stored picture is drawn. A new key is painted directly that frame (nothing waits) and, once
it has stayed the same for two frames, stored before the next frame (outside any render target, through the app's
render-prepare hook, like the map). The picture keeps premultiplied color and plain coverage alpha, as the corner hint
does, so translucent fills and text shadows look the same as when drawn directly.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Hashable

from openpilot.starpilot.ui.raylib import rl

# GL blend factors: color = src * srcAlpha + dst * (1 - srcAlpha); alpha = src * 1 + dst * (1 - srcAlpha)
_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _FUNC_ADD = 0x0302, 0x0303, 1, 0x8006


def color_key(color) -> tuple:
  return (color.r, color.g, color.b, color.a) if color is not None else ()


class CardCache:
  def __init__(self, name: str, enabled: bool = True):
    self.name = name
    self.enabled = enabled
    self._texture = None
    self._size = (0, 0)
    self._key: Hashable | None = None     # key of the stored picture
    self._rect = None                     # rectangle the stored picture was painted for
    self._seen: tuple | None = None       # (key, rect) requested last frame
    self._pending: tuple | None = None    # (key, rect, paint) to store before the next frame
    self._registered = False
    self.stored = 0                       # pictures stored (for tests and timing reports)
    self.reused = 0                       # frames drawn from the stored picture

  # ---- frame side ----
  def draw(self, key: Hashable, rect: tuple[float, float, float, float], paint: Callable[[], None]) -> None:
    x, y, w, h = rect
    rect = (float(x), float(y), float(w), float(h))
    if not self.enabled or rect[2] < 1 or rect[3] < 1:
      paint()
      return
    if self._texture is not None and key == self._key and rect == self._rect:
      self._blit(rect)
      self.reused += 1
      self._seen = (key, rect)
      return
    paint()
    if self._seen == (key, rect):  # the same for two frames: worth storing
      self._pending = (key, rect, paint)
      self._register()
    self._seen = (key, rect)

  def _blit(self, rect) -> None:
    if self._texture is None:
      return
    x, y = rect[0], rect[1]
    tw, th = self._size
    rl.begin_blend_mode(rl.BlendMode.BLEND_ALPHA_PREMULTIPLY)
    try:
      rl.draw_texture_pro(self._texture.texture, rl.Rectangle(0, 0, tw, -th), rl.Rectangle(round(x), round(y), tw, th),
                          rl.Vector2(0, 0), 0.0, rl.WHITE)
    finally:
      rl.end_blend_mode()

  # ---- before the next frame, outside any render target ----
  def _register(self) -> None:
    if self._registered:
      return
    try:
      from openpilot.system.ui.lib.application import gui_app
      gui_app.add_render_prepare(self.prepare, self.close)
      self._registered = True
    except Exception:
      self.enabled = False

  def prepare(self) -> None:
    pending, self._pending = self._pending, None
    if pending is None:
      return
    key, rect, paint = pending
    x, y, w, h = rect
    need = (math.ceil(w) + 1, math.ceil(h) + 1)  # the whole texture is drawn back, so it is exactly the card's size
    try:
      if self._texture is None or self._size != need:
        if self._texture is not None:
          rl.unload_render_texture(self._texture)
        self._texture = rl.load_render_texture(*need)
        self._size = need
        if not self._texture.id:
          raise RuntimeError("no render texture")
      rl.begin_texture_mode(self._texture)
      try:
        rl.clear_background(rl.BLANK)
        rl.rl_set_blend_factors_separate(_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _ONE_MINUS_SRC_ALPHA, _FUNC_ADD, _FUNC_ADD)
        rl.begin_blend_mode(rl.BlendMode.BLEND_CUSTOM_SEPARATE)
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(-round(x), -round(y), 0)
          paint()
        finally:
          rl.rl_pop_matrix()
          rl.end_blend_mode()
      finally:
        rl.end_texture_mode()
      self._key, self._rect = key, rect
      self.stored += 1
    except Exception:
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception(f"{self.name} card cache failed; drawing directly")
      self.enabled = False
      self.close()

  def close(self) -> None:
    if self._texture is not None:
      try:
        rl.unload_render_texture(self._texture)
      except Exception:
        pass
    self._texture = None
    self._key = self._rect = self._pending = None
