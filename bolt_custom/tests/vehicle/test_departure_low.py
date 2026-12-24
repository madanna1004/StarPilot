"""The "car ahead has left" and "green light" notices while standing in L (2026-12-24): the Bolt is driven in L and has
no radar, and the notices only knew D and radar leads. The scenes are made up."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np

from openpilot.common.params import Params
from openpilot.starpilot.audio.departure_alert import KEYS, DepartureNotifications, departure_alerts
from openpilot.starpilot.conditional_mode.tests.test_projection import FakeSubMaster, serialized_scene

NOW, DRIVE, TICK = 100_000_000_000, 90_000_000_000, 50_000_000
GREEN, LEAD = 1, 2
CP = NS(openpilotLongitudinalControl=True, pcmCruise=False, carFingerprint="CHEVROLET_BOLT_CC_2018_2021", passive=False,
        dashcamOnly=False, notCar=False, radarUnavailable=True)


def notices(gear, *, lead=True, prob=0.95, start=5.0, y=0.0, leaves=True, gas=False, on=(True, True), speed=2.0, seconds=9.0, jitter=0.0):
  """Ticks at which a notice came. The car ahead stands `start` m away and leaves at 5 s; with no car ahead the model wants
  to stand until 5 s."""
  with tempfile.TemporaryDirectory() as d:
    params = Params(d)
    for key, value in zip(KEYS, on, strict=True):
      path = Path(params.get_param_path(key))
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_bytes(b"1" if value else b"0")
    owner, out = DepartureNotifications(params), {}
    planner = NS(mpc=NS(params=np.array([[0.0, 0.0, 0.0, 0.0, 1.45]])))
    for tick in range(round(seconds * 20)):
      now, gone = NOW + tick * TICK, max(0.0, tick / 20 - 5.0) if leaves else 0.0
      scene = {k: v.as_builder() for k, v in serialized_scene(
        now, speed=0.0, standstill=True, horizon=80.0 if gone else 30.0, lead_present=lead,
        lead_distance=start + speed * gone + jitter * (tick % 2), lead_speed=speed if gone else 0.0).items()}
      scene["carState"].gearShifter, scene["carState"].gasPressed = gear, gas
      scene["controlsState"].curvature = 0.0
      scene["modelV2"].action.shouldStop = not gone
      ahead = scene["radarState"].leadOne
      ahead.radar, ahead.radarTrackId, ahead.modelProb, ahead.yRel = False, -1, prob, y
      scene["deviceState"] = NS(started=True, startedMonoTime=DRIVE)
      sm = FakeSubMaster(scene, now)
      for name in ("valid", "alive", "seen"):
        getattr(sm, name)["deviceState"] = True
      sm.logMonoTime["deviceState"] = now
      sm.recv_time["deviceState"] = now / 1e9
      sm.all_checks = lambda names: True
      kind, stamp = owner.sample(sm, CP, planner, clocks=(now, now, 0))
      if kind:
        out.setdefault((kind, stamp), tick / 20)
    return [(kind, at) for (kind, _), at in out.items()]


class TestDepartureNoticeInL(unittest.TestCase):
  def test_the_car_ahead_leaves(self):
    for gear in ("low", "drive", "manumatic"):
      with self.subTest(gear=gear):
        got = notices(gear)
        self.assertEqual([kind for kind, _ in got], [LEAD])  # once
        self.assertTrue(5.4 <= got[0][1] <= 6.0, got)        # after the first metre

  def test_not_in_park_reverse_or_neutral(self):
    for gear in ("park", "reverse", "neutral", "unknown"):
      with self.subTest(gear=gear):
        self.assertEqual(notices(gear), [])

  def test_a_standing_queue_stays_quiet(self):
    self.assertEqual(notices("low", leaves=False), [])
    self.assertEqual(notices("low", leaves=False, jitter=0.9), [])  # the camera distance wobbles

  def test_only_a_sure_car_in_our_lane_counts(self):
    self.assertEqual(notices("low", prob=0.6), [])
    self.assertEqual(notices("low", y=2.5), [])
    self.assertEqual(notices("low", start=40.0), [])

  def test_quiet_when_the_driver_already_goes_or_the_setting_is_off(self):
    self.assertEqual(notices("low", gas=True), [])
    self.assertEqual(notices("low", on=(True, False)), [])

  def test_the_alert_reaches_the_screen_in_l(self):
    for gear, shown in (("low", 1), ("drive", 1), ("park", 0)):
      with self.subTest(gear=gear):
        plan = NS(departureAlertKind=LEAD, departureAlertMonoTime=NOW - TICK, version=1, driveStartMonoTime=DRIVE,
                  modelMonoTime=NOW - TICK, sourcePlanMonoTime=NOW - TICK // 2)
        sm = FakeSubMaster({"starpilotLongitudinalPlan": plan, "deviceState": NS(started=True, startedMonoTime=DRIVE)}, NOW)
        for name in ("starpilotLongitudinalPlan", "deviceState"):
          sm.logMonoTime[name] = NOW - TICK // 2
          sm.recv_time[name] = (NOW - TICK // 2) / 1e9
        sm.all_checks = lambda names: True
        from opendbc.car.structs import car
        cs = car.CarState.new_message(canValid=True, standstill=True, gearShifter=gear)
        alerts = departure_alerts(sm, cs, enabled=(True, True), now_ns=NOW, car_ns=NOW - 5_000_000, car_valid=True)
        self.assertEqual(len(alerts), shown)
        self.assertEqual([a.alert_text_1 for a in alerts], ["Lead Vehicle Departing"] * shown)


if __name__ == "__main__":
  unittest.main()
