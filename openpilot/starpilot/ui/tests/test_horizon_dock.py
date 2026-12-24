from dataclasses import replace
from types import SimpleNamespace

import pytest

from openpilot.starpilot.ui.onroad_horizon_dock import HorizonDock
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert, OnroadInput, OnroadState, SpeedLimitObservation
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl


@pytest.fixture
def road():
  return OnroadState(True, True, 20., 90., SpeedLimitObservation(), drive_frame=1, longitudinal_active=True,
                     horizon_layout=True, viewport_width=2160, e2e_selected=True)


def dock():
  return HorizonDock(SimpleNamespace(profile=Profile.LARGE))


def step(d, *args):
  d.update(*args)
  return d.extension


def test_open_hold_and_reverse(road):
  d = dock()
  lead, slow = replace(road, e2e_slowdown='Lead vehicle'), replace(road, e2e_slowdown='Slowing')
  assert step(d, road, rl.GREEN, 0) == step(d, road, rl.GREEN, 1) == 0
  assert step(d, lead, rl.ORANGE, 1.1) == step(d, lead, rl.ORANGE, 1.5) == 0
  assert step(d, lead, rl.ORANGE, 1.6) == 0
  assert step(d, lead, rl.ORANGE, 1.94) > 1 and 1 < d.extension < 1.05
  assert step(d, lead, rl.ORANGE, 2.08) == 1 and d.extension == 1
  assert step(d, lead, rl.ORANGE, 20) == 1
  assert step(d, road, rl.GREEN, 21.99) == 1 and d.frame_cue == 'lead'
  assert step(d, road, rl.GREEN, 22) == 1
  assert 0 < step(d, road, rl.GREEN, 22.125) < 1 and d.frame_cue == 'lead'
  assert step(d, road, rl.GREEN, 22.25) == 0
  step(d, slow, rl.ORANGE, 23)
  step(d, slow, rl.ORANGE, 23.5)
  assert step(d, slow, rl.ORANGE, 23.98) == 1 and d.frame_cue == 'slowdown'


@pytest.mark.parametrize('field', ['following_distance', 'driver_monitor'])
def test_leave_custom_widgets_in_place(road, field):
  d = dock()
  road = replace(road, e2e_slowdown='Lead vehicle')
  road.customization['layouts']['large'][field]['x'] += 1
  step(d, road, rl.GREEN, 0)
  assert step(d, road, rl.GREEN, 1) == d.extension == 0


def test_priority_and_reduced_motion(road):
  d = dock()
  road.customization['reduceMotion'] = True
  plain, road = road, replace(road, e2e_slowdown='Lead vehicle')
  step(d, road, rl.GREEN, 0)
  assert step(d, road, rl.GREEN, .5) == d.extension == 1
  for state in (replace(road, quick_select_open=True), replace(road, horizon_layout=False),
                replace(road, alert=OnroadAlert(AlertSize.FULL, 'Take control', '', True))):
    assert step(d, state, rl.GREEN, 1) == d.extension == 0
  assert step(d, plain, rl.GREEN, 5) == d.extension == 0


def test_original_target_during_animation(road):
  events = []
  d = dock()
  inputs = OnroadInput(events.append)
  state = replace(road, e2e_slowdown='Lead vehicle')
  step(d, state, rl.GREEN, 0)
  step(d, state, rl.GREEN, .5)
  inputs.press(148, 920, state)
  assert 0 < step(d, state, rl.GREEN, .72) < 1
  inputs.release(148, 920, state)
  assert len(events) == 1
  inputs.press(148, 765, state)
  inputs.release(148, 765, state)
  assert len(events) == 1
