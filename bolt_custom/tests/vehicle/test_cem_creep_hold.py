"""After a stop-light stop, a small roll without the driver's gas must not release the stop hold.

Made-up traces shaped like a real event: the car stopped at a red light in conditional experimental
mode, rolled at about 0.1 m/s on regen alone one second later, the hold was dropped, chill mode
launched at +1.3 m/s^2 and the driver had to stop the car again while the light stayed red.
"""
from dataclasses import replace
import unittest

from openpilot.starpilot.conditional_mode import (
  Authority, ConditionalModePolicy, LeadEvidence, ManualIntent, ModeChoice, Reason, SceneEvidence,
)
from openpilot.starpilot.conditional_mode import policy as policy_module

AUTHORITY = Authority(True, True, False, True, True, True)
NO_LEAD = LeadEvidence(False, False, False)
DT = 0.05


def scene(now: float, speed: float, **changes) -> SceneEvidence:
  base = SceneEvidence(
    observed_mono_s=now, speed_mps=speed, set_speed_mps=16.7, lead=NO_LEAD, following_lead=False,
    left_blinker=False, right_blinker=False, lane_available=True, curve_detected=False,
    slow_lead_detected=False, stop_light_detected=False, standstill=False, traffic_mode=False,
    stop_sign_confirmed=False, forcing_stop=False, adjacent_lead_ambiguous=False,
    low_speed_stop_scene=False, launch_candidate=False, launch_forced_exit=False, launch_lead=False,
    pedal_override=False,
  )
  return replace(base, **changes)


class Trace:
  def __init__(self):
    self.policy = ConditionalModePolicy()
    self.now = 10.0

  def run(self, seconds: float, speed: float, **changes):
    results = []
    for _ in range(int(round(seconds / DT))):
      results.append(self.policy.step(self.now, ModeChoice.CEM, ManualIntent.NONE, AUTHORITY, scene(self.now, speed, **changes)))
      self.now += DT
    return results

  def stop_at_red_light(self):
    approach = self.run(1.0, 2.0, stop_light_detected=True)
    stopped = self.run(1.0, 0.0, standstill=True, standstill_stop_hold=True)
    return approach + stopped


def held(results) -> bool:
  return all(r.effective_longitudinal and r.reason is Reason.CEM_STOP for r in results)


class CemCreepHoldTest(unittest.TestCase):
  def test_red_light_stop_is_held_first(self):
    self.assertTrue(held(Trace().stop_at_red_light()[20:]))

  def test_creep_without_gas_keeps_the_stop_hold(self):
    trace = Trace(); trace.stop_at_red_light()
    creep = trace.run(1.0, 0.11, stop_light_detected=False)
    self.assertTrue(held(creep), [r.reason for r in creep][:5])
    again = trace.run(1.0, 0.0, standstill=True, standstill_stop_hold=True)
    self.assertTrue(held(again))

  def test_unknown_pedal_still_keeps_the_hold(self):
    trace = Trace(); trace.stop_at_red_light()
    self.assertTrue(held(trace.run(0.5, 0.2, stop_light_detected=False, pedal_override=None)))

  def test_driver_gas_releases_at_once(self):
    trace = Trace(); trace.stop_at_red_light()
    gas = trace.run(0.5, 0.2, stop_light_detected=False, pedal_override=True)
    self.assertFalse(gas[0].effective_longitudinal)

  def test_real_green_at_standstill_still_releases(self):
    trace = Trace(); trace.stop_at_red_light()
    green = trace.run(0.5, 0.0, standstill=True, standstill_stop_hold=False)
    self.assertFalse(green[-1].effective_longitudinal)

  def test_moving_off_for_real_ends_the_creep_hold(self):
    trace = Trace(); trace.stop_at_red_light()
    trace.run(0.5, 0.2, stop_light_detected=False)
    moving = trace.run(0.5, policy_module.CEM_STOP_CREEP_MPS + 0.3, stop_light_detected=False)
    self.assertFalse(moving[-1].effective_longitudinal)

  def test_roll_without_a_previous_stop_hold_is_untouched(self):
    trace = Trace()
    trace.run(1.0, 0.0, standstill=True, standstill_stop_hold=False)
    roll = trace.run(0.5, 0.2, stop_light_detected=False)
    self.assertFalse(any(r.effective_longitudinal for r in roll))

  def test_threshold_is_a_creep_not_a_launch(self):
    self.assertGreater(policy_module.CEM_STOP_CREEP_MPS, 0.15)
    self.assertLessEqual(policy_module.CEM_STOP_CREEP_MPS, 1.0)


if __name__ == "__main__":
  unittest.main()