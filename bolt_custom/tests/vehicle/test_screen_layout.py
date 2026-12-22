"""Large on-road screen: our cards and the paddle5 05a98e7 horizon layout do not overlap, in layout A (2026-12-17)
and in StarPilot's default layout, which the comma draws when no layout is saved (2026-12-22)."""
import ast
import importlib
import importlib.util
import inspect
import json
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from openpilot.starpilot.ui import onroad_carrot_hud as hud
from openpilot.starpilot.ui import onroad_customization as oc
from openpilot.starpilot.ui import onroad_speed_camera as cam
from openpilot.starpilot.ui.onroad_state import AlertSize, horizon_wheel_center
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
  doc["centerSpeedDisplay"] = True  # the speed at x 640 is the centred speed display (HORIZON_CENTER_SPEED_X)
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


# StarPilot's default layout (no OnroadCustomizations saved): ink boxes (x, y, w, h) measured from the comma UI's own
# layout preview, 2160 x 1080, 2026-12-22.
DEFAULT_INK = {"current_speed": (87.0, 84.0, 411.0, 190.0), "cruise_limits": (1896.0, 72.0, 184.0, 228.0),
               "steering_wheel": (1963.0, 868.0, 104.0, 104.0), "torque_bar": (654.0, 906.0, 772.0, 123.0),
               "following_distance": (104.0, 836.0, 88.0, 142.0), "driver_monitor": (321.0, 872.0, 70.0, 94.0)}


def default_document():
  return oc.validate_document(oc.default_document())


def traffic_signal_box(lights=5):
  from openpilot.starpilot.ui import onroad_traffic_signal as ts
  d = 2 * ts.LIGHT_RADIUS
  w = lights * d + (lights - 1) * ts.LIGHT_GAP
  return 1080.0 - w / 2 - ts.PAD, 30.0 + ts.ROW_OFFSET_Y - ts.LIGHT_RADIUS - ts.PAD, w + 2 * ts.PAD, d + 2 * ts.PAD


class TestCameraSignDefaultLayout(unittest.TestCase):
  def test_right_under_the_speed_as_drawn(self):
    x, y, w, h = sign_box(default_document())
    sx, sy, sw, sh = DEFAULT_INK["current_speed"]
    self.assertGreaterEqual(y, sy + sh)
    self.assertLess(y - (sy + sh), 60)
    self.assertGreaterEqual(x, 30)
    self.assertLess(x, sx + sw)

  def test_clear_of_everything_around_it(self):
    from openpilot.starpilot.ui import onroad_carrot_navi as navi
    doc = default_document()
    others = [*DEFAULT_INK.items(), ("phone navi card", navi.card_rect(state(doc))), ("lead distance", LEAD_DISTANCE),
              ("centre lanes", CENTRE_LANES), ("traffic signal", traffic_signal_box())]
    for width in (150.0, 270.0, 330.0):
      box = sign_box(doc, width)
      self.assertLessEqual(box[1] + box[3], 1050)
      for name, other in others:
        with self.subTest(width=width, other=name):
          self.assertFalse(overlap(box, other))


class TestCameraSignCode(unittest.TestCase):
  def test_every_name_it_imports_exists(self):
    """The old spot under the speed card imported names upstream had removed: ImportError on every frame."""
    for node in ast.walk(ast.parse(inspect.getsource(cam))):
      if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("openpilot."):
        module = importlib.import_module(node.module)
        for alias in node.names:
          with self.subTest(module=node.module, name=alias.name):
            self.assertTrue(hasattr(module, alias.name))

  def test_korean_labels_are_in_the_font_atlas_from_the_start(self):
    from openpilot.starpilot.ui.presentation import TRANSLATIONS_DIR
    letters = set(TRANSLATIONS_DIR.joinpath("app_ko.po").read_text(encoding="utf-8"))
    for label in ("과속 카메라", "구간 단속"):
      with self.subTest(label=label):
        self.assertLessEqual(set(label), letters)


class TestCameraSource(unittest.TestCase):
  NDA = (60.0, 400.0, False, 50.0)
  PHONE = (50.0, 320.0, False, 37.0)

  def pick(self, nda, phone, alert=AlertSize.NONE):
    with mock.patch.object(cam, "camera_state", return_value=nda), mock.patch.object(hud, "phone_camera", return_value=phone):
      return cam.current_camera(NS(data={}), NS(alert=NS(size=alert), reverse_driver_camera=False), 0.0)

  def test_phone_camera_when_nda_has_none(self):
    self.assertEqual(self.pick(None, self.PHONE), self.PHONE)

  def test_nda_first(self):
    self.assertEqual(self.pick(self.NDA, self.PHONE), self.NDA)

  def test_hidden_under_a_full_alert(self):
    self.assertIsNone(self.pick(self.NDA, self.PHONE, AlertSize.FULL))

  def test_nothing_when_neither_has_one(self):
    self.assertIsNone(self.pick(None, None))



