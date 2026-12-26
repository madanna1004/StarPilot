"""Bolt EV diagnostics: LOGGING ONLY, never changes any control value.

Why does Force Stop skip a red light, and why does LeadTakeoff stay blocked after the lead departs?
Every entry point swallows all exceptions and is rate limited. Remove after the investigation.
"""
import math

try:
  from openpilot.common.swaglog import cloudlog
except Exception:  # pragma: no cover
  cloudlog = None

_last: dict[str, int] = {}
SERVICES = ('carState', 'carControl', 'controlsState', 'selfdriveState', 'radarState', 'modelV2')


def _due(key: str, now_ns: int, period_ns: int) -> bool:
  prev = _last.get(key)
  if prev is not None and 0 <= now_ns - prev < period_ns:
    return False
  _last[key] = now_ns
  return True


def _r(x, n=2):
  try:
    x = float(x)
  except (TypeError, ValueError):
    return None
  return round(x, n) if math.isfinite(x) else None


def _emit(name: str, fields: dict) -> None:
  if cloudlog is not None:
    cloudlog.event(name, **fields)


def fs_gate(sm, now_ns, now_boot_ns, *, enabled, takeoff, prefs_valid, current, traffic_mode, forcing):
  """Force Stop returned early (no plan) while the car is moving under openpilot longitudinal."""
  try:
    car, control = sm['carState'], sm['carControl']
    if not (control.longActive and car.vEgo > 2.0) or not _due('fs_gate', now_ns, 1_000_000_000):
      return
    model = sm['modelV2']
    _emit('bolt_diag_fs_gate', {
      'v': _r(car.vEgo), 'enabled': bool(enabled), 'takeoff': bool(takeoff), 'prefs_valid': bool(prefs_valid), 'current': bool(current),
      'can_ok': bool(car.canValid and not car.canTimeout), 'force_decel': bool(sm['controlsState'].forceDecel),
      'traffic_mode': None if traffic_mode is None else bool(traffic_mode), 'forcing': bool(forcing),
      'eof_age_ms': _r((now_boot_ns - model.timestampEof) / 1e6, 0)})
  except Exception:
    pass


def fs_step(sm, now_ns, *, frame, plan, light, light_context, horizon, perception, offset, enabled, curvature):
  """One Force Stop policy step while approaching something the model may stop for."""
  try:
    car = sm['carState']
    model = sm['modelV2']
    near = horizon is not None and horizon < 150.0
    interesting = (near or light_context or plan.forcing or model.action.shouldStop or
                   float(model.action.desiredAcceleration) < -0.5)
    if not (car.vEgo > 1.0 and interesting) or not _due('fs_step', now_ns, 500_000_000):
      return
    _emit('bolt_diag_fs', {
      'v': _r(car.vEgo), 'enabled': bool(enabled), 'offset_ft': offset, 'exp': bool(sm['selfdriveState'].experimentalMode),
      'horizon': _r(horizon, 1), 'perception': bool(perception), 'light_ctx': bool(light_context),
      'light_det': getattr(light, 'light_detected', None), 'model_det': getattr(light, 'model_detected', None),
      'light_filter': _r(getattr(getattr(light, 'light_filter', None), 'x', None), 3),
      'committed': getattr(light, 'committed', None),
      'm_stop': bool(model.action.shouldStop), 'm_acc': _r(model.action.desiredAcceleration),
      'lead': bool(frame.lead_present), 'lead_d': _r(frame.lead_distance_m, 1), 'lead_v': _r(frame.lead_speed_mps, 1),
      'tracking': bool(frame.tracking_lead), 'in_curve': bool(frame.driving_in_curve), 'road_curv': _r(curvature, 4),
      'blinker': bool(frame.blinker), 'steer': _r(frame.steering_angle_deg, 1), 'sign': bool(frame.sign),
      'gas': bool(frame.pedal_override), 'forcing': bool(plan.forcing), 'should_stop': bool(plan.should_stop),
      'ceiling': _r(getattr(plan, 'speed_ceiling_mps', None)), 'approach_m': _r(getattr(plan, 'approach_distance_m', None), 1)})
  except Exception:
    pass


def fs_error(sm, now_ns, exc):
  """Force Stop swallowed an exception and reset itself."""
  try:
    if _due('fs_err', now_ns, 2_000_000_000):
      _emit('bolt_diag_fs_error', {'error': type(exc).__name__, 'msg': str(exc)[:200], 'v': _r(sm['carState'].vEgo)})
  except Exception:
    pass


def takeoff(sm, now_ns, *, frame, raw_plan, plan, stop_in, stop_out, target, nudge, reset, fcw, allow_throttle,
            traffic_mode, solution, profile_eligible, takeoff_state):
  """At standstill under openpilot longitudinal: every LeadTakeoff input that can block a departure."""
  try:
    car, control = sm['carState'], sm['carControl']
    if not (control.longActive and car.standstill) or not _due('takeoff', now_ns, 500_000_000):
      return
    lead = sm['radarState'].leadOne
    model = sm['modelV2']
    model_ns = sm.logMonoTime['modelV2']
    stale = []
    for name in SERVICES:
      age = (now_ns - sm.logMonoTime[name]) / 1e6
      recv_age = (now_ns - int(sm.recv_time[name] * 1e9)) / 1e6
      if not (sm.valid[name] and sm.alive[name]) or not (0 <= age <= 150 and 0 <= recv_age <= 150):
        stale.append(f"{name}:{'ok' if sm.valid[name] and sm.alive[name] else 'invalid'}:{age:.0f}/{recv_age:.0f}")
    _emit('bolt_diag_takeoff', {
      'frame': frame is not None, 'eligible': getattr(frame, 'eligible', None), 'blocked': getattr(frame, 'blocked', None),
      'stale': stale, 'nudge': nudge is True, 'reset': bool(reset), 'fcw': bool(fcw), 'allow_throttle': bool(allow_throttle),
      'traffic_mode': None if traffic_mode is None else bool(traffic_mode), 'mpc_status': int(solution),
      'profile_eligible': bool(profile_eligible),
      'raw_light_obs': bool(raw_plan.takeoff_light_observed), 'raw_light': bool(raw_plan.takeoff_light),
      'raw_model_ns_ok': raw_plan.model_ns == model_ns, 'plan_replaced': plan is not raw_plan,
      'light_obs': bool(plan.takeoff_light_observed), 'light': bool(plan.takeoff_light), 'model_ns_ok': plan.model_ns == model_ns,
      'fs_forcing': bool(plan.forcing), 'fs_should_stop': bool(plan.should_stop),
      'sd_enabled': bool(sm['selfdriveState'].enabled), 'gas': bool(car.gasPressed), 'brake': bool(car.brakePressed),
      'lead': bool(lead.present), 'lead_d': _r(lead.dRel, 1), 'lead_v': _r(lead.vLead, 1), 'lead_a': _r(lead.aLeadK),
      'lead_p': _r(lead.modelProb), 'lead_y': _r(lead.yRel), 'm_stop': bool(model.action.shouldStop),
      'm_acc': _r(model.action.desiredAcceleration), 'stop_in': bool(stop_in), 'stop_out': bool(stop_out), 'target': _r(target),
      'lt_key': takeoff_state.key is not None, 'lt_release': takeoff_state.release_since is not None,
      'lt_hold': _r(takeoff_state.hold_floor)})
  except Exception:
    pass
