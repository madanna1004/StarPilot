"""Parked, the HUD goes dark and comes back with the comma's screen; the map works again after that; a blind-spot signal
always shows a car (2026-12-24). No window, no GPU, no USB."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from openpilot.common import comma_screen

sys.path.insert(0, str(Path(__file__).resolve().parent))  # unittest does it for discover, pytest on the comma does not
from test_hud_navi_view import CLUSTER, renderer_mod, rl

sys.path.insert(0, str(CLUSTER))
try:
  import cluster_route_replay as replay
  import main as hud_main
finally:
  sys.path.remove(str(CLUSTER))

from openpilot.selfdrive.carrot import cluster_autorun
from openpilot.selfdrive.ui import ui_state as ui_module
from openpilot.system.ui.lib import egl


class FakeParams:
  def __init__(self, debug=1, onroad=False, layout=1):
    self.values = {"ClusterHudDebug": debug, "ClusterHudDisplayMode": layout, "ClusterHud": 1}
    self.onroad = onroad

  def get_int(self, name):
    return self.values[name]

  def get(self, name, **kw):
    return self.values.get(name)

  def get_bool(self, name):
    return {"IsOnroad": self.onroad, "IsOffroad": not self.onroad}.get(name, False)


class TestOutput(unittest.TestCase):
  """The HUD's two switches: the one that starts it and the one that stops it while it runs."""
  def answers(self, lit, **kw):
    params = FakeParams(**kw)
    running = hud_main.ClusterHudOutputGateParamReader.__new__(hud_main.ClusterHudOutputGateParamReader)
    running._params = params
    onroad = lambda p: p.onroad
    with mock.patch.object(comma_screen, "lit", lambda: lit), \
         mock.patch.object(cluster_autorun, "params_is_onroad", onroad), \
         mock.patch.object(hud_main, "params_is_onroad", onroad):
      start, stay = cluster_autorun._hud_output_allowed(params), running.allowed()
    self.assertEqual(start, stay)
    return stay

  def test_parked_it_follows_the_comma_screen(self):
    self.assertTrue(self.answers(lit=True))
    self.assertFalse(self.answers(lit=False))

  def test_driving_it_is_on_even_with_the_comma_screen_off(self):
    self.assertTrue(self.answers(lit=False, onroad=True))
    self.assertTrue(self.answers(lit=False, onroad=True, debug=0))

  def test_the_other_settings_mean_what_they_did(self):
    self.assertFalse(self.answers(lit=True, debug=0))  # off while parked
    self.assertFalse(self.answers(lit=True, layout=0))  # off
    self.assertFalse(self.answers(lit=True, layout=0, onroad=True))


class TestUiNote(unittest.TestCase):
  """The UI says when its screen sleeps: 30 s after the last touch while parked, and never on its own while driving."""
  def setUp(self):
    self.notes, self.now = [], 1000.0
    self.state = NS(params=None, started=True, ignition=True, light_sensor=-1, projection_read_only=False,
                    sm=NS(valid={}, alive={}))
    for guard in (mock.patch.object(ui_module, "ui_state", self.state), mock.patch.object(ui_module, "PC", False),
                  mock.patch.object(ui_module.HARDWARE, "set_display_power"),
                  mock.patch.object(ui_module.HARDWARE, "set_screen_brightness"),
                  mock.patch.object(ui_module.gui_app, "set_should_render"),
                  mock.patch.object(ui_module.time, "monotonic", lambda: self.now),
                  mock.patch.object(comma_screen, "note", self.notes.append)):
      guard.start()
      self.addCleanup(guard.stop)
    ui_module.gui_app._mouse_events = []
    self.device = ui_module.Device()
    self.device._refresh_display_preferences = lambda: None

  def run_for(self, seconds):
    for _ in range(int(seconds)):
      self.now += 1.0
      self.device.update()

  def test_a_drive_and_the_time_after_it(self):
    self.run_for(120)
    self.assertEqual(self.notes, [True])
    self.state.started = self.state.ignition = False
    self.run_for(25)
    self.assertEqual(self.notes, [True])
    self.run_for(10)
    self.assertEqual(self.notes, [True, False])
    self.run_for(1800)
    self.assertEqual(self.notes, [True, False])
    self.state.ignition = self.state.started = True
    self.run_for(2)
    self.assertEqual(self.notes, [True, False, True])


