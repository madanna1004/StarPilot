"""Local Bolt EV patch (2026-12-11): earlier slowing behind a lead, where this car's braking runs out.

openpilot has no friction brake on this car, only regen. Measured 2026-12-11: about -2.6 m/s^2 on the flat but only
about -2.2 on a 6-9% downhill, while the planner always counts on 2.5. Two additions, both only ever slow the car more:

1. `planned_decel`: on a downhill the planner counts on less, so it keeps more room and starts earlier.
2. `brake_need`: when the lead is clearly braking, ask at once for the constant deceleration that stops behind the place
   where the lead would stop, instead of building up to it.
"""
import math

FLAT_DECEL = 2.5        # what the stock planner counts on (COMFORT_BRAKE)
SLOPE_LOSS = 7.5        # m/s^2 lost per unit of downhill slope (measured: ~0.45 at 6%)
SLOPE_FREE = 0.01       # the nose dips about this much under braking: not a slope
MIN_DECEL = 1.8
PITCH_TAU = 0.5
LEAD_BRAKE_ON, LEAD_BRAKE_OFF = 1.2, 0.6   # m/s^2 of lead braking that starts / ends the early request
CONFIRM_S = 0.2
STOP_GAP = 4.0          # m left behind the stopped lead (about what the planner leaves now)
REACTION_S = 0.4        # our own delay
NEED_MIN = 1.0          # gentler needs are left to the planner
NEED_MAX = 2.8
NEED_MARGIN = 1.1
ONSET_JERK = 4.0        # m/s^3: how fast the request may build
MAX_DISTANCE = 80.


class LeadGuard:
  def __init__(self, car_fingerprint: str, dt: float):
    self.enabled = str(car_fingerprint).startswith("CHEVROLET_BOLT_CC")
    self.dt = dt
    self.reset()

  def reset(self) -> None:
    self.pitch = None
    self.braking_s = 0.0
    self.active = False

  def planned_decel(self, orientation_ned) -> float | None:
    """The deceleration to count on, None on the flat or uphill."""
    if not self.enabled or len(orientation_ned) != 3 or not math.isfinite(orientation_ned[1]) or abs(orientation_ned[1]) > 0.35:
      self.pitch = None
      return None
    pitch = float(orientation_ned[1])
    self.pitch = pitch if self.pitch is None else self.pitch + (pitch - self.pitch) * self.dt / (PITCH_TAU + self.dt)
    slope = -math.sin(self.pitch) - SLOPE_FREE
    return max(FLAT_DECEL - SLOPE_LOSS * slope, MIN_DECEL) if slope > 0.005 else None

  def brake_need(self, lead, v_ego: float, a_prev: float) -> float:
    """Acceleration request (<= 0) for a lead that is braking; 0 when there is nothing to add."""
    values = (lead.dRel, lead.vLead, lead.aLeadK, v_ego) if lead.present else (math.nan,)
    if (not self.enabled or not all(math.isfinite(x) for x in values) or lead.modelProb < 0.7 or
        not 0. < lead.dRel < MAX_DISTANCE or v_ego < 3.):
      self.braking_s, self.active = 0.0, False
      return 0.0
    lead_brake = -float(lead.aLeadK)
    v_lead = max(float(lead.vLead), 0.0)
    if lead_brake > LEAD_BRAKE_ON:
      self.braking_s += self.dt
    elif lead_brake < LEAD_BRAKE_OFF and v_lead > 1.5:
      self.braking_s, self.active = 0.0, False
    self.active = self.active or self.braking_s >= CONFIRM_S
    if not self.active or v_ego <= v_lead:
      return 0.0
    lead_stop = v_lead ** 2 / (2. * min(max(lead_brake, LEAD_BRAKE_ON), 4.))
    room = float(lead.dRel) + lead_stop - STOP_GAP - REACTION_S * v_ego
    need = NEED_MARGIN * v_ego ** 2 / (2. * max(room, 1.))
    if need < NEED_MIN:
      return 0.0
    return max(-min(need, NEED_MAX), min(a_prev, 0.0) - ONSET_JERK * self.dt)
