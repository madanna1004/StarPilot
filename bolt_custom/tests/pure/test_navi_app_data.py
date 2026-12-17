"""What the phone app sends: cameras and lanes are read correctly, junk is ignored."""
import math
import unittest

from openpilot.starpilot.navigation import carrot_navi_ws as ws


class TestSpeedInfo(unittest.TestCase):
  def test_point_camera(self):
    out = ws.speed_info({"road_limit_kph": 60, "sdi": {"type": 1, "speed_limit_kph": 50, "distance_m": 280}})
    self.assertEqual(out, {"road_limit_kph": 60, "cam_type": 1, "cam_limit_kph": 50, "cam_section": False, "cam_distance_m": 280})

  def test_section_enforcement_is_marked_as_section(self):
    running = ws.speed_info({"section": {"active": True, "speed_limit_kph": 80, "remaining_distance_m": 4000}})
    self.assertIs(running["cam_section"], True)
    for sdi in ({"type": 2, "speed_limit_kph": 80, "distance_m": 300},
                {"type": 1, "speed_limit_kph": 80, "distance_m": 300, "block_type": 2, "block_distance_m": 900}):
      self.assertIs(ws.speed_info({"sdi": sdi})["cam_section"], True)

  def test_other_notices_are_not_cameras(self):
    for sdi in ({"type": 22, "speed_limit_kph": 30, "distance_m": 100}, {"type": 1, "speed_limit_kph": 0, "distance_m": 100}, "x", None):
      self.assertNotIn("cam_limit_kph", ws.speed_info({"sdi": sdi}))
    for junk in (None, 3, [], "x"):
      self.assertEqual(ws.speed_info(junk), {})


class TestLanes(unittest.TestCase):
  def test_usable_lanes_left_to_right(self):
    self.assertEqual(ws.lane_info({"visible": True, "turn_info": [2, 8, 8, 32], "available": [0, 8, 8, 0]}),
                     [[False, "left"], [True, "straight"], [True, "straight"], [False, "right"]])

  def test_hidden_or_unclear_lanes_are_not_shown(self):
    for value in (None, {}, {"visible": False, "turn_info": [8, 8], "available": [8, 8]},
                  {"visible": True, "turn_info": [8, 8], "available": [8]}, {"visible": True, "turn_info": [8, 8], "available": [0, 0]},
                  {"visible": True, "turn_info": [8, "x"], "available": [8, 8]}, {"visible": True, "turn_info": [64, 8], "available": [0, 8]}):
      with self.subTest(value=value):
        self.assertEqual(ws.lane_info(value), [])


class TestGuidance(unittest.TestCase):
  def test_turn_and_following_turn(self):
    out = ws.compose({"guidance_current": {"turn_type": 12, "distance_m": 300}, "guidance_next": {"turn_type": 13, "distance_m": 120}})
    self.assertEqual((out["maneuver"], out["modifier"], out["distance_m"], out["next_distance_m"]), ("turn", "left", 300, 420))

  def test_off_route_hides_the_card(self):
    for status in ({"mode": "off_route"}, {"off_route": True}, {"guidance_active": False}):
      out = ws.compose({"guidance_current": {"turn_type": 12, "distance_m": 300}, "navigation_status": status})
      self.assertEqual((out["turn_type"], out["lanes"]), (-1, []))

  def test_junk_never_raises(self):
    for junk in (None, 3, "x", [], {"turn_type": "x", "distance_m": math.inf}):
      out = ws.compose({name: junk for name in ("guidance_current", "guidance_next", "route", "navigation_status", "vehicle", "speed", "lane_current")})
      self.assertGreaterEqual(out["distance_m"], 0)


if __name__ == "__main__":
  unittest.main()