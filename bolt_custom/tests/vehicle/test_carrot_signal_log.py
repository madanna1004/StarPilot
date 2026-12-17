"""The Carrot receiver logs the app's traffic_signal item on change, without positions; nothing else changes."""
import json
import sys
import types
import unittest

try:
  import aiohttp  # noqa: F401  (on the comma)
except ImportError:  # CI has no aiohttp; the receiver only needs these names at import time
  stub = types.ModuleType("aiohttp")
  stub.WSMsgType = types.SimpleNamespace(TEXT=1)
  stub.web = types.SimpleNamespace()
  sys.modules["aiohttp"] = stub

from openpilot.starpilot.navigation.carrot_navi_ws import CarrotNaviServer


def server():
  lines = []
  s = CarrotNaviServer(log=lambda level, msg: lines.append((level, msg)))
  return s, lines


def update(value, present=True):
  return {"type": "item_update", "name": "traffic_signal", "present": present, "value": value}


class TestSignalLog(unittest.TestCase):
  def test_logs_on_change_only_and_drops_positions(self):
    s, lines = server()
    v = {"state": "red", "remain_s": 26, "lat": 37.1, "longitude": 127.2, "pos_x": 3, "lights": [{"color": "green"}]}
    s._signal_log("traffic_signal", update(v))
    self.assertEqual(len(lines), 1)
    logged = json.loads(lines[0][1].split(" ", 1)[1])["value"]
    self.assertEqual(logged, {"state": "red", "remain_s": 26, "lights": [{"color": "green"}]})
    s._signal_log("traffic_signal", update(v))  # same value: no new line
    self.assertEqual(len(lines), 1)
    s._signal_state = (s._signal_state[0], 0.0, s._signal_state[2])  # pretend 0.5 s passed
    s._signal_log("traffic_signal", update({**v, "state": "green"}))
    self.assertEqual(len(lines), 2)

  def test_other_items_and_bad_values_are_ignored(self):
    s, lines = server()
    s._signal_log("lane_current", update({"state": "red"}))
    self.assertEqual(lines, [])
    s._signal_log("traffic_signal", update({"odd": object()}))  # unknown types become their type name
    self.assertEqual(json.loads(lines[0][1].split(" ", 1)[1])["value"], {"odd": "object"})
    s._signal_state = (s._signal_state[0], 0.0, s._signal_state[2])
    s._signal_log("traffic_signal", {"bad": 1})  # not present: logged as no data
    self.assertIsNone(json.loads(lines[1][1].split(" ", 1)[1])["value"])

  def test_line_budget(self):
    s, lines = server()
    for i in range(2100):
      s._signal_state = (getattr(s, "_signal_state", (None, 0.0, 0))[0], 0.0, getattr(s, "_signal_state", (None, 0.0, 0))[2])
      s._signal_log("traffic_signal", update({"n": i}))
    self.assertEqual(len(lines), 2000)


if __name__ == "__main__":
  unittest.main()