# The layout the user set on 2026-12-22, kept in bolt_custom/layout (restore_layout.py saves it after a reinstall):
# clock top left, speed-limit card right of it, speed centred at the top, wheel top right, phone navi card bottom right.
LAYOUT_FILE = Path(__file__).resolve().parents[2] / "layout" / "onroad_layout.json"
# Ink boxes (x, y, w, h) measured from the comma UI's own preview of that layout, 2160 x 1080, 2026-12-22.
LAYOUT_1222_INK = {"clock": (81.0, 53.0, 412.0, 214.0), "cruise_limits": (543.0, 52.0, 183.0, 227.0),
                   "current_speed": (883.0, 58.0, 394.0, 174.0), "steering_wheel": (1933.0, 119.0, 103.0, 103.0)}
SPEED_RIGHT = 1105.0  # right edge of the speed number, just left of the line before MAX: the number grows left
DIGIT_WIDTH = 111.0   # "49" drew 222 px wide


def layout_1222():
  return oc.validate_document(json.loads(LAYOUT_FILE.read_text(encoding="utf-8")))


class TestLayout1222(unittest.TestCase):
  def test_saved_file_is_a_valid_layout(self):
    doc = layout_1222()
    large = doc["layouts"]["large"]
    self.assertTrue(doc["centerSpeedDisplay"])
    self.assertTrue(doc["clock24Hour"])  # "7:30 PM" at this size runs off the left edge; "19:30" fits
    self.assertTrue(large["clock"]["enabled"])
    self.assertFalse(large["nav_card"]["enabled"])  # StarPilot's Mapbox card off; its x, y place the phone card
    self.assertLessEqual(len(json.dumps(doc, separators=(",", ":"))), oc.MAX_BYTES)

  def test_top_row_left_to_right_without_touching(self):
    row = [LAYOUT_1222_INK[key] for key in ("clock", "cruise_limits", "current_speed", "steering_wheel")]
    for left, right in zip(row, row[1:]):
      with self.subTest(left=left, right=right):
        self.assertGreaterEqual(right[0] - (left[0] + left[2]), 30)
    x, _, w, _ = LAYOUT_1222_INK["cruise_limits"]
    self.assertGreaterEqual(SPEED_RIGHT - 3 * DIGIT_WIDTH - (x + w), 30)  # a three-digit km/h speed still clears it

  def test_speed_centred(self):
    x, _, w, _ = LAYOUT_1222_INK["current_speed"]
    self.assertLess(abs(x + w / 2 - VIEWPORT / 2), 10)

  def test_camera_sign_under_the_speed_clear_of_the_rest(self):
    from openpilot.starpilot.ui import onroad_carrot_navi as navi
    doc = layout_1222()
    sx, sy, sw, sh = LAYOUT_1222_INK["current_speed"]
    # NDA's traffic-light row (onroad_traffic_signal) would share this spot; the car's TMAP feed has none.
    others = [*LAYOUT_1222_INK.items(), ("phone navi card", navi.card_rect(state(doc))), ("lead distance", LEAD_DISTANCE),
              ("centre lanes", CENTRE_LANES)]
    for width in (150.0, 270.0, 330.0):
      box = sign_box(doc, width)
      self.assertGreaterEqual(box[1], sy + sh)
      self.assertLess(box[1] - (sy + sh), 60)
      for name, other in others:
        with self.subTest(width=width, other=name):
          self.assertFalse(overlap(box, other))

  def test_phone_navi_card_bottom_right(self):
    from openpilot.starpilot.ui import onroad_carrot_navi as navi
    x, y, w, h = navi.card_rect(state(layout_1222()))
    self.assertEqual((x + w, y + h), (2130.0, 1050.0))
    for name, other in (("wheel", LAYOUT_1222_INK["steering_wheel"]), ("lead distance", LEAD_DISTANCE),
                        ("following distance", DEFAULT_INK["following_distance"]), ("driver monitor", DEFAULT_INK["driver_monitor"])):
      with self.subTest(other=name):
        self.assertFalse(overlap((x, y, w, h), other))

  def test_torque_bar_centred_and_one_size_clear_of_the_card(self):
    from openpilot.starpilot.ui import onroad_carrot_navi as navi
    from openpilot.starpilot.ui import onroad_torque as tq
    doc = layout_1222()
    centre = tq.LARGE_FIT_CENTER_X + oc.offset(doc, "large", "torque_bar")[0]
    self.assertEqual(centre, VIEWPORT / 2)
    scale, fixed = tq.large_fit_scale(state(doc), centre)
    self.assertTrue(fixed)  # one size, whether the card is up or how wide its text is
    self.assertGreater(scale, 0.5)
    widest_left = navi.card_rect(state(doc))[0]
    self.assertLessEqual(centre + scale * tq.LARGE_HALF_WIDTH + tq.CARD_GAP, widest_left + 0.5)

  def test_torque_bar_keeps_the_12_11_rule_with_the_card_above_it(self):
    from openpilot.starpilot.ui import onroad_torque as tq
    self.assertFalse(tq.large_fit_scale(state(default_document()), tq.LARGE_FIT_CENTER_X)[1])

  def test_restore_script_names_exist(self):
    spec = importlib.util.spec_from_file_location("restore_layout", LAYOUT_FILE.with_name("restore_layout.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    self.assertEqual(module.LAYOUT_FILE, LAYOUT_FILE)


if __name__ == "__main__":
  unittest.main()
