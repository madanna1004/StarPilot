"""Local Bolt EV patch (2026-12-23): stop closer behind a car that stands still.

The planner keeps 6 m to a standing car and the driving model about as much, and both brake less and less towards the
end, so the car came to rest 6-9 m behind it and the driver kept closing the gap by hand to 4-5 m. In the last meters
this lets the car roll on to TARGET_GAP instead: the braking may ease to what a steady stop there needs. Applied to nine
recorded stops the median gap goes from 6.5 to 5.4 m and the smallest stays 4.8 m.

It only ever eases braking that is already asked for. It never makes the car accelerate, never starts a standing car,
never touches the stop itself, and does nothing unless the car in front is certain, near and standing.
"""
import math

TARGET_GAP = 5.0        # m; the distance reads up to 1 m long, which still leaves 4 m
MAX_SPEED = 4.5         # m/s (16 km/h): the approach above this is left alone
MIN_SPEED = 0.3         # m/s: from here on the car is being stopped
STILL_ON, STILL_OFF = 0.6, 1.0   # m/s of lead speed that counts as standing
CONFIRM_S = 0.5
MIN_PROB = 0.9
MAX_DISTANCE = 20.0
MODEL_BEYOND = 1.0      # m past the driving model's own stopping point at most: someone may walk between the cars
HARD_BRAKING = -1.5     # m/s^2: a plan that brakes harder has a reason
REACTION_S = 0.3
SOFT_END = 1.25         # above 1 the braking fades towards the end instead of ending in a jolt
MAX_EASE = 0.6          # m/s^2 at most taken off the plan
EASE_RATE = 1.5         # m/s^3, building up
RETURN_RATE = 2.0       # m/s^3, back to the plan at the end of the room
DISTANCE_TAU = 0.4


class StopGap:
  def __init__(self, car_fingerprint: str, dt: float):
    self.enabled = str(car_fingerprint).startswith("CHEVROLET_BOLT_CC")
    self.dt = dt
    self.reset()

  def reset(self) -> None:
    self.still_s = 0.0
    self.distance = None
    self.ease = 0.0

  def _standing_lead(self, lead, v_ego: float) -> float | None:
    """The distance to a lead that has stood still long enough: the shorter of now and the smoothed one."""
    d, v = (float(lead.dRel), abs(float(lead.vLead))) if lead.present and lead.modelProb >= MIN_PROB else (math.nan, math.nan)
    if not 0. < d < MAX_DISTANCE or not v <= (STILL_OFF if self.still_s >= CONFIRM_S else STILL_ON):  # also when not a number
      self.reset()
      return None
    rolled = d if self.distance is None else self.distance - v_ego * self.dt
    self.distance = rolled + (d - rolled) * self.dt / (DISTANCE_TAU + self.dt)
    self.still_s = min(self.still_s + self.dt, CONFIRM_S)
    return min(d, self.distance) if self.still_s >= CONFIRM_S - 1e-6 else None

  def step(self, *, active: bool, v_ego: float, plan: float, leads, model_end: float, limit: float = math.inf) -> float:
    """The acceleration to publish: `plan`, or gentler braking. `limit`: what everything but the lead asks for."""
    distance = self._standing_lead(leads[0], v_ego) if self.enabled else None
    if distance is None:
      self.ease = 0.0
      return plan
    others = [float(lead.dRel) for lead in leads[1:] if lead.present]
    room = min([distance, *others]) - TARGET_GAP
    room = min(room, model_end + MODEL_BEYOND) - REACTION_S * v_ego
    if (not active or not math.isfinite(room + model_end) or math.isnan(limit) or
        not MIN_SPEED <= v_ego <= MAX_SPEED or not HARD_BRAKING < plan < 0.0):
      self.ease = 0.0
      return plan
    gentle = -SOFT_END * v_ego ** 2 / (2. * room) if room > 0.05 else -math.inf
    ease = min(max(gentle - plan, self.ease - RETURN_RATE * self.dt, 0.0), MAX_EASE, self.ease + EASE_RATE * self.dt)
    self.ease = max(min(plan + ease, limit, 0.0) - plan, 0.0)
    return plan + self.ease
