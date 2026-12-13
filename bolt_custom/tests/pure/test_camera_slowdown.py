"""Speed cameras reported by the phone may only ever slow the car down, early and gently."""
import json
import math
import random
import tempfile
import unittest
from pathlib import Path

from openpilot.selfdrive import carrot_camera as cc

KPH = 3.6
DT = 0.05


def approach(v0_kph, limit_kph, seen_m):
  """Closed loop with a simple cruise controller. Returns [(distance to camera, speed km/h, accel)]."""
  slow, v, x, a = cc.CameraSlowdown(), v0_kph / KPH, float(seen_m), 0.0
  log = []
  while x > 0 and len(log) < 4000:
    cap, brake = slow.step(cc.CameraTarget(limit_kph / KPH, x, False), v)
    want = max(-0.5, min(0.5, (min(v0_kph / KPH, cap) - v) / 2.0))
    if brake < 0:
      want = min(want, max(brake, min(a, 0.0) - DT))
    a += max(-DT, min(DT, want - a))
    v = max(0.0, v + a * DT)
    x -= v * DT
    log.append((x, v * KPH, a))
  return log


def track(value, v, seconds):
  """Run the tracker; value(t, travelled) is what the phone reports. Returns [(t, travelled, target)]."""
  camera = cc.CarrotCamera(reader=lambda path, now: value(now - 100.0, (now - 100.0) * v))
  camera.disabled = False
  return [(i * DT, i * DT * v, camera.update(100.0 + i * DT, v)) for i in range(int(seconds / DT))]


class TestReader(unittest.TestCase):
  GOOD = {"cam_limit_kph": 50, "cam_distance_m": 200, "cam_section": False, "cam_type": 1}

  def read(self, content, now=10.5):
    with tempfile.TemporaryDirectory() as folder:
      path = Path(folder) / "state.json"
      path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
      return cc.read_camera(str(path), now)

  def test_point_camera_is_read(self):
    self.assertEqual(self.read({"mono": 10.0, "speed": self.GOOD}), (50.0, 200.0))

  def test_state_written_just_after_the_planner_clock_is_accepted(self):
    self.assertIsNotNone(self.read({"mono": 10.0, "speed": self.GOOD}, now=9.8))

  def test_old_or_future_state_is_refused(self):
    for now in (14.0, 9.0):
      self.assertIsNone(self.read({"mono": 10.0, "speed": self.GOOD}, now=now))

  def test_section_cameras_and_bad_values_are_refused(self):
    for change in ({"cam_section": True}, {"cam_section": None}, {"cam_limit_kph": 0}, {"cam_limit_kph": 200},
                   {"cam_distance_m": 0}, {"cam_distance_m": 5000}, {"cam_limit_kph": "x"}):
      with self.subTest(change=change):
        self.assertIsNone(self.read({"mono": 10.0, "speed": {**self.GOOD, **change}}))

  def test_broken_or_missing_file_is_refused(self):
    for content in ("{", "", "[]", {"mono": 10.0}, {"mono": 10.0, "speed": None}):
      with self.subTest(content=content):
        self.assertIsNone(self.read(content))
    self.assertIsNone(cc.read_camera("/nonexistent/state.json", 10.0))


class TestTracker(unittest.TestCase):
  def test_follows_the_camera_holds_while_passing_then_releases(self):
    out = track(lambda t, s: (50.0, float(round(300 - s))) if s < 290 else None, 15.0, 24)
    self.assertLess(max(abs(x.distance_m - (300 - s)) for _, s, x in out if x), 8)
    self.assertTrue(all(x.hold for _, s, x in out if x and s > 296))
    self.assertLess(max(s for _, s, x in out if x), 320)
    self.assertIsNone(out[-1][2])

  def test_frozen_distance_is_dropped_while_driving(self):
    out = track(lambda t, s: (50.0, 300.0), 15.0, 12)
    self.assertTrue(any(x for _, _, x in out))
    self.assertIsNone(out[-1][2])

  def test_unchanged_distance_is_kept_while_stopped(self):
    self.assertIsNotNone(track(lambda t, s: (50.0, 300.0), 0.0, 60)[-1][2])

  def test_camera_that_vanishes_far_away_is_released(self):
    self.assertIsNone(track(lambda t, s: (50.0, 300 - s) if t < 5 else None, 15.0, 8)[-1][2])

  def test_single_glitch_is_ignored(self):
    self.assertFalse(any(x for _, _, x in track(lambda t, s: (50.0, 200.0) if 3 <= t < 3.2 else None, 15.0, 6)))

  def test_disabled_never_reports(self):
    camera = cc.CarrotCamera(reader=lambda path, now: (50.0, 100.0))
    camera.disabled = True
    self.assertFalse(any(camera.update(100 + i * DT, 15.0) for i in range(100)))


class TestSlowdown(unittest.TestCase):
  def test_never_accelerates_and_never_goes_below_the_limit(self):
    rnd = random.Random(1)
    for _ in range(20000):
      limit, v = rnd.choice((30, 50, 60, 80, 100)) / KPH, rnd.uniform(0, 35)
      cap, accel = cc.CameraSlowdown().step(cc.CameraTarget(limit, rnd.uniform(-15, 1000), rnd.random() < 0.3), v)
      self.assertTrue(math.isfinite(cap) and math.isfinite(accel))
      self.assertGreaterEqual(cap, limit - 1e-9)
      self.assertTrue(-1.5 <= accel <= 0.0)
      if v <= limit:
        self.assertEqual(accel, 0.0)

  def test_no_camera_means_no_effect(self):
    self.assertEqual(cc.CameraSlowdown().step(None, 20.0), (None, 0.0))

  def test_limit_is_reached_about_ten_seconds_before_the_camera(self):
    self.assertEqual(cc.EARLY_S, 10.0)
    for v0, limit, seen in ((65, 60, 290), (55, 50, 290), (40, 30, 290), (100, 80, 584), (110, 100, 584)):
      with self.subTest(v0=v0, limit=limit):
        log = approach(v0, limit, seen)
        at_limit = [i for i, (_, v, _) in enumerate(log) if v <= limit + 1.5]
        self.assertTrue(at_limit)
        self.assertGreaterEqual((len(log) - at_limit[0]) * DT, 7.0)
        self.assertLessEqual(log[-1][1], limit + 1.0)

  def test_late_or_fast_approach_still_makes_the_limit(self):
    for v0, limit, seen in ((70, 50, 287), (80, 60, 287), (90, 60, 287), (110, 80, 584)):
      with self.subTest(v0=v0, limit=limit):
        log = approach(v0, limit, seen)
        self.assertLessEqual(log[-1][1], limit + 2.0)
        self.assertGreaterEqual(min(a for _, _, a in log), -1.6)

  def test_big_drops_reach_the_limit_earlier(self):
    # 0.6 m/s^2 reached 70->50 9.2 s, 80->60 6.0 s and 110->80 9.7 s before the camera (2026-12-13)
    self.assertEqual(cc.APPROACH_DECEL, 0.7)
    for v0, limit, seen, secs in ((70, 50, 287, 10.5), (80, 60, 287, 6.8), (110, 80, 584, 10.5), (120, 80, 584, 5.2)):
      with self.subTest(v0=v0, limit=limit):
        log = approach(v0, limit, seen)
        at_limit = [i for i, (_, v, _) in enumerate(log) if v <= limit + 1.5]
        self.assertGreaterEqual((len(log) - at_limit[0]) * DT, secs)
        self.assertGreaterEqual(min(a for _, _, a in log), -0.9)

  def test_braking_fades_out_instead_of_letting_go(self):
    for v0, limit, seen in ((50, 30, 287), (59, 30, 287), (100, 80, 584), (80, 50, 290)):
      with self.subTest(v0=v0, limit=limit):
        slow, v, x, prev, rises = cc.CameraSlowdown(), v0 / KPH, float(seen), 0.0, []
        while x > 0:
          _, accel = slow.step(cc.CameraTarget(limit / KPH, x, False), v)
          rises.append(accel - prev)
          prev = accel
          v = max(limit / KPH - 0.3, v + min(accel, -0.3) * DT)
          x -= v * DT
        self.assertLessEqual(max(rises), 0.06)  # at most ~1.2 m/s^3 at 20 Hz
        self.assertTrue(any(r < 0 for r in rises))

  def test_no_braking_left_once_at_the_limit(self):
    slow, limit = cc.CameraSlowdown(), 30 / KPH
    for x in (120.0, 118.0, 116.0):
      _, accel = slow.step(cc.CameraTarget(limit, x, False), 59 / KPH)
    self.assertLess(accel, 0.0)
    _, accel = slow.step(cc.CameraTarget(limit, 114.0, False), limit)
    self.assertEqual(accel, 0.0)

  def test_no_speeding_up_after_the_report(self):
    slow, limit = cc.CameraSlowdown(), 50 / KPH
    slow.step(cc.CameraTarget(limit, 900.0, False), 60 / KPH)
    slow.step(cc.CameraTarget(limit, 800.0, False), 56 / KPH)
    for distance in (780.0, 700.0, 600.0):
      cap, _ = slow.step(cc.CameraTarget(limit, distance, False), 60 / KPH)
      self.assertLessEqual(cap * KPH, 56 + cc.CEILING_SLACK * KPH + 1e-6)

  def test_below_the_limit_the_cap_is_at_the_limit(self):
    cap, accel = cc.CameraSlowdown().step(cc.CameraTarget(60 / KPH, 500.0, False), 40 / KPH)
    self.assertAlmostEqual(cap * KPH, 60.0)
    self.assertEqual(accel, 0.0)


if __name__ == "__main__":
  unittest.main()
