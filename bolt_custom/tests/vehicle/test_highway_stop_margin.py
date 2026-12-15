"""A stop light must not be read from the model's ordinary highway path (local patch 2026-12-15).

At 110 km/h the 9 s light threshold is about 275 m and the model's normal 10 s path is only a little longer,
so a horizon a few percent short braked the car at -1.6 with no light. A real light still has to be found.
"""
import unittest

from openpilot.starpilot.conditional_mode import stop
from openpilot.starpilot.conditional_mode.stop import StopLightDetector
from openpilot.starpilot.conditional_mode.tests.test_stop import frame

KPH = 3.6


def detected(kph, horizon, ticks=60, model_time=7.7):
  detector = StopLightDetector()
  result = None
  for tick in range(ticks):
    result = detector.step(frame(tick, speed=kph / KPH, horizon=horizon, model_time=model_time))
  return result.light_detected


class TestHighwayStopMargin(unittest.TestCase):
  def test_ordinary_highway_horizon_is_not_a_light(self):
    for kph in (95.0, 100.0, 110.0, 118.0):
      for share in (0.89, 0.93, 0.98):
        with self.subTest(kph=kph, share=share):
          self.assertFalse(detected(kph, share * 9.0 * kph / KPH))

  def test_real_light_ahead_is_still_found_on_fast_roads(self):
    for kph, horizon in ((90.0, 150.0), (100.0, 190.0), (110.0, 200.0), (118.0, 210.0)):
      with self.subTest(kph=kph):
        self.assertTrue(detected(kph, horizon))

  def test_town_speeds_are_unchanged(self):
    for kph in (30.0, 50.0, 60.0, 70.0):
      with self.subTest(kph=kph):
        result = StopLightDetector().step(frame(0, speed=kph / KPH, horizon=10.0, model_time=7.7))
        self.assertTrue(result.model_stopping)
    self.assertEqual(stop.HIGH_SPEED_KPH[0], 70.0)

  def test_margin_grows_smoothly_with_speed(self):
    self.assertEqual(stop.HIGH_SPEED_FACTOR, (1.0, 0.8))
    for kph, share in ((80.0, 0.91), (85.0, 0.86)):  # factor 0.9 and 0.85 there
      with self.subTest(kph=kph):
        self.assertFalse(detected(kph, share * 9.0 * kph / KPH))
        self.assertTrue(detected(kph, (share - 0.06) * 9.0 * kph / KPH))


if __name__ == "__main__":
  unittest.main()
