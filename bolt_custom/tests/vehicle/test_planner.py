"""Acceleration limits and the closed-loop behaviour of the real planner on a simulated road."""
import math
import unittest

import numpy as np

from openpilot.selfdrive.carrot_camera import CameraSlowdown, CarrotCamera
from openpilot.selfdrive.controls.lib import longitudinal_planner as lp
from openpilot.selfdrive.lead_guard import LeadGuard
from openpilot.selfdrive.test.longitudinal_maneuvers.plant import Plant

KPH = 3.6
DT = 0.05


class TestAccelerationCaps(unittest.TestCase):
  def test_launch_cap(self):
    self.assertAlmostEqual(lp.launch_accel_cap(0.0), 1.3)
    self.assertAlmostEqual(lp.launch_accel_cap(5.0), 1.3)
    for v in (10.0, 15.0, 25.0, 40.0):
      self.assertGreaterEqual(lp.launch_accel_cap(v), lp.get_max_accel(v))

  def test_faster_takeoffs_never_raises_the_limit(self):
    for v in (0.0, 3.0, 5.0, 8.0, 20.0):
      self.assertEqual(lp.get_max_accel(v, faster_takeoffs=True), lp.get_max_accel(v))

  def test_no_speeding_up_through_a_turn(self):
    for kph, angle, cap, expected in ((8, 90, 1.3, 0.5), (15, -90, 1.3, 0.25), (20, -156, 1.3, 0.0), (40, 60, 2.0, 0.0)):
      with self.subTest(kph=kph, angle=angle):
        self.assertAlmostEqual(lp.turn_accel_cap(kph / KPH, float(angle), False, cap), expected)

  def test_going_straight_is_unchanged_with_or_without_blinker(self):
    for v in (0.0, 5.0, 10.0, 20.0):
      for blinker in (False, True):
        for angle in (0.0, 19.9, math.nan):
          self.assertAlmostEqual(lp.turn_accel_cap(v, angle, blinker, 1.3), 1.3)

  def test_turn_cap_never_weakens_braking(self):
    self.assertAlmostEqual(lp.turn_accel_cap(10.0, 120.0, True, -0.5), -0.5)


class Drive:
  """The real LongitudinalPlanner with 0.5 s of actuator delay."""

  def __init__(self, v0_kph, lead=None, guard=False):
    self.plant = Plant(speed=v0_kph / KPH, lead_relevancy=lead is not None, distance_lead=lead or 0.0)
    self.planner = self.plant.planner
    self.planner.carrot_camera = CarrotCamera(reader=lambda path, now: None)
    self.planner.carrot_camera.disabled = False
    self.planner.lead_guard = LeadGuard("CHEVROLET_BOLT_CC_2018_2021" if guard else "", DT)
    self.clock, self.v, self.x, self.queue, self.log = 500.0, v0_kph / KPH, 0.0, [0.0] * 10, []
    update = self.planner.update

    def clocked(sm, *args, **kwargs):
      sm["selfdriveState"].enabled = True
      sm["carControl"].longActive = True
      self.clock += DT
      return update(sm, now_ns=int(self.clock * 1e9))
    self.planner.update = clocked

  def camera(self, at_m, limit_kph):
    seen = {"t": -9.0, "value": None}

    def reader(path, now):
      if now - seen["t"] >= 1.2:
        left = at_m - self.x
        seen.update(t=now, value=(float(limit_kph), float(round(left))) if 10 < left < 290 else None)
      return seen["value"]
    self.planner.carrot_camera = CarrotCamera(reader=reader)
    self.planner.carrot_camera.disabled = False

  def step(self, v_cruise_kph, v_lead=0.0, prob_lead=0.0):
    out = self.plant.step(v_cruise=v_cruise_kph / KPH, v_lead=v_lead, prob_lead=prob_lead)
    self.queue.append(float(self.planner.output_a_target))
    self.v = max(self.v + self.queue.pop(0) * DT, 0.0)
    self.x += self.v * DT
    self.plant.speed, self.plant.distance = self.v, self.x
    self.log.append((self.x, self.v * KPH, float(self.planner.output_a_target)))
    return out


class TestClosedLoop(unittest.TestCase):
  def test_camera_limit_is_reached_before_the_camera_then_speed_returns(self):
    for v0, limit in ((60, 50), (65, 60), (75, 60)):
      with self.subTest(v0=v0, limit=limit):
        drive = Drive(v0)
        drive.camera(400, limit)
        while drive.x < 700 and len(drive.log) < 1400:
          drive.step(v0)
        log = np.array(drive.log)
        near = log[(log[:, 0] > 350) & (log[:, 0] < 400)]
        self.assertLessEqual(near[:, 1].max(), limit + 2.0)
        self.assertGreaterEqual(log[:, 2].min(), -1.7)
        self.assertGreater(log[-1, 1], limit)

  def test_without_a_camera_nothing_changes(self):
    drive = Drive(60)
    for _ in range(400):
      drive.step(60)
    self.assertLess(np.ptp(np.array(drive.log)[:, 1]), 3.0)

  def test_camera_and_guard_classes_are_wired_into_the_planner(self):
    planner = Plant(speed=10.0).planner
    self.assertIsInstance(planner.carrot_camera, CarrotCamera)
    self.assertIsInstance(planner.carrot_slowdown, CameraSlowdown)
    self.assertIsInstance(planner.lead_guard, LeadGuard)
    self.assertFalse(planner.lead_guard.enabled)  # the plant is another car


if __name__ == "__main__":
  unittest.main()