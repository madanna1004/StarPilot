"""With RetainCameraSaturation on, the comma shows the road camera as recorded (user, 2026-12-24): no colour grade, no
darker shadows, no dark fade over the top. Off, StarPilot's own look stays. No window, no GPU."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

from openpilot.starpilot.ui import camera_color, onroad


class TestColour(unittest.TestCase):
  def test_every_state_of_a_drive_is_plain(self):
    for started, lateral, engaged in ((True, False, False), (True, True, False), (True, True, True)):
      ui = NS(started=started, status=(lateral, engaged))
      self.assertEqual(camera_color.road_color_strength(ui, retain_saturation=True), camera_color.PLAIN_CAMERA)

  def test_the_plain_picture_is_the_recorded_one(self):
    curve, saturation = camera_color.camera_color_curve(camera_color.PLAIN_CAMERA)
    np.testing.assert_array_equal(curve[512:768], np.arange(256))  # 512 is black, 767 white; the rest is outside
    self.assertEqual((saturation, curve[:512].max(), curve[768:].min()), (1.0, 0, 255))

  def test_the_shader_leaves_before_it_changes_anything(self):
    body = camera_color.ROAD_COLOR_SHADER.split("{", 1)[1]
    before, after = body.split("if (strength > 1.5) return rgb;")
    self.assertEqual([line.strip() for line in before.splitlines() if "rgb =" in line], ["rgb = clamp(rgb, 0.0, 1.0);"])
    self.assertIn("strength <= 0.2", after)
    self.assertGreater(camera_color.PLAIN_CAMERA, 1.5)

  def test_starpilots_own_strengths_never_reach_it(self):
    for strength in (0.2, 0.45, 1.0):
      self.assertLess(strength, 1.5)
      self.assertFalse(np.array_equal(camera_color.camera_color_curve(strength)[0][512:768], np.arange(256)))


class TestFade(unittest.TestCase):
  def fades(self, plain, camera=True):
    """How often the dark fade is drawn: the view stops right after it, at the first thing that comes next."""
    view = object.__new__(onroad.OnroadView)
    view.projection_viewport, view.camera_layer, view.background_layer = None, mock.Mock(), mock.Mock()
    view._boost_state = lambda state, target: state
    if plain is not None:
      view.plain_camera = lambda: plain

    class Stop(Exception):
      pass

    class State(NS):
      @property
      def horizon_layout(self):
        raise Stop

    state = State(viewport_width=2160, customization={}, camera_available=camera)
    with mock.patch.object(onroad, "draw_top_scrim") as fade, mock.patch.object(onroad, "displayed_edge_color"), \
         mock.patch.object(onroad.rl, "draw_rectangle_rec"), mock.patch.object(onroad.clip, "begin_scissor_mode"), \
         mock.patch.object(onroad.clip, "end_scissor_mode"):
      with self.assertRaises(Stop):
        view._large(state)
    self.assertEqual(view.camera_layer.call_count, int(camera))
    return fade.call_count

  def test_no_fade_over_the_plain_camera(self):
    self.assertEqual(self.fades(True), 0)

  def test_the_fade_stays_otherwise(self):
    self.assertEqual(self.fades(False), 1)
    self.assertEqual(self.fades(None), 1)  # a view nobody told: previews
    self.assertEqual(self.fades(True, camera=False), 1)  # no picture: as before


if __name__ == "__main__":
  unittest.main()
