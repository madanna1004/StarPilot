"""Pedal, cancel button, steering and gear behaviour of the 2018-21 Bolt EV without factory ACC."""
import math
import unittest

from opendbc.can import CANPacker
from opendbc.car.gm import carcontroller as cc
from opendbc.car.gm.conventional_pedal import CancelCredit
from opendbc.car.gm.gmcan import create_buttons, create_shifted_cancel
from opendbc.car.gm.values import CAR, CruiseButtons
from openpilot.starpilot.conditional_mode import stop_release
from openpilot.starpilot.lateral import bolt_policy

BOLT = CAR.CHEVROLET_BOLT_CC_2018_2021


def neutral(counter):
  """Wheel buttons at rest, exactly as this car sends them: the checksum runs one counter step behind."""
  checksum = 0xF0 + ((counter + 3) % 4) * 0x3F0
  return bytes((0, 0, 0, 0, counter, 0x10 | (checksum >> 8), checksum & 0xFF))


class TestPedal(unittest.TestCase):
  def test_full_regen_starts_earlier_only_on_a_downhill(self):
    speed = lambda pitch, car=BOLT: cc.bolt_full_regen_stop_speed(car, pitch)  # noqa: E731
    for pitch in ([0.0, 0.0, 0.0], [0.0, 0.06, 0.0], [0.0, -0.02, 0.0], [], [0.0, math.nan, 0.0]):
      self.assertAlmostEqual(speed(pitch), 0.25)
    self.assertAlmostEqual(speed([0.0, -0.06, 0.0]), 0.8)
    self.assertAlmostEqual(speed([0.0, -0.06, 0.0], CAR.CHEVROLET_BOLT_CC_2022_2023), 0.25)

  def test_launch_prefill_only_for_a_real_launch(self):
    fill = cc.bolt_launch_prefill
    self.assertEqual(fill(0.0, 0.20, 0.5, 0.0, False, False), cc.BOLT_LAUNCH_PREFILL)
    self.assertLess(cc.BOLT_LAUNCH_PREFILL, 0.14)  # 0.14 does not move the car
    self.assertEqual(fill(0.0, 0.09, 0.1, 0.0, False, False), 0.09)
    self.assertEqual(fill(0.15, 0.20, 0.5, 0.0, False, False), 0.15)
    for args in ((0.5, 0.0, True, False), (0.5, 0.0, False, True), (0.5, 0.3, False, False), (-0.5, 0.0, False, False), (math.nan, 0.0, False, False)):
      with self.subTest(args=args):
        self.assertEqual(fill(0.0, 0.20, *args), 0.0)


class TestCancelButton(unittest.TestCase):
  def test_cancel_frame_matches_this_car(self):
    for counter in range(4):
      address, data, bus = create_shifted_cancel(0, counter)
      rest = neutral(counter)
      self.assertEqual((address, bus, len(data)), (0x1E1, 0, 7))
      self.assertEqual(data[:5], rest[:5])
      self.assertEqual(data[5] >> 4, CruiseButtons.CANCEL)
      self.assertEqual(((rest[5] & 15) << 8 | rest[6]) - ((data[5] & 15) << 8 | data[6]), (CruiseButtons.CANCEL - 1) << 4)

  def credit(self, frames):
    owner = CancelCredit(allow_non_acc_neutral=True)
    for i, frame in enumerate(frames):
      owner.observe([(1_000_000_000 + i * 30_000_000, [(0x1E1, frame, 0)])])
    return owner

  def test_only_real_resting_buttons_allow_a_cancel(self):
    owner = self.credit([neutral(i % 4) for i in range(5)])
    self.assertTrue(owner.shifted)
    self.assertGreater(owner.credit_ns, 0)
    broken = bytearray(neutral(1))
    broken[6] ^= 1
    self.assertEqual(self.credit([neutral(0), bytes(broken)]).credit_ns, 0)

  def test_other_button_layout_is_still_recognised(self):
    packer = CANPacker("gm_global_a_powertrain_generated")
    owner = self.credit([bytes(create_buttons(packer, 0, i % 4, CruiseButtons.UNPRESS)[1]) for i in range(5)])
    self.assertFalse(owner.shifted)
    self.assertGreater(owner.credit_ns, 0)


class TestGearAndSteering(unittest.TestCase):
  def test_start_behind_a_lead_is_allowed_in_drive_and_low_only(self):
    gear = stop_release.structs.CarState.GearShifter
    self.assertEqual(set(stop_release.FORWARD_GEARS), {gear.drive, gear.low})
    self.assertGreaterEqual(stop_release.LEAD_RELEASE_EXTENT_M, 45.0)

  def test_low_speed_steering_is_softened_only_for_this_generation(self):
    self.assertEqual(bolt_policy.LOW_SPEED_TAME_GENERATIONS, (2018,))
    self.assertEqual(bolt_policy.BOLT_GENERATIONS[BOLT], 2018)
    self.assertTrue(0 < bolt_policy.LOW_SPEED_FRICTION_SCALE <= bolt_policy.LOW_SPEED_P_SCALE <= 1)
    self.assertLessEqual(max(bolt_policy.LOW_SPEED_TAME_BP), 11.0)

  def test_controller_uses_the_slope_rule_for_the_final_stop(self):
    self.assertIn("bolt_full_regen_stop_speed", cc.CarController.update.__code__.co_names)


if __name__ == "__main__":
  unittest.main()