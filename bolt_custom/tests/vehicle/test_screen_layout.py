"""Large on-road screen, layout A (2026-12-17): our cards and the paddle5 05a98e7 horizon layout do not overlap."""
import unittest
from types import SimpleNamespace as NS

from openpilot.starpilot.ui import onroad_carrot_hud as hud
from openpilot.starpilot.ui import onroad_customization as oc
from openpilot.starpilot.ui import onroad_speed_camera as cam
from openpilot.starpilot.ui.onroad_state import horizon_wheel_center
from openpilot.starpilot.ui.presentation import Profile

VIEWPORT = 2160.0
SHIFT = VIEWPORT - oc.ROAD_BASE_WIDTH

# The comma 3 layout this car uses (positions only).
LAYOUT = {"current_speed": {"x": 640, "y": 30, "enabled": True, "scale": 100, "opacity": 0},
          "clock": {"x": -120, "y": 30, "enabled": True},
          "steering_wheel": {"x": 1589, "y": 75, "enabled": True, "size": 192},
          "nav_map": {**hud.NAV_MAP_PLACEMENT, "enabled": True, "opacity": 50},
          "nav_card": {"x": 1230, "y": 708, "enabled": True},
          "driver_monitor": {"x": hud.DM_PLACEMENT[0], "y": hud.DM_PLACEMENT[1], "enabled": True, "size": 128}}

# Fixed screen boxes (x, y, w, h) of things drawn by the horizon layout on a 2160 x 1080 screen.
QUICK_ACCESS = hud.QUICK_ACCESS_ARROW
CENTRE_LANES = (682.0, 692.0, 594.0, 154.0)
LEAD_DISTANCE = (690.0, 495.0, 430.0, 180.0)
CLOCK_BOX = (79.0, 53.0, 416.0, 214.0)  # the user's preferred clock size: must not change
CEM_GAUGE = (1402.0, 76.0, 250.0, 149.0)


def document():
  doc = oc.default_document()
  for key, value in LAYOUT.items():
    if key in doc["layouts"]["large"]:
      doc["layouts"]["large"][key] = {**doc["layouts"]["large"][key], **value}
  return oc.validate_document(doc)


def overlap(a, b):
  ax, ay, aw, ah = a
  bx, by, bw, bh = b
  return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def state(doc):
  return NS(customization=doc, viewport_width=VIEWPORT, right_hand_drive=False)


def sign_box(doc, text_width=270.0):
  cx, cy = cam.sign_center(state(doc), text_width)
  r = cam.CLOCK_SIGN_RADIUS
  return cx - r, cy - r, 2 * r + cam.TEXT_GAP + text_width, 2 * r


class TestCornerCard(unittest.TestCase):
  def tearDown(self):
    hud.last_rect = None

  def test_card_ends_above_the_quick_access_arrow(self):
    x, y, w, h = hud.CARD
    self.assertLess(y + h, QUICK_ACCESS[1])
    self.assertFalse(overlap(hud.DRAWN, QUICK_ACCESS))

  def test_arrow_stays_visible_with_the_card_up(self):
    hud.last_rect = hud.DRAWN
    self.assertFalse(hud.covers_corner_hint())
    from openpilot.starpilot.ui import onroad
    self.assertFalse(onroad._carrot_hud_covers_corner())

  def test_arrow_still_skipped_if_something_covers_it(self):
    hud.last_rect = (40.0, 950.0, 200.0, 100.0)
    self.assertTrue(hud.covers_corner_hint())

  def test_two_chip_rows_fit_in_the_card(self):
    x, y, w, h = hud.CARD
    self.assertGreaterEqual(h - 2 * hud.PAD, 90.0 + 95.0 + 20.0)  # device chips, gap, mode/limit/GPS boxes

  def test_side_column_clear_of_card_and_lanes(self):
    gear = hud.GEAR_BOX
    bars = (gear[0], hud.BARS_TOP, gear[2], hud.BARS_HEIGHT)
    for box in (gear, bars, hud.DM_INK):
      with self.subTest(box=box):
        self.assertFalse(overlap(box, hud.CARD))
        self.assertFalse(overlap(box, CENTRE_LANES))
        self.assertLessEqual(box[1] + box[3], hud.CARD[1] + hud.CARD[3])
    self.assertFalse(overlap(bars, gear))
    self.assertFalse(overlap(hud.DM_INK, bars))
    self.assertGreaterEqual(hud.DM_INK[1], hud.DM_TOP)


class TestCameraSign(unittest.TestCase):
  def test_centred_under_the_current_speed(self):
    doc = document()
    cx, bottom = cam.speed_anchor(state(doc))
    self.assertAlmostEqual(cx, 640 + SHIFT * 0.5 + oc.widget_size(doc, Profile.LARGE, "current_speed")[0] / 2)
    x, y, w, h = sign_box(doc)
    self.assertAlmostEqual(x + w / 2, cx)
    self.assertGreaterEqual(y, bottom)

  def test_clear_of_neighbours(self):
    doc = document()
    for width in (150.0, 270.0, 330.0):  # short and long distance / label text
      box = sign_box(doc, width)
      for other in (CLOCK_BOX, LEAD_DISTANCE, hud.DRAWN):
        with self.subTest(width=width, other=other):
          self.assertFalse(overlap(box, other))

  def test_falls_back_under_the_screen_centre(self):
    doc = document()
    doc["layouts"]["large"]["current_speed"]["enabled"] = False
    self.assertEqual(cam.speed_anchor(state(doc)), (1080.0, 250.0))


class TestClockKept(unittest.TestCase):
  def test_clock_box_unchanged(self):
    doc = document()
    placed = oc.placement(doc, "large", oc.CLOCK_WIDGET)
    self.assertEqual((placed["x"], placed["y"]), (-120, 30))
    self.assertFalse(overlap(CLOCK_BOX, hud.DRAWN))


def wheel_box(doc):
  cx, cy = horizon_wheel_center(state(doc))
  size = oc.widget_size(doc, Profile.LARGE, "steering_wheel")[0]
  return cx - size / 2, cy - size / 2, size, size


def wheel_ink(doc):
  """The drawn wheel: 104 px of the 192 px widget box (measured), plus a few px of margin."""
  cx, cy = horizon_wheel_center(state(doc))
  half = 0.3 * oc.widget_size(doc, Profile.LARGE, "steering_wheel")[0]
  return cx - half, cy - half, 2 * half, 2 * half


def map_box(doc):
  m = doc["layouts"]["large"]["nav_map"]
  return m["x"] + SHIFT, m["y"], m["width"], m["height"]


class TestModelSourceIcon(unittest.TestCase):
  def test_left_of_the_wheel_and_level_with_it(self):
    doc = document()
    x, y, w, h = hud.model_source_box(VIEWPORT)
    wx, wy, ws, _ = wheel_box(doc)
    self.assertLessEqual(x + w, wx)
    self.assertGreater(x + w, wx - 30)  # right beside it
    self.assertAlmostEqual(y + h / 2, wy + ws / 2, delta=4)

  def test_clear_of_neighbours(self):
    doc = document()
    box = hud.model_source_box(VIEWPORT)
    for other in (wheel_box(doc), map_box(doc), CEM_GAUGE):
      with self.subTest(other=other):
        self.assertFalse(overlap(box, other))

  def test_on_screen(self):
    x, y, w, h = hud.model_source_box(VIEWPORT)
    self.assertGreaterEqual(x, 30)
    self.assertLessEqual(x + w, VIEWPORT - 30)
    self.assertGreaterEqual(y, 30)


class TestBiggerMap(unittest.TestCase):
  def test_saved_spot_is_valid_and_bigger(self):
    doc = document()
    m = doc["layouts"]["large"]["nav_map"]
    self.assertEqual({k: m[k] for k in hud.NAV_MAP_PLACEMENT}, hud.NAV_MAP_PLACEMENT)  # not clamped by the layout rules
    self.assertGreaterEqual(m["width"] * m["height"], 1.5 * 560 * 360)

  def test_clear_of_neighbours(self):
    doc = document()
    box = map_box(doc)
    self.assertLessEqual(box[0] + box[2], VIEWPORT - 30)
    self.assertLess(box[1] + box[3], doc["layouts"]["large"]["nav_card"]["y"])
    for other in (wheel_ink(doc), CEM_GAUGE, sign_box(doc, 330.0), LEAD_DISTANCE, CENTRE_LANES):
      with self.subTest(other=other):
        self.assertFalse(overlap(box, other))


if __name__ == "__main__":
  unittest.main()
