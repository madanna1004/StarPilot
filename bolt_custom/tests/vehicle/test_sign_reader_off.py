"""The camera traffic-sign reader stays off on this car, and the red-light stop works without it (local, 2026-12-23)."""
import tempfile
import unittest

from opendbc.car.gm.tests.test_bolt_cc import params as bolt_params
from opendbc.car.gm.values import CAR
from openpilot.common.params import Params
from openpilot.starpilot.feature_runtime import enabled
from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import DRIVE, Frame
from openpilot.starpilot.tests.test_feature_runtime import long_cp
from openpilot.system.manager.process_config import managed_processes, sign_reader_dropped, vision_slc_development


def bolt():
  return bolt_params(CAR.CHEVROLET_BOLT_CC_2018_2021, present=True)


class SignReaderOff(unittest.TestCase):
  def setUp(self):
    folder = tempfile.TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.params = Params(folder.name)
    self.params.put_bool("ForceStops", True, block=True)         # the red-light stop
    self.params.put_bool("ShowSpeedLimits", True, block=True)
    self.params.put("SLCPriority1", "Vision", block=True)        # the default first source of speed limits

  def test_neither_speed_signs_nor_the_red_light_stop_start_it(self):
    cp = bolt()
    self.assertTrue(sign_reader_dropped(cp))
    for feature in ("vision", "vision_stop"):
      self.assertTrue(enabled(self.params, cp, feature, {}))     # both still ask for it
    self.assertIs(vision_slc_development(True, self.params, cp), False)
    self.assertFalse(managed_processes["vision_slc"].should_run(True, self.params, cp))

  def test_other_cars_keep_it(self):
    for cp in (long_cp(), None, object()):
      self.assertFalse(sign_reader_dropped(cp))
    self.assertTrue(vision_slc_development(True, self.params, long_cp()))
    self.assertFalse(vision_slc_development(False, self.params, long_cp()))

  def drive(self, horizon, ticks=60):
    owner, cp = EnhancedStopRuntime(self.params), bolt()
    for tick in range(ticks):
      sm = Frame(tick, horizon=horizon)
      self.assertNotIn("slcVisionObservation", sm)
      plan = owner.sample(sm, cp, now_ns=sm.stamp + 1_000_000, now_boot_ns=sm.stamp + 2_001_000_000, drive_id=DRIVE,
                          follow_seconds=1.45, traffic_mode=False)
    return owner, plan

  def test_red_light_still_stops_the_car(self):
    owner, plan = self.drive(horizon=40.0)                       # at 36 km/h the model's path ends 40 m ahead
    self.assertTrue(plan.forcing)
    self.assertTrue(owner.policy.from_light)
    self.assertFalse(owner.policy.sign_confirmed)
    _, clear = self.drive(horizon=190.0)
    self.assertFalse(clear.forcing)


if __name__ == "__main__":
  unittest.main()
