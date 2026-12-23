"""Stopping behind a standing car (2026-12-23): the real planner in simulated stops, with and without stop_gap.py.
Scenes, distance errors and the driving model's behaviour are made up."""
import math
import unittest
from types import SimpleNamespace as NS

import numpy as np

import openpilot.cereal.messaging as messaging
from openpilot.selfdrive.controls.lib import longitudinal_planner as lp
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.stop_gap import HARD_BRAKING, MAX_EASE, MODEL_BEYOND, TARGET_GAP, StopGap

from bolt_custom.tests.vehicle.test_lead_sim import DELAY_STEPS, DT, KPH, LAG_S, SERVICES, Messages, NoCamera, braking_lead, car_params, strongest_braking

BOLT = "CHEVROLET_BOLT_CC_2018_2021"
STOP_ACCEL_RATE = 1.0   # m/s^3, how the car is brought to rest once a stop is asked for


def approach(lead, v0, closer=True, slope=0.0, error=0.0, noise=0.0, model_gap=5.5, blocked_gap=None, seconds=30, lag=LAG_S, seed=1):
  """Rows of (time, speed, accel, planned accel, gap) until the end of the run. `blocked_gap`: the model stops this far
  behind the lead because someone stands between the cars."""
  rng = np.random.default_rng(seed)
  now, pitch = [1000.0], math.atan(slope)
  planner = lp.LongitudinalPlanner(car_params(), init_v=v0, init_a=0.0, clock_ns=lambda: int(now[0] * 1e9))
  planner.carrot_camera = NoCamera()
  assert planner.stop_gap.enabled
  planner.stop_gap.enabled = closer
  v, a, x, queue, rows, seen = v0, 0.0, 0.0, [0.0] * DELAY_STEPS, [], 0.0
  for i in range(int(seconds / DT)):
    lead_x, lead_v, lead_a = lead(i * DT)
    gap = lead_x - x
    seen += (rng.normal(0.0, noise) - seen) * 0.2 if noise else 0.0
    events = {name: messaging.new_message(name) for name in SERVICES}
    radar = events["radarState"].radarState
    for one in (radar.leadOne, radar.leadTwo):
      one.present, one.dRel, one.vLead, one.vLeadK, one.vRel = True, float(max(gap + error + seen, 0.1)), float(lead_v), float(lead_v), float(lead_v - v)
      one.aLeadK, one.aLeadTau, one.modelProb, one.radar, one.radarTrackId = float(lead_a), 0.3, 1.0, False, -1
    end = max(gap + lead_v ** 2 / 4.0 - (blocked_gap or model_gap), 0.0)
    wish = -min(1.1 * v ** 2 / (2 * max(end, 0.4)), 2.5) if v > 0.05 else 0.0
    if lead_v > 0.8:
      wish = max(wish, 0.6 if v < lead_v + 1.0 else wish)
    model = events["modelV2"].modelV2
    model.position.x = [float(min(max(v, 0.5 * lead_v) * s, end + lead_v * s)) for s in ModelConstants.T_IDXS]
    model.velocity.x = [float(v)] * len(ModelConstants.T_IDXS)
    model.acceleration.x = [0.0] * len(ModelConstants.T_IDXS)
    model.meta.disengagePredictions.gasPressProbs = [1.0] * 6
    model.action.desiredAcceleration, model.action.shouldStop = float(wish), bool(v < 0.3 and wish < 0.1)
    events["controlsState"].controlsState.longControlState = LongCtrlState.pid
    state = events["selfdriveState"].selfdriveState
    state.enabled, state.personality, state.experimentalMode = True, 2, True
    car = events["carState"].carState
    car.vEgo, car.aEgo, car.vCruise, car.canValid, car.standstill = float(v), float(a), 60.0, True, bool(v < 0.05)
    control = events["carControl"].carControl
    control.longActive, control.orientationNED = True, [0.0, float(pitch), 0.0]
    sm = Messages({name: getattr(event, name) for name, event in events.items()})
    sm.logMonoTime = {name: int(now[0] * 1e9) for name in events}
    sm.valid = {name: True for name in events}
    sm.alive = dict(sm.valid)
    planner.update(sm)
    target = float(planner.output_a_target)
    rows.append((i * DT, v, a, target, gap))
    queue.append(min(target, a - STOP_ACCEL_RATE * DT) if planner.output_should_stop else target)
    a += (max(queue.pop(0), -strongest_braking(pitch)) - a) * DT / lag
    v = v + a * DT
    if v <= 0.0:
      v, a = 0.0, max(a, 0.0)
    x += v * DT
    now[0] += DT
  return np.array(rows)


def standing(gap):
  return lambda t: (gap, 0.0, 0.0)


class TestStops(unittest.TestCase):
  def check(self, without, closer, low=3.9, high=6.0):
    self.assertLess(closer[-1, 1], 0.05)
    self.assertGreater(closer[:, 4].min(), low)
    self.assertLess(closer[-1, 4], max(high, 0.0))
    self.assertLess(closer[-1, 4], without[-1, 4] + 0.05)
    self.assertGreater(closer[:, 2].min(), without[:, 2].min() - 0.15)   # no harder braking anywhere

  def test_stops_closer_behind_a_standing_car(self):
    for kph in (20, 35, 50):
      with self.subTest(kph=kph):
        self.check(*(approach(standing(70.0), kph / KPH, closer) for closer in (False, True)))

  def test_stops_closer_behind_a_braking_car(self):
    v = 40 / KPH
    self.check(*(approach(braking_lead(v, v * 1.75 + 10, 2.0, 2.0), v, closer) for closer in (False, True)))

  def test_with_a_wrong_distance(self):
    for error in (-1.5, 1.0):
      with self.subTest(error=error):
        self.check(*(approach(standing(70.0), 35 / KPH, closer, error=error, noise=0.5) for closer in (False, True)), low=3.0, high=7.5)

  def test_downhill_and_with_a_slow_car(self):
    for more in ({"slope": -0.07}, {"slope": 0.05}, {"lag": 0.6}):
      with self.subTest(**more):
        self.check(*(approach(standing(70.0), 35 / KPH, closer, **more) for closer in (False, True)), low=3.5)

  def test_someone_between_the_cars(self):
    rows = approach(standing(70.0), 35 / KPH, blocked_gap=10.0)
    self.assertGreater(rows[-1, 4], 10.0 - MODEL_BEYOND - 0.3)

  def test_leaves_with_the_car_in_front(self):
    def lead(t):
      s = max(0.0, t - 25.0)
      return 60.0 + 0.5 * 1.2 * s ** 2, 1.2 * s, 1.2 if s else 0.0
    start = [next(row[0] for row in approach(lead, 35 / KPH, closer, seconds=32) if row[0] > 25.0 and row[1] > 0.3) for closer in (False, True)]
    self.assertLess(start[1] - start[0], 1.0)


class TestRules(unittest.TestCase):
  LEAD = NS(present=True, dRel=9.0, vLead=0.1, modelProb=1.0)
  FAR = NS(present=False, dRel=0.0, vLead=0.0, modelProb=0.0)

  def run_step(self, n=30, car=BOLT, **changes):
    gap, args = StopGap(car, DT), dict(active=True, v_ego=2.0, plan=-0.9, leads=(self.LEAD, self.FAR), model_end=4.0)
    for _ in range(n):
      args["leads"] = changes.get("leads", args["leads"])
      gap.distance = None
      out = gap.step(**{**args, **changes})
    return out

  def test_eases_only_within_its_bounds(self):
    out = self.run_step()
    self.assertGreater(out, -0.9)
    self.assertLessEqual(out, -0.9 + MAX_EASE)
    self.assertLess(out, 0.0)

  def test_leaves_everything_else_alone(self):
    def lead(**kw):
      return (NS(**{**vars(self.LEAD), **kw}), self.FAR)
    for name, change in (("another car", {"car": "TOYOTA_PRIUS"}), ("not engaged or stopping", {"active": False}),
                         ("fast", {"v_ego": 6.0}), ("nearly standing", {"v_ego": 0.2}), ("hard braking", {"plan": HARD_BRAKING - 0.1}),
                         ("speeding up", {"plan": 0.4}), ("no lead", {"leads": (self.FAR, self.FAR)}), ("moving lead", {"leads": lead(vLead=1.5)}),
                         ("reversing lead", {"leads": lead(vLead=-1.5)}), ("doubtful lead", {"leads": lead(modelProb=0.8)}),
                         ("already close", {"leads": lead(dRel=TARGET_GAP)}), ("a nearer second car", {"leads": (self.LEAD, NS(present=True, dRel=5.0))}),
                         ("the model stops here", {"model_end": 0.0, "v_ego": 3.0}), ("no model path", {"model_end": math.nan}),
                         ("a lower limit", {"limit": -0.9}), ("no distance", {"leads": lead(dRel=math.nan)}), ("just seen", {"n": 5})):
      with self.subTest(name):
        plan = change.get("plan", -0.9)
        self.assertEqual(self.run_step(**change), plan)

  def test_never_speeds_up_and_never_brakes_harder(self):
    rng = np.random.default_rng(3)
    gap = StopGap(BOLT, DT)
    for _ in range(4000):
      plan = rng.uniform(-3.0, 1.5)
      out = gap.step(active=bool(rng.random() > 0.05), v_ego=rng.uniform(0.0, 6.0), plan=plan, model_end=rng.uniform(0.0, 20.0),
                     leads=(NS(present=True, dRel=rng.uniform(3.0, 15.0), vLead=rng.normal(0.0, 0.3), modelProb=1.0), self.FAR))
      self.assertGreaterEqual(out, plan)
      self.assertLessEqual(out, max(plan, 0.0))
      self.assertLessEqual(out, plan + MAX_EASE)


if __name__ == "__main__":
  unittest.main()
