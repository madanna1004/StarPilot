"""Our on-road cards drawn from a stored picture (2026-12-17): repainted only when what they show changes.

The pixels were compared on the comma (stored picture vs direct drawing, max difference 2/255); these tests pin the
when-to-repaint rules, the fallback, and that each card's key covers everything it shows.
"""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from openpilot.starpilot.ui import onroad_card_cache as cc
from openpilot.starpilot.ui import onroad_carrot_hud as hud
from openpilot.starpilot.ui import onroad_carrot_navi as navi


class FakeRl:
  """Just enough raylib for the cache: records blits and stored pictures."""
  def __init__(self, fail=False):
    self.fail, self.blits, self.textures = fail, 0, 0
    self.BlendMode = NS(BLEND_ALPHA_PREMULTIPLY=1, BLEND_CUSTOM_SEPARATE=2)
    self.WHITE = self.BLANK = object()
    self.Rectangle = self.Vector2 = lambda *a: a
    for name in ("begin_blend_mode", "end_blend_mode", "begin_texture_mode", "end_texture_mode", "clear_background",
                 "rl_set_blend_factors_separate", "rl_push_matrix", "rl_pop_matrix", "rl_translatef", "unload_render_texture"):
      setattr(self, name, lambda *a: None)

  def load_render_texture(self, w, h):
    if self.fail:
      raise RuntimeError("no GPU memory")
    self.textures += 1
    return NS(id=1, texture=NS(id=1, width=w, height=h))

  def draw_texture_pro(self, *a):
    self.blits += 1


class Frames:
  """Runs frames the way the app does: the frame, then the render-prepare callbacks before the next one."""
  def __init__(self, cache, fake):
    self.cache, self.fake, self.prepares = cache, fake, {}
    self.patches = [mock.patch.object(cc, "rl", fake),
                    mock.patch("openpilot.system.ui.lib.application.gui_app.add_render_prepare",
                               side_effect=lambda cb, cleanup: self.prepares.__setitem__(cb, cleanup))]

  def __enter__(self):
    for p in self.patches:
      p.start()
    return self

  def __exit__(self, *exc):
    for p in self.patches:
      p.stop()

  def frame(self, key, rect=(10, 20, 300, 100)):
    painted = []
    self.cache.draw(key, rect, lambda: painted.append(key))
    for prepare in list(self.prepares):
      prepare()
    return painted


class TestCardCache(unittest.TestCase):
  def test_unchanged_card_is_painted_once_then_reused(self):
    cache, fake = cc.CardCache("t"), FakeRl()
    with Frames(cache, fake) as f:
      self.assertEqual(f.frame("a"), ["a"])          # first sight: drawn directly
      self.assertEqual(f.frame("a"), ["a", "a"])     # same twice: drawn, and stored before the next frame
      blits = fake.blits
      for _ in range(10):
        self.assertEqual(f.frame("a"), [])           # then only the stored picture
      self.assertEqual(fake.blits - blits, 10)
      self.assertEqual(cache.stored, 1)

  def test_changed_content_is_drawn_the_same_frame(self):
    cache, fake = cc.CardCache("t"), FakeRl()
    with Frames(cache, fake) as f:
      for _ in range(3):
        f.frame("80 km/h")
      self.assertEqual(f.frame("90 km/h"), ["90 km/h"])  # never one frame of the old picture
      self.assertEqual(f.frame("90 km/h")[:1], ["90 km/h"])
      self.assertEqual(f.frame("90 km/h"), [])
      self.assertEqual(cache.stored, 2)

  def test_moved_card_is_repainted(self):
    cache, fake = cc.CardCache("t"), FakeRl()
    with Frames(cache, fake) as f:
      for _ in range(3):
        f.frame("a")
      self.assertEqual(f.frame("a", rect=(12, 20, 300, 100)), ["a"])

  def test_content_changing_every_frame_never_stores(self):
    cache, fake = cc.CardCache("t"), FakeRl()
    with Frames(cache, fake) as f:
      for i in range(20):
        self.assertEqual(f.frame(i), [i])
      self.assertEqual(cache.stored, 0)
      self.assertEqual(fake.textures, 0)

  def test_storing_failure_falls_back_to_direct_drawing(self):
    cache, fake = cc.CardCache("t"), FakeRl(fail=True)
    with Frames(cache, fake) as f, mock.patch("openpilot.common.swaglog.cloudlog.exception"):
      for _ in range(5):
        self.assertEqual(f.frame("a"), ["a"])
      self.assertFalse(cache.enabled)
      self.assertEqual(fake.blits, 0)

  def test_close_forgets_the_picture(self):
    cache, fake = cc.CardCache("t"), FakeRl()
    with Frames(cache, fake) as f:
      for _ in range(3):
        f.frame("a")
      cache.close()
      self.assertEqual(f.frame("a")[:1], ["a"])  # drawn directly again (and stored afresh)


def hud_inputs(**over):
  values = {"speed": (0, 0, 0, 72.0), "limit": ("LIMIT", 80, None, False), "overspeed": False,
                "chips": [("CPU", "37%", False), ("MEM", "61%", False), ("DISK", "12%", False)], "gear": "L", "fix": True,
                "mode": ("LAT", hud.rl.Color(255, 160, 0, 255))}
  values.update(over)
  return [mock.patch.object(hud, "speed_values", return_value=values["speed"]),
          mock.patch.object(hud, "limit_info", return_value=values["limit"]),
          mock.patch.object(hud, "camera_overspeed", return_value=values["overspeed"]),
          mock.patch.object(hud, "device_chips", return_value=values["chips"]),
          mock.patch.object(hud, "gear_letter", return_value=values["gear"]),
          mock.patch.object(hud, "gps_fix", return_value=values["fix"]),
          mock.patch.object(hud, "mode_text", return_value=values["mode"])]


def hud_content(now, state=None, **over):
  state = state if state is not None else NS(personality=1)
  patches = hud_inputs(**over)
  for p in patches:
    p.start()
  try:
    return hud.card_content(state, None, now)
  finally:
    for p in patches:
      p.stop()


class TestHudKey(unittest.TestCase):
  def test_key_is_hashable_and_steady_while_nothing_blinks(self):
    a, b = hud_content(10.0), hud_content(10.3)  # different blink phases
    hash(a)
    self.assertEqual(a, b)

  def test_blink_phase_counts_while_something_blinks(self):
    hot = [("CPU", "95%", True), ("MEM", "61%", False), ("DISK", "12%", False)]
    phases = {hud_content(10.0 + i * 0.05, chips=hot)[1] for i in range(40)}
    self.assertEqual(phases, {True, False})
    phases = {hud_content(10.0 + i * 0.05, overspeed=True)[1] for i in range(40)}
    self.assertEqual(phases, {True, False})

  def test_everything_shown_is_in_the_key(self):
    base = hud_content(10.0)
    for change in ({"limit": ("LIMIT", 60, None, False)}, {"limit": ("LIMIT", 80, None, True)}, {"limit": None},
                   {"chips": [("CPU", "38%", False), ("MEM", "61%", False), ("DISK", "12%", False)]},
                   {"gear": "D"}, {"fix": False}, {"mode": ("OFF", hud.rl.Color(128, 128, 128, 255))},
                   {"mode": ("LAT", hud.rl.Color(250, 160, 0, 255))}):
      with self.subTest(change=change):
        self.assertNotEqual(hud_content(10.0, **change), base)
    self.assertNotEqual(hud_content(10.0, state=NS(personality=2)), base)  # following-distance bars

  def test_picture_box_covers_the_card_outline(self):
    x, y, w, h = hud.CACHE_BOX
    dx, dy, dw, dh = hud.DRAWN
    self.assertTrue(x <= dx - 2 and y <= dy - 2 and x + w >= dx + dw + 2 and y + h >= dy + dh + 2)


class TestNaviKey(unittest.TestCase):
  RECT = (1270.0, 355.0, 728.0, 331.5)

  def run_frames(self, datas):
    keys, layouts = [], []
    font = NS(font=object(), scale=1.0, ensure=lambda *t: True, width=lambda t, s: len(t) * s * .5,
              fit=lambda t, s, w: t, draw=lambda *a: None)
    fonts = NS(profile=NS(font_scale=1.0), measure=lambda t, r, s: NS(width=len(t) * s * .5))
    real_layout = navi._layout
    with mock.patch.object(navi, "_guard", NS(allowed=lambda now: True, set_visible=lambda v: None)), \
         mock.patch.object(navi, "_state", NS(get=lambda now: datas.pop(0))), \
         mock.patch.object(navi, "card_rect", return_value=self.RECT), \
         mock.patch.object(navi, "_hidden_by_state", return_value=False), \
         mock.patch.object(navi, "_font", font), \
         mock.patch.object(navi, "_icons", NS(get=lambda m, d: NS(width=1, height=1))), \
         mock.patch.object(navi, "note_card_left"), \
         mock.patch.object(navi, "_memo", {}), \
         mock.patch.object(navi, "_layout", side_effect=lambda *a: layouts.append(1) or real_layout(*a)), \
         mock.patch.object(navi, "_cache", NS(draw=lambda key, rect, paint: keys.append(key))):
      while datas:
        navi.render_carrot_navi(fonts, None, NS(viewport_width=1000.0))
    return keys, layouts

  def data(self, **over):
    d = {"maneuver": "turn", "modifier": "left", "distance_m": 300.0, "road_name": "강남대로",
         "next_maneuver": "turn", "next_modifier": "right", "next_distance_m": 450.0}
    d.update(over)
    return d

  def test_same_guidance_is_measured_once_and_keeps_its_key(self):
    keys, layouts = self.run_frames([self.data() for _ in range(5)])
    self.assertEqual(len(set(keys)), 1)
    self.assertEqual(len(layouts), 1)

  def test_distance_that_reads_the_same_keeps_the_picture(self):
    keys, _ = self.run_frames([self.data(), self.data(distance_m=296.0)])  # both read "300 m"
    self.assertEqual(keys[0], keys[1])

  def test_new_distance_or_turn_changes_the_key(self):
    for change in ({"distance_m": 250.0}, {"modifier": "right"}, {"maneuver": "arrive"},
                   {"next_modifier": "left"}, {"next_distance_m": 2000.0}):
      with self.subTest(change=change):
        keys, layouts = self.run_frames([self.data(), self.data(**change)])
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual(len(layouts), 2)


if __name__ == "__main__":
  unittest.main()
