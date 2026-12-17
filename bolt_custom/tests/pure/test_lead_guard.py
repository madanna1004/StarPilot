"""The lead guard may only add braking, only for a lead that really brakes, and only on this car."""
import math
import random
import unittest
from types import SimpleNamespace

from openpilot.selfdrive.lead_guard import (FLAT_DECEL, LEAD_BRAKE_ON, MIN_DECEL, NEED_MAX, ONSET_JERK, LeadGuard)

BOLT = "CHEVROLET_BOLT_CC_2018_2021"
DT = 0.05


def lead(d=30.0, v=10.0, a=0.0, present=True, prob=0.99):
  return SimpleNamespace(present=present, dRel=d, vLead=v, aLeadK=a, modelProb=prob)


def slope(degrees_percent):
  return [0.0, math.atan(degrees_percent / 100.0), 0.0]


class TestPlannedDecel(unittest.TestCase):
  def settle(self, percent, car=BOLT):
    guard = LeadGuard(car, DT)
    for _ in range(200):
      out = guard.planned_decel(slope(percent))
    return out

  def test_flat_and_uphill_are_unchanged(self):
    for percent in (0, -1, 3, 8):
      self.assertIsNone(self.settle(percent), percent)

  def test_steeper_downhill_counts_on_less_braking(self):
    values = [self.settle(percent) for percent in (-3, -5, -7, -9)]
    self.assertEqual(values, sorted(values, reverse=True))
    self.assertTrue(all(MIN_DECEL <= value < FLAT_DECEL for value in values))

  def test_other_cars_and_bad_pitch_are_unchanged(self):
    self.assertIsNone(self.settle(-7, "CHEVROLET_BOLT_ACC_2022_2023"))
    guard = LeadGuard(BOLT, DT)
    for bad in ([], [0.0, math.nan, 0.0], [0.0, -0.5, 0.0]):
      self.assertIsNone(guard.planned_decel(bad))


class TestBrakeNeed(unittest.TestCase):
  def run_lead(self, sample, v_ego=15.0, steps=20, car=BOLT):
    guard, prev, out = LeadGuard(car, DT), 0.0, []
    for _ in range(steps):
      prev = guard.brake_need(sample, v_ego, prev)
      out.append(prev)
    return out

  def test_hard_braking_lead_gets_an_early_request(self):
    self.assertLess(self.run_lead(lead(d=20.0, v=10.0, a=-3.0))[-1], -1.0)

  def test_request_waits_for_confirmation_and_builds_gradually(self):
    out = self.run_lead(lead(d=15.0, v=10.0, a=-3.0))
    self.assertEqual(out[0], 0.0)
    self.assertEqual(out[2], 0.0)
    for before, after in zip(out, out[1:]):
      self.assertGreaterEqual(after, before - ONSET_JERK * DT - 1e-9)

  def test_nothing_is_added_without_a_braking_lead(self):
    samples = (lead(a=0.0), lead(a=-LEAD_BRAKE_ON + 0.05), lead(a=1.0), lead(present=False, a=-3.0), lead(prob=0.5, a=-3.0),
               lead(d=120.0, a=-3.0), lead(a=math.nan), lead(d=math.inf, a=-3.0), lead(v=20.0, a=-3.0))
    for sample in samples:
      with self.subTest(sample=sample):
        self.assertEqual(set(self.run_lead(sample)), {0.0})

  def test_other_cars_and_low_speed_are_unchanged(self):
    braking = lead(d=8.0, v=1.0, a=-3.0)
    self.assertEqual(set(self.run_lead(braking, car="HONDA_CIVIC")), {0.0})
    self.assertEqual(set(self.run_lead(braking, v_ego=2.5)), {0.0})

  def test_never_positive_and_bounded(self):
    rnd, guard, prev = random.Random(3), LeadGuard(BOLT, DT), 0.0
    for _ in range(50000):
      sample = lead(rnd.uniform(-5, 100), rnd.uniform(-2, 30), rnd.uniform(-8, 4), rnd.random() < 0.95, rnd.random())
      prev = guard.brake_need(sample, rnd.uniform(0, 35), prev)
      self.assertTrue(-NEED_MAX - 1e-9 <= prev <= 0.0)


if __name__ == "__main__":
  unittest.main()