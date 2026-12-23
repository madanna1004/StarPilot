"""Motorway exits with the indicator on (2026-12-23): the curve limit starts before the bend, and a lane change still
gets none. The scenes are made up."""
import unittest
from dataclasses import replace

import numpy as np

from openpilot.starpilot.curve_speed.runtime import RAMP_CONFIRM_SECONDS, Frame, Runtime
from openpilot.starpilot.curve_speed.target import CurveProfile

BASE, DT = 10_000_000_000, 0.05
LATER = round(RAMP_CONFIRM_SECONDS / DT) - 1  # frames the confirmation costs
KPH = 3.6


def scene(n, curvature, distance, **kwargs):
  """One model frame: a bend of this curvature so far ahead, the car itself still going straight at 97 km/h."""
  now = BASE + n * 50_000_000
  profile = CurveProfile((0.0, curvature), (0.0, distance), now)
  base = Frame(now, now, True, profile, True, True, True, False, 100 / KPH, 97 / KPH, 0.0, False, True, False, False, 1, False)
  return replace(base, **kwargs)


def run(frames):
  rt = Runtime(enabled=True)
  return rt, [rt.step(f).ceiling_mps for f in frames]


class TestRampSlowdown(unittest.TestCase):
  RAMP = 0.012   # a bend of 83 m radius
  LANE_CHANGE = 0.0012

  def test_a_real_bend_gets_the_same_limit_a_moment_later(self):
    _, without = run(scene(n, self.RAMP, 120.0, blinker=False) for n in range(1, 40))
    _, out = run(scene(n, self.RAMP, 120.0) for n in range(1, 40))
    self.assertEqual(out[:LATER], [None] * LATER)
    self.assertEqual(out[LATER:], without[:-LATER])
    self.assertLess(out[-1], 85 / KPH)

  def test_a_lane_change_is_not_limited(self):
    _, out = run(scene(n, self.LANE_CHANGE, 40.0) for n in range(1, 60))
    self.assertTrue(all(c is None for c in out))

  def test_one_wrong_picture_does_nothing(self):
    _, out = run(scene(n, self.RAMP if n == 10 else 0.0, 120.0) for n in range(1, 40))
    self.assertTrue(all(c is None for c in out))

  def test_a_flicker_keeps_the_limit(self):
    _, out = run(scene(n, 0.004 if n == 20 else self.RAMP, 120.0) for n in range(1, 40))
    self.assertTrue(all(c is not None for c in out[LATER + 4:]))

  def test_the_limit_ends_with_the_bend(self):
    rt, out = run(scene(n, self.RAMP if n < 20 else 0.0, 120.0) for n in range(1, 25))
    self.assertIsNotNone(out[18])
    self.assertIsNone(out[-1])
    self.assertFalse(rt.ramp)

  def test_the_driver_wins(self):
    for pedal in ("gas_pressed", "brake_pressed"):
      _, out = run(scene(n, self.RAMP, 120.0, **{pedal: n > 20}) for n in range(1, 25))
      self.assertIsNotNone(out[18])
      self.assertIsNone(out[-1])

  def test_bad_data_starts_the_confirmation_over(self):
    for bad in ({"cruise_mps": float("nan")}, {"measured_curvature": 1.0}):
      rt = Runtime(enabled=True)
      for n in range(1, 20):
        rt.step(scene(n, self.RAMP, 120.0))
      self.assertTrue(rt.ramp)
      rt.step(scene(20, self.RAMP, 120.0, **bad))
      self.assertFalse(rt.ramp)
      self.assertIsNone(rt.step(scene(21, self.RAMP, 120.0)).ceiling_mps)

  def test_a_simulated_exit(self):
    """97 km/h, the bend 210 m ahead: down to its speed in time, gently, instead of arriving at full speed."""
    def exit_ramp(blinker, seconds=14.0):
      rt, v, x, a, rows = Runtime(enabled=True), 97 / KPH, 0.0, 0.0, []  # plain floats: the curve code refuses numpy's
      for n in range(1, int(seconds / DT)):
        ahead = max(210.0 - x, 0.0)
        now = BASE + n * 50_000_000
        here = self.RAMP if x >= 210.0 else 0.0
        seen = CurveProfile((here, self.RAMP), (0.0, float(ahead)), now) if 0 < ahead < 200 else CurveProfile((here,), (0.0,), now)
        frame = Frame(now, now, True, seen, True, True, True, False, 100 / KPH, v, here, False, blinker, False, False, 1, False)
        limit = rt.step(frame).ceiling_mps
        want = float(np.clip((limit if limit is not None else 100 / KPH) - v, -2.0, 0.5))
        a += (want - a) * DT / 0.4
        v, x = v + a * DT, x + v * DT
        rows.append((x, v, a))
      return np.array(rows)
    rows, plain = exit_ramp(True), exit_ramp(False)
    at_bend = rows[np.searchsorted(rows[:, 0], 210.0) - 1]
    self.assertLess(at_bend[1] * KPH, 80.0)
    self.assertGreater(rows[:, 2].min(), -2.01)
    self.assertLess(np.abs(np.interp(210.0, rows[:, 0], rows[:, 1]) - np.interp(210.0, plain[:, 0], plain[:, 1])) * KPH, 4.0)


if __name__ == "__main__":
  unittest.main()
