"""Simulated drives behind a lead: the real planner and solver with this car's regen-only braking.

The car model brakes no harder than was measured (about 2.6 m/s^2 on the flat, less on a downhill). Scenes are made up.
"""
import math
import unittest

import numpy as np

import openpilot.cereal.messaging as messaging
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.values import CAR
from openpilot.selfdrive.controls.lib import longitudinal_planner as lp
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.modeld.constants import ModelConstants

KPH = 3.6
DT = 0.05
LAG_S, DELAY_STEPS = 0.3, 4
SERVICES = ("radarState", "controlsState", "selfdriveState", "carState", "vehicleParameters", "carControl", "modelV2")


class Messages(dict):
  pass


class NoCamera:
  def update(self, *args):
    return None


def car_params():
  cp = CarInterface.get_non_essential_params(CAR.CHEVROLET_BOLT_CC_2018_2021)
  cp.openpilotLongitudinalControl = True
  return cp


def strongest_braking(pitch):
  return 2.65 - 7.5 * max(0.0, -math.sin(pitch) - 0.005)


def braking_lead(v0, gap, brake, start):
  """A lead that drives v0, then brakes to a stop: time -> (position, speed, accel)."""
  def at(t):
    s = max(0.0, t - start)
    moving = min(s, v0 / brake)
    return gap + v0 * min(t, start) + v0 * moving - 0.5 * brake * moving ** 2, max(v0 - brake * s, 0.0), -brake if 0 < s < v0 / brake else 0.0
  return at


def drive(v0, lead, slope, seconds, guard):
  """Rows of (time, position, speed, accel, planned accel, gap)."""
  now, pitch = [1000.0], math.atan(slope)
  planner = lp.LongitudinalPlanner(car_params(), init_v=v0, init_a=0.0, clock_ns=lambda: int(now[0] * 1e9))
  planner.carrot_camera = NoCamera()
  assert planner.lead_guard.enabled
  planner.lead_guard.enabled = guard
  v, a, x, queue, rows = v0, 0.0, 0.0, [0.0] * DELAY_STEPS, []
  for i in range(int(seconds / DT)):
    lead_x, lead_v, lead_a = lead(i * DT)
    events = {name: messaging.new_message(name) for name in SERVICES}
    radar = events["radarState"].radarState
    radar.leadTwo.dRel = 200.0
    one = radar.leadOne
    one.present, one.dRel, one.vLead, one.vLeadK, one.vRel = True, float(max(lead_x - x, 0.1)), float(lead_v), float(lead_v), float(lead_v - v)
    one.aLeadK, one.aLeadTau, one.modelProb, one.radar, one.radarTrackId = float(lead_a), 0.3, 1.0, False, -1
    model = events["modelV2"].modelV2
    model.position.x = [float((v + 0.5) * s) for s in ModelConstants.T_IDXS]
    model.velocity.x = [float(v)] * len(ModelConstants.T_IDXS)
    model.acceleration.x = [0.0] * len(ModelConstants.T_IDXS)
    model.meta.disengagePredictions.gasPressProbs = [1.0] * 6
    events["controlsState"].controlsState.longControlState = LongCtrlState.pid
    state = events["selfdriveState"].selfdriveState
    state.enabled, state.personality = True, 2
    car = events["carState"].carState
    car.vEgo, car.aEgo, car.vCruise, car.canValid, car.standstill = float(v), float(a), float(v0 * KPH + 15), True, bool(v < 0.05)
    control = events["carControl"].carControl
    control.longActive, control.orientationNED = True, [0.0, float(pitch), 0.0]
    sm = Messages({name: getattr(event, name) for name, event in events.items()})
    sm.logMonoTime = {name: int(now[0] * 1e9) for name in events}
    sm.valid = {name: True for name in events}
    sm.alive = dict(sm.valid)
    planner.update(sm)
    target = float(planner.output_a_target)
    rows.append((i * DT, x, v, a, target, lead_x - x))
    queue.append(target)
    a += (max(queue.pop(0), -strongest_braking(pitch)) - a) * DT / LAG_S
    v = max(0.0, v + a * DT)
    x += v * DT
    now[0] += DT
  return np.array(rows)


class TestBehindALead(unittest.TestCase):
  def test_stops_behind_a_braking_lead(self):
    for slope in (0.0, -0.04, -0.07):
      for kph, brake in ((30, 3.0), (50, 2.0), (50, 3.0), (60, 2.0)):
        with self.subTest(slope=slope, kph=kph, brake=brake):
          v = kph / KPH
          lead = braking_lead(v, v * 1.75 + 10, brake, 2.0)
          without, with_guard = (drive(v, lead, slope, 25, guard) for guard in (False, True))
          self.assertGreater(with_guard[:, 5].min(), 2.0)
          self.assertGreaterEqual(with_guard[:, 5].min(), without[:, 5].min() - 0.5)
          self.assertLess(with_guard[-1, 2], 0.3)

  def test_steady_following_on_the_flat_is_unchanged(self):
    v = 50 / KPH
    runs = [drive(v, lambda t: (35 + v * t, v, 0.0), 0.0, 15, guard) for guard in (False, True)]
    self.assertLess(np.abs(runs[0][:, 4] - runs[1][:, 4]).max(), 1e-6)

  def test_downhill_keeps_more_room(self):
    v = 50 / KPH
    gaps = [drive(v, lambda t: (35 + v * t, v, 0.0), -0.07, 30, guard)[-1, 5] for guard in (False, True)]
    self.assertGreater(gaps[1], gaps[0] + 3.0)

  def test_standing_car_seen_at_70_m(self):
    for slope in (0.0, -0.07):
      with self.subTest(slope=slope):
        rows = drive(50 / KPH, lambda t: (70.0, 0.0, 0.0), slope, 25, True)
        self.assertGreater(rows[:, 5].min(), 2.0)


if __name__ == "__main__":
  unittest.main()