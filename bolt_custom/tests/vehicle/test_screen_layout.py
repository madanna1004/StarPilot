"""Large on-road screen: nothing from the paddle5 05a98e7 horizon layout draws over our cards."""
import unittest
from types import SimpleNamespace as NS

from openpilot.starpilot.ui import onroad_carrot_hud as hud
from openpilot.starpilot.ui import onroad_customization as oc
from openpilot.starpilot.ui.onroad_state import horizon_wheel_center
from openpilot.starpilot.ui.presentation import Profile

VIEWPORT = 2160.0

# The comma 3 layout this car uses (positions only).
LAYOUT = {"steering_wheel": {"x": 1589, "y": 75, "enabled": True, "size": 192},
          "nav_map": {"x": 1230, "y": 338, "enabled": True, "width": 560, "height": 360, "opacity": 50},
          "nav_card": {"x": 1230, "y": 708, "enabled": True}}


def document():
  doc = oc.default_document()
  for key, value in LAYOUT.items():
    doc["layouts"]["large"][key] = {**doc["layouts"]["large"][key], **value}
  return oc.validate_document(doc)


def overlap(a, b):
  ax, ay, aw, ah = a
  bx, by, bw, bh = b
  return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


class TestQuickAccessArrow(unittest.TestCase):
  def tearDown(self):
    hud.last_rect = None

  def test_arrow_spot_is_inside_the_card(self):
    self.assertTrue(overlap(hud.CARD, hud.QUICK_ACCESS_ARROW))

  def test_arrow_skipped_only_while_the_card_is_up(self):
    hud.last_rect = None
    self.assertFalse(hud.covers_corner_hint())
    hud.last_rect = hud.CARD
    self.assertTrue(hud.covers_corner_hint())
    hud.last_rect = (900.0, 100.0, 200.0, 200.0)
    self.assertFalse(hud.covers_corner_hint())

  def test_shell_checks_the_card_before_drawing_the_arrow(self):
    from openpilot.starpilot.ui import onroad
    hud.last_rect = hud.CARD
    self.assertTrue(onroad._carrot_hud_covers_corner())
    hud.last_rect = None
    self.assertFalse(onroad._carrot_hud_covers_corner())


class TestModelSourceIcon(unittest.TestCase):
  def test_clear_of_wheel_map_and_nav_card(self):
    doc = document()
    box = hud.model_source_box(VIEWPORT)
    state = NS(customization=doc, viewport_width=VIEWPORT, right_hand_drive=False)
    cx, cy = horizon_wheel_center(state)
    size = oc.widget_size(doc, Profile.LARGE, "steering_wheel")[0]
    wheel = (cx - size / 2, cy - size / 2, size, size)
    shift = VIEWPORT - oc.ROAD_BASE_WIDTH
    m = doc["layouts"]["large"]["nav_map"]
    nav_map = (m["x"] + shift, m["y"], m["width"], m["height"])
    nav_card_top = doc["layouts"]["large"]["nav_card"]["y"]
    self.assertFalse(overlap(box, wheel), (box, wheel))
    self.assertFalse(overlap(box, nav_map), (box, nav_map))
    self.assertLess(box[1] + box[3], nav_card_top)

  def test_on_screen(self):
    x, y, w, h = hud.model_source_box(VIEWPORT)
    self.assertGreaterEqual(x, 30)
    self.assertLessEqual(x + w, VIEWPORT - 30)
    self.assertGreaterEqual(y, 30)


if __name__ == "__main__":
  unittest.main()