class TestMapAfterSleep(unittest.TestCase):
  def test_the_second_window_uses_its_own_display(self):
    current = ["first"]
    state = egl.EGLState(initialized=True, display="first", NO_DISPLAY=None, get_current_display=lambda: current[0])
    with mock.patch.object(egl, "_egl", state):
      self.assertTrue(egl.init_egl())
      self.assertEqual(state.display, "first")
      current[0] = "second"  # the HUD slept, or its USB dropped: the window was closed and opened again
      self.assertTrue(egl.init_egl())
      self.assertEqual(state.display, "second")
      current[0] = None  # no window at the moment
      self.assertTrue(egl.init_egl())
      self.assertEqual(state.display, "second")

  def test_the_hud_window_leaves_the_comma_screen_alone(self):
    order = []

    class Keep:
      def __enter__(self):
        order.append("keep")

      def __exit__(self, *error):
        order.append("put back")

    renderer = renderer_mod.ClusterUiRenderer.__new__(renderer_mod.ClusterUiRenderer)
    renderer._window_open, renderer.profile_enabled, renderer.target_fps = False, False, 0
    renderer.width, renderer.height, renderer.title = 1920, 480, "HUD"
    with mock.patch.object(renderer_mod.comma_screen, "keep_panel", Keep), \
         mock.patch.object(renderer_mod.cluster_fastray, "install"), \
         mock.patch.object(rl, "init_window", lambda *a: order.append("open"), create=True), \
         mock.patch.object(rl, "is_window_ready", lambda: False, create=True), \
         mock.patch.object(rl, "close_window", lambda: order.append("close"), create=True):
      with self.assertRaises(RuntimeError):
        renderer.open()
      renderer._window_open, renderer._close_resources = True, lambda: None
      renderer.close()
    self.assertEqual(order, ["keep", "open", "put back", "keep", "close", "put back"])


class TestBlindSpot(unittest.TestCase):
  EDGE_NEAR = {"center": 0.0, "width": 3.4, "left_road_edge_offset": -0.6, "right_road_edge_offset": 0.6}
  EDGE_FAR = {"center": 0.0, "width": 3.4, "left_road_edge_offset": -2.5, "right_road_edge_offset": 2.5}

  def labels(self, lanes, left=False, right=False, state=None):
    parser = replay.RouteLogParser()
    found = parser._detected_vehicles_from_current_state(state or NS(), 100.0, lanes, None, "off", left, right)
    return [v.label for v in found]

  def test_the_sensor_wins_over_the_road_edge(self):
    for lanes in (self.EDGE_NEAR, self.EDGE_FAR):
      self.assertEqual(self.labels(lanes, left=True), ["LR"])
      self.assertEqual(self.labels(lanes, right=True), ["RR"])
      self.assertEqual(self.labels(lanes, left=True, right=True), ["LR", "RR"])
      self.assertEqual(self.labels(lanes), [])

  def test_a_measured_car_beyond_the_road_edge_is_still_left_out(self):
    rear = NS(leftRearLongDist=6.0, leftRearLatDist=3.4)
    self.assertEqual(self.labels(self.EDGE_NEAR, left=True, state=rear), [])
    self.assertEqual(self.labels(self.EDGE_FAR, left=True, state=rear), ["LR"])

  def shown(self, *signals, until=8.0):
    """Seconds the car is shown for signals given as (from, to)."""
    hold = replay.ShortSignalHold()
    times = [i / 10 for i in range(int(until * 10))]
    return [t for t in times if hold.update(any(a <= t < b for a, b in signals), t)]

  def test_a_short_signal_stays_two_seconds(self):
    shown = self.shown((1.0, 1.6))
    self.assertEqual((shown[0], shown[-1]), (1.0, 2.9))

  def test_a_long_signal_ends_with_the_signal(self):
    shown = self.shown((1.0, 5.0))
    self.assertEqual((shown[0], shown[-1]), (1.0, 4.9))

  def test_no_signal_shows_nothing(self):
    self.assertEqual(self.shown(), [])
    self.assertFalse(replay.ShortSignalHold().update(False, 0.5))  # right after the start of the clock

  def test_a_flickering_signal_is_one_car(self):
    shown = self.shown((1.0, 1.3), (1.6, 1.9), (3.0, 3.2))
    self.assertEqual((shown[0], shown[-1], len(shown)), (1.0, 4.9, 40))

  def test_a_replay_that_jumps_back_does_not_keep_it(self):
    hold = replay.ShortSignalHold()
    self.assertTrue(hold.update(True, 100.0))
    self.assertFalse(hold.update(False, 40.0))


if __name__ == "__main__":
  unittest.main()
