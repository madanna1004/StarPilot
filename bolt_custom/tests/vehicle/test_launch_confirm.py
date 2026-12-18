"""After a stop with no lead the car waits for the driver (gas tap or RES); leads are still followed."""
import unittest
from types import SimpleNamespace as NS

from openpilot.selfdrive import launch_confirm as lc
from openpilot.selfdrive.launch_confirm import LaunchConfirm
from openpilot.selfdrive.test.longitudinal_maneuvers.plant import Plant

BOLT = "CHEVROLET_BOLT_CC_2018_2021"
DT = 0.05
NO_LEAD = NS(present=False, modelProb=0.0, dRel=0.0, vLead=0.0)


def lead(d, v=0.0, prob=1.0):
  return NS(present=True, modelProb=prob, dRel=d, vLead=v)


def car(gas=False, res=False, other=None):
  events = [NS(type="accelCruise", pressed=True)] if res else []
  if other:
    events.append(NS(type=other, pressed=True))
  return NS(gasPressed=gas, buttonEvents=events)


def run(g, seconds, **kw):
  out = None
  for _ in range(int(round(seconds / DT))):
    out = g.step(**{"engaged": True, "v_ego": 0.0, "lead": NO_LEAD, "car_state": car(), **kw})
  return out


class TestLaunchConfirm(unittest.TestCase):
  def test_holds_after_a_stop_with_no_lead(self):
    g = LaunchConfirm(BOLT, DT)
    self.assertFalse(run(g, 0.5).hold)  # not yet: stopped under ARM_AFTER_S
    self.assertTrue(run(g, 1.0).hold)
    self.assertTrue(run(g, 60.0).hold)  # stays held for a long red light

  def test_gas_tap_or_res_releases(self):
    for kind in ("gas", "res"):
      with self.subTest(kind=kind):
        g = LaunchConfirm(BOLT, DT)
        run(g, 2.0)
        step = g.step(engaged=True, v_ego=0.0, lead=NO_LEAD, car_state=car(gas=kind == "gas", res=kind == "res"))
        self.assertFalse(step.hold)
        self.assertFalse(run(g, 3.0).hold)  # one tap is enough
        self.assertFalse(g.step(engaged=True, v_ego=2.0, lead=NO_LEAD, car_state=car()).hold)

  def test_other_buttons_do_not_release(self):
    g = LaunchConfirm(BOLT, DT)
    run(g, 2.0)
    for other in ("decelCruise", "cancel", "mainCruise"):
      self.assertTrue(g.step(engaged=True, v_ego=0.0, lead=NO_LEAD, car_state=car(other=other)).hold)

  def test_close_lead_is_followed_as_before(self):
    g = LaunchConfirm(BOLT, DT)
    self.assertFalse(run(g, 30.0, lead=lead(7.0)).hold)
    # the lead pulls away: still followed while it is moving within 60 m
    self.assertFalse(run(g, 3.0, lead=lead(35.0, v=4.0)).hold)

  def test_lead_that_turns_away_then_no_lead_needs_confirmation(self):
    g = LaunchConfirm(BOLT, DT)
    run(g, 10.0, lead=lead(7.0))
    self.assertTrue(run(g, 0.2).hold)  # stopped long enough already: arms as soon as the lead is gone

  def test_far_standing_lead_does_not_count(self):
    g = LaunchConfirm(BOLT, DT)
    self.assertTrue(run(g, 2.0, lead=lead(45.0, v=0.0)).hold)
    g = LaunchConfirm(BOLT, DT)
    self.assertTrue(run(g, 2.0, lead=lead(10.0, prob=0.3)).hold)  # unsure lead

  def test_moving_or_disengaged_resets(self):
    g = LaunchConfirm(BOLT, DT)
    run(g, 2.0)
    self.assertFalse(g.step(engaged=False, v_ego=0.0, lead=NO_LEAD, car_state=car()).hold)
    self.assertFalse(run(g, 0.5).hold)  # needs a fresh second of standstill
    g2 = LaunchConfirm(BOLT, DT)
    self.assertFalse(run(g2, 5.0, v_ego=10.0).hold)  # driving: never holds
    self.assertFalse(run(g2, 5.0, v_ego=0.8).hold)  # rolling slowly, never stopped

  def test_regen_creep_counts_as_stopped(self):
    g = LaunchConfirm(BOLT, DT)
    self.assertTrue(run(g, 2.0, v_ego=0.1).hold)

  def test_navi_hook(self):
    g = LaunchConfirm(BOLT, DT)
    run(g, 2.0)
    self.assertFalse(g.step(engaged=True, v_ego=0.0, lead=NO_LEAD, car_state=car(), navi_green=True).hold)
    self.assertTrue(g.step(engaged=True, v_ego=0.0, lead=NO_LEAD, car_state=car(), navi_green=False).hold)
    self.assertFalse(g.step(engaged=True, v_ego=0.0, lead=NO_LEAD, car_state=car(gas=True), navi_green=False).hold)

  def test_other_cars_untouched(self):
    g = LaunchConfirm("HONDA_CIVIC", DT)
    self.assertFalse(run(g, 5.0).hold)


class TestPlannerHold(unittest.TestCase):
  def drive(self, gas_at=None, seconds=8.0, navi=None):
    plant = Plant(speed=0.0)
    planner = plant.planner
    planner.launch_confirm = LaunchConfirm(BOLT, DT)
    update = planner.update
    state = {"t": 0.0, "clock": 500.0}
    planner.navi_signal = NS(update=lambda now_s: navi(state["t"]) if navi else None)

    def clocked(sm, *a, **k):
      sm["selfdriveState"].enabled = True
      sm["carControl"].longActive = True
      sm["carState"].gasPressed = gas_at is not None and gas_at <= state["t"] < gas_at + 0.2
      state["clock"] += DT
      return update(sm, now_ns=int(state["clock"] * 1e9))
    planner.update = clocked
    log = []
    while state["t"] < seconds:
      # stopped at a light for 2 s (set speed 0), then the plan wants to go (set speed 40 km/h)
      plant.step(v_cruise=(0.0 if state["t"] < 2.0 else 40 / 3.6), v_lead=0.0, prob_lead=0.0)
      log.append((state["t"], float(planner.output_a_target), bool(planner.output_should_stop), planner.launch_hold, float(plant.speed)))
      state["t"] += DT
    return log

  def test_planner_keeps_the_car_stopped_until_gas(self):
    held = self.drive()
    late = [r for r in held if r[0] > 1.5]
    self.assertTrue(all(r[3] and r[2] and r[1] <= lc.HOLD_ACCEL + 1e-6 for r in late), late[:3])
    self.assertLess(max(r[4] for r in held), 0.3)  # the car never moves
    tapped = self.drive(gas_at=4.0)
    after = [r for r in tapped if r[0] > 4.5]
    self.assertTrue(all(not r[3] for r in after))
    self.assertGreater(max(r[1] for r in after), 0.3)  # launches toward the set speed
    self.assertGreater(tapped[-1][4], 1.0)

  def test_planner_goes_on_navi_green_and_stays_on_red(self):
    red = self.drive(navi=lambda t: False)
    self.assertLess(max(r[4] for r in red), 0.3)
    green_at_4 = self.drive(navi=lambda t: False if t < 4.0 else True)
    self.assertTrue(all(r[3] for r in green_at_4 if 1.5 < r[0] < 4.0))
    self.assertTrue(all(not r[3] for r in green_at_4 if r[0] > 4.3))
    self.assertGreater(green_at_4[-1][4], 1.0)  # launched without a gas tap


if __name__ == "__main__":
  unittest.main()
