"""Local Bolt EV patch (2026-12-17): no launch from a stop without a lead until the driver confirms.

12-17 15:17 drive: stopped at a red light with no lead, the driving model took the pedestrian signal turning green
for a go and launched the car into the crosswalk while the vehicle light was still red. The user chose: after a stop
with no lead in front, the car stays stopped until the driver taps the gas or presses RES (accelCruise). StarPilot's
Green Light chime (GreenLightAlert, on) already tells the driver when the model thinks it may go.

A lead close in front, or pulling away within 60 m, keeps the stock behaviour (follow it when it leaves). This only ever holds the car.
`navi_green` is the hook for a navigation traffic-light source: True confirms (green for us), False holds even a
model go, None means no data (the confirmation rule applies). Nothing feeds it yet.
"""
from dataclasses import dataclass

STOP_SPEED = 0.25       # m/s: at or below this the car counts as stopped
ARM_AFTER_S = 1.0       # stopped this long with no close lead before a launch needs a confirmation
MOVING_SPEED = 1.5      # m/s: once the car moves this fast (driver or confirmed launch) the hold is over
LEAD_CLOSE_M = 30.0     # a lead this close in front is followed as before
LEAD_PROB = 0.5
LEAD_LEAVING_M = 60.0   # a lead pulling away (vLead above LEAD_LEAVING_SPEED) is still followed this far out
LEAD_LEAVING_SPEED = 1.0
HOLD_ACCEL = -0.3       # m/s^2 published while holding (the stop state keeps the car still)


@dataclass
class LaunchStep:
  hold: bool
  armed: bool
  confirmed: bool


class LaunchConfirm:
  def __init__(self, car_fingerprint: str, dt: float):
    self.enabled = str(car_fingerprint).startswith("CHEVROLET_BOLT_CC")
    self.dt = dt
    self.reset()

  def reset(self) -> None:
    self.stopped_s = 0.0
    self.armed = False
    self.navi_confirmed = False
    self.confirmed = False

  @staticmethod
  def lead_close(lead) -> bool:
    try:
      if not bool(lead.present) or float(lead.modelProb) < LEAD_PROB:
        return False
      d = float(lead.dRel)
      return 0. < d < LEAD_CLOSE_M or (0. < d < LEAD_LEAVING_M and float(lead.vLead) > LEAD_LEAVING_SPEED)
    except (AttributeError, TypeError, ValueError):
      return False

  @staticmethod
  def confirm_pressed(car_state) -> bool:
    if getattr(car_state, "gasPressed", False):
      return True
    for b in getattr(car_state, "buttonEvents", []) or []:
      if str(getattr(b, "type", "")) == "accelCruise" and getattr(b, "pressed", False):
        return True
    return False

  def step(self, *, engaged: bool, v_ego: float, lead, car_state, navi_green: bool | None = None) -> LaunchStep:
    if not self.enabled or not engaged:
      self.reset()
      return LaunchStep(False, False, False)
    if v_ego > MOVING_SPEED:
      self.reset()
      return LaunchStep(False, False, False)
    if v_ego <= STOP_SPEED:
      self.stopped_s += self.dt
    close = self.lead_close(lead)
    if close and not self.armed:
      self.stopped_s = 0.0 if v_ego > STOP_SPEED else self.stopped_s
      return LaunchStep(False, False, False)
    if not self.armed and self.stopped_s >= ARM_AFTER_S and not close:
      self.armed = True
    if self.armed and self.confirm_pressed(car_state):
      self.confirmed = True  # the driver: always wins, also over a red light from the navi
    if self.armed:
      # the navi (navi_signal.py): green confirms, red takes back only its own confirmation, unknown keeps it
      self.navi_confirmed = True if navi_green is True else False if navi_green is False else self.navi_confirmed
    confirmed = self.confirmed or self.navi_confirmed
    hold = self.armed and not confirmed
    return LaunchStep(hold, self.armed, confirmed)
