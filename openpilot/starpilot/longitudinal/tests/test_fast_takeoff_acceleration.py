import numpy as np
import pytest

from opendbc.car.interfaces import ACCEL_MAX
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner, get_cruise_accel, get_max_accel, launch_accel_cap
from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame, NOW, DRIVE
from openpilot.starpilot.longitudinal.tests.test_ioniq6_start import candidate


@pytest.mark.parametrize('speed', [0., .5, 1., 2., 3., 4., 5., 6., 8., 9.])
def test_fast_takeoffs_keep_the_normal_low_speed_limit(speed):
  # local: Faster Takeoffs leaves earlier, but never accelerates harder (upstream: up to 3.5)
  assert get_max_accel(speed, True) == get_max_accel(speed) == pytest.approx(1.6 - .04 * speed)


@pytest.mark.parametrize('speed', [10., 15., 25., 40., 50.])
def test_fast_takeoffs_rejoin_unchanged_normal_acceleration_by_10ms(speed):
  assert get_max_accel(speed, True) == get_max_accel(speed)


@pytest.mark.parametrize('cap', [.2, .8, 1.2])
def test_saved_lower_cap_and_cruise_ceiling_still_bound_fast_takeoff(cap):
  cp = candidate()[1]
  assert get_cruise_accel(False, 30., 0., cap, 0., cp, .05, 0., True,
                          selected_acceleration_max=cap, faster_takeoffs=True) == cap
  assert get_cruise_accel(False, .1, 0., .1, 0., cp, .05, 0., True,
                          faster_takeoffs=True) == .1


def test_toggle_keeps_braking_and_the_experimental_acceleration_ceiling():
  cp = candidate()[1]
  for e2e in (False, True):
    for set_speed in (0., 1.):
      args = (e2e, set_speed, 3., -1., 0., cp, .05, 0., True)
      assert get_cruise_accel(*args, faster_takeoffs=True) == get_cruise_accel(*args)
  args = (True, 30., 0., 2., 0., cp, .05, 0., True)
  assert get_cruise_accel(*args, faster_takeoffs=True) == get_cruise_accel(*args) == ACCEL_MAX  # local: one ceiling for both
  for enabled, ceiling in ((False, ACCEL_MAX), (True, ACCEL_MAX)):
    accel = 0.
    for _ in range(50):
      accel = get_cruise_accel(True, 30., 0., accel, 0., cp, .05, 0., True, faster_takeoffs=enabled)
      assert accel <= ceiling
    assert accel == ceiling


def test_real_ioniq_planner_launches_at_our_cap_after_release_and_keeps_model_stop():
  cp = candidate()[1]
  normal, faster = (LongitudinalPlanner(cp) for _ in range(2))
  outputs = []
  for tick in range(65):
    now = NOW + tick * 50_000_000
    sm = Frame()
    sm.logMonoTime = dict.fromkeys(sm, now - 5_000_000)
    sm.recv_time = dict.fromkeys(sm, (now - 5_000_000) / 1e9)
    sm['carState'].vEgo = 0.
    sm['carState'].standstill = True
    sm['carState'].vCruise = 72.
    sm['selfdriveState'].experimentalMode = tick < 8
    sm['modelV2'].action.shouldStop = tick < 8
    sm['modelV2'].action.desiredAcceleration = -.04 if tick < 8 else 2.1
    for planner, enabled in ((normal, False), (faster, True)):
      planner.update(sm, faster_lead_takeoff=enabled, takeoff_drive_id=DRIVE, now_ns=now, drive_id=DRIVE)
      assert planner.mpc.solution_status == 0
      assert planner.output_a_target <= launch_accel_cap(0.) == 1.3
      if tick < 8:
        assert planner.output_should_stop
        assert planner.output_a_target <= 0.
    outputs.append((float(normal.output_a_target), float(faster.output_a_target)))
  assert outputs[-1] == pytest.approx((1.3, 1.3))  # local: the launch cap holds for both (upstream: 1.6 and 3.5)
  assert not faster.output_should_stop
  assert np.isfinite(outputs).all()


def test_fast_takeoff_accelerates_like_normal_after_first_few_mph():
  cp = candidate()[1]
  for speed in (3., 4., 5., 6., 8.):
    normal = faster = 0.
    for _ in range(40):
      normal = get_cruise_accel(False, 30., speed, normal, 0., cp, .05, 0., True)
      faster = get_cruise_accel(False, 30., speed, faster, 0., cp, .05, 0., True, faster_takeoffs=True)
    assert faster == normal == pytest.approx(1.6 - .04 * speed)  # local: upstream goes on harder


@pytest.mark.parametrize('speed', [3., 5., 8.])
def test_extended_takeoff_still_obeys_selected_cap_set_speed_and_cornering(speed):
  cp = candidate()[1]
  args = (False, 30., speed, 2., 0., cp, .05, 0., True)
  assert get_cruise_accel(False, 30., speed, .7, 0., cp, .05, 0., True, selected_acceleration_max=.7, faster_takeoffs=True) <= .7
  assert get_cruise_accel(False, speed + .1, speed, 0., 0., cp, .05, 0., True, faster_takeoffs=True) <= (speed + .1) - speed
  straight = get_cruise_accel(*args, faster_takeoffs=True)
  curve = get_cruise_accel(False, 30., speed, 2., 180., cp, .05, 0., True, faster_takeoffs=True)
  assert curve <= straight
