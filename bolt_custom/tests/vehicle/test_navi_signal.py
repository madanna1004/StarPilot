"""Navi traffic light for the launch after a stop (selfdrive/navi_signal.py + launch_confirm + receiver file)."""
import json
import os
import sys
import tempfile
import types
import unittest

try:
  import aiohttp  # noqa: F401  (on the comma)
except ImportError:  # CI has no aiohttp; the receiver only needs these names at import time
  stub = types.ModuleType("aiohttp")
  stub.WSMsgType = types.SimpleNamespace(TEXT=1)
  stub.web = types.SimpleNamespace()
  sys.modules["aiohttp"] = stub

from openpilot.selfdrive import navi_signal as ns
from openpilot.selfdrive.launch_confirm import LaunchConfirm
from openpilot.starpilot.navigation.carrot_navi_ws import CarrotNaviServer

from bolt_custom.tests.vehicle.test_launch_confirm import BOLT, DT, NO_LEAD, car, run


def light(red=False, green=False, left=False, distance=30, age=500):
  return {"distance_m": distance, "last_update_age_ms": age,
          "lights": {"red": {"on": red, "remain_sec": 20}, "green": {"on": green, "remain_sec": 30},
                     "left": {"on": left, "remain_sec": 10}, "right": {"on": False, "remain_sec": 0},
                     "uturn": {"on": False, "remain_sec": 0}}}


class TestClassify(unittest.TestCase):
  def test_colors(self):
    self.assertIs(ns.classify(light(red=True)), False)
    self.assertIs(ns.classify(light(green=True)), True)
    self.assertIs(ns.classify(light(red=True, green=True)), False)  # contradicting: stay stopped
    self.assertIsNone(ns.classify(light(left=True)))                 # only an arrow: driver decides
    self.assertIsNone(ns.classify(light()))

  def test_untrusted_data_is_unknown(self):
    self.assertIsNone(ns.classify(light(green=True, distance=ns.NEAR_M + 1)))  # a light further on
    self.assertIsNone(ns.classify(light(green=True, distance=-1)))
    self.assertIsNone(ns.classify(light(green=True, age=ns.APP_AGE_MS + 1)))
    for bad in (None, {}, {"lights": "x"}, {"distance_m": "far", "lights": {}}, [1]):
      self.assertIsNone(ns.classify(bad))


class TestFile(unittest.TestCase):
  def setUp(self):
    self.dir = tempfile.TemporaryDirectory()
    self.path = os.path.join(self.dir.name, "signal.json")
    self.off = os.path.join(self.dir.name, "disabled")

  def tearDown(self):
    self.dir.cleanup()

  def write(self, mono, value):
    with open(self.path, "w") as f:
      json.dump({"mono": mono, "value": value}, f)

  def test_fresh_stale_and_missing(self):
    self.assertIsNone(ns.read_signal(self.path, 100.0))
    self.write(100.0, light(green=True))
    self.assertEqual(ns.read_signal(self.path, 101.0)["distance_m"], 30)
    self.assertIsNotNone(ns.read_signal(self.path, 99.7))  # written just after the planner read its clock
    self.assertIsNone(ns.read_signal(self.path, 100.0 + ns.FILE_STALE_S + 0.1))
    self.assertIsNone(ns.read_signal(self.path, 99.0))
    self.write(100.0, None)
    self.assertIsNone(ns.read_signal(self.path, 100.5))

  def test_reader_throttle_and_switch_off(self):
    s = ns.NaviSignal(self.path, self.off)
    self.write(100.0, light(green=True))
    self.assertIs(s.update(100.0), True)
    self.write(100.1, light(red=True))
    self.assertIs(s.update(100.1), True)   # read at most every READ_EVERY_S
    self.assertIs(s.update(100.3), False)
    open(self.off, "w").close()
    self.assertIsNone(s.update(100.6))


class TestLaunchWithNavi(unittest.TestCase):
  def step(self, g, navi, gas=False):
    return g.step(engaged=True, v_ego=0.0, lead=NO_LEAD, car_state=car(gas=gas), navi_green=navi)

  def test_green_releases_red_holds(self):
    g = LaunchConfirm(BOLT, DT)
    run(g, 2.0)
    self.assertTrue(self.step(g, False).hold)
    self.assertTrue(self.step(g, None).hold)
    self.assertFalse(self.step(g, True).hold)
    self.assertFalse(self.step(g, None).hold)  # data gone after green: keep going
    self.assertTrue(self.step(g, False).hold)  # back to red before moving: stop again

  def test_driver_always_wins(self):
    g = LaunchConfirm(BOLT, DT)
    run(g, 2.0)
    self.assertFalse(self.step(g, False, gas=True).hold)
    self.assertFalse(self.step(g, False).hold)  # still confirmed by the driver while the navi says red

  def test_navi_does_nothing_before_the_hold_arms(self):
    g = LaunchConfirm(BOLT, DT)
    self.assertFalse(self.step(g, True).hold)
    run(g, 2.0)
    self.assertTrue(self.step(g, None).hold)  # the earlier green did not pre-confirm this stop


class TestReceiverFile(unittest.TestCase):
  def test_writes_only_what_the_planner_needs(self):
    with tempfile.TemporaryDirectory() as d:
      s = CarrotNaviServer(log=lambda level, msg: None)
      s.signal_file = os.path.join(d, "signal.json")
      value = {**light(green=True), "lat": 37.1, "longitude": 127.0, "movements": {"straight": {"state": "GREEN_LIGHT_ON"}}}
      s._signal_write("traffic_signal", {"present": True, "value": value})
      with open(s.signal_file) as f:
        data = json.load(f)
      self.assertEqual(set(data["value"]), {"distance_m", "last_update_age_ms", "lights"})
      self.assertIs(ns.classify(data["value"]), True)
      s._signal_write("traffic_signal", {"present": False})
      with open(s.signal_file) as f:
        self.assertIsNone(json.load(f)["value"])
      s._signal_write("lane_current", {"present": True, "value": {"x": 1}})
      with open(s.signal_file) as f:
        self.assertIsNone(json.load(f)["value"])  # other items do not touch it


if __name__ == "__main__":
  unittest.main()
