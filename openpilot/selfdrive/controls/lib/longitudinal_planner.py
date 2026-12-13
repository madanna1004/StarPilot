#!/usr/bin/env python3
import math
import time
from collections.abc import Callable
from dataclasses import replace
import numpy as np

import openpilot.cereal.messaging as messaging
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX
from openpilot.starpilot.longitudinal.lead_takeoff_preferences import MAX_ACCEL as TAKEOFF_ACCEL_MAX
# Local Bolt patch (2026-12-07): Faster Takeoffs keeps its early departure from a stop, but never
# raises the acceleration ceiling above the normal limits (1.6 m/s^2 from standstill).
TAKEOFF_ACCEL_MAX = ACCEL_MAX
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.starpilot.longitudinal.encouragement import Encouragement
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import (LongitudinalMpc, LongitudinalPlanSource, get_T_FOLLOW, get_jerk_factor,
                                                                                      qualified_model_leads, ModelLeadHistory, should_trigger_planner_fcw)
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N, get_accel_from_plan, should_stop
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.navi_camera import nda_camera_approach, nda_camera_brake, nda_camera_margin, NDA_CAM_ONSET_JERK
from openpilot.selfdrive.carrot_camera import CameraSlowdown, CarrotCamera
from openpilot.selfdrive.lead_guard import LeadGuard
from openpilot.starpilot.longitudinal import bolt_diag  # BOLT_DIAG: logging only
from openpilot.starpilot.navigation.intent import NAVIGATION_BRAKE_MAGNITUDE, cruise_ceiling as navigation_ceiling
NAVIGATION_SPEED_CONTROL = False  # local: navigation is display only on this car
from openpilot.starpilot.car.tesla.preap_adaptive import startup_owner as preap_adaptive_owner
from openpilot.starpilot.longitudinal.vehicle_policy import forecast_should_stop, planner_cost_owner, far_follow_owner
from openpilot.starpilot.longitudinal.cruise_ceiling import CruiseCeiling, CurveCeiling, select_cruise_ceiling, select_curve_ceiling
from openpilot.starpilot.longitudinal.profile_runtime import (AppliedProfile, ProfileSmoother, ProfileTuning, SelectedProfileTuning,
                                                             TRAFFIC_CRUISE_BRAKE_MAGNITUDE)
from openpilot.starpilot.longitudinal.slc_coast import braking_lead_relevant
from openpilot.starpilot.longitudinal.throttle_gate import ModelThrottleGate
from openpilot.starpilot.longitudinal.ioniq6_start import eligible as ioniq6_long_eligible
from openpilot.starpilot.longitudinal.lane_change_gap import LaneChangeGap, project as project_lane_gap
from openpilot.starpilot.longitudinal.experimental_release import ConditionalHandoff, ExperimentalRelease, project as project_release
from openpilot.starpilot.longitudinal.force_stop import StopPlan
from openpilot.starpilot.longitudinal.force_stop_braking import distance_target, eligible as distance_braking_eligible
from openpilot.starpilot.longitudinal.follow_jerk import FollowJerk
from openpilot.starpilot.longitudinal.highlander_cruise import owner_for as highlander_cruise_owner
from openpilot.starpilot.longitudinal.lead_takeoff import LeadTakeoff, project as project_takeoff
from openpilot.starpilot.longitudinal.lead_behavior import adjust as adjust_lead_behavior
from openpilot.starpilot.longitudinal.hkg_vision_stop import owner_for as vision_stop_owner
from openpilot.starpilot.car.ford.stopped_lead import owner_for as ford_stop_owner
from openpilot.starpilot.car.volkswagen.stopped_lead import owner_for as vw_stop_owner
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import STOP_DISTANCE
from openpilot.starpilot.longitudinal.lead_approach import LeadApproach, LeadApproachKey, project as project_approach
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy

A_CRUISE_MAX_VALS = [1.6, 1.2, 0.8, 0.6]
A_CRUISE_MAX_BP = [0., 10.0, 25., 40.]
J_CRUISE_VALS = [1.6, 1.2, 0.8, 0.6]
A_CRUISE_MIN = -0.5
CRUISE_ACCEL_RESPONSE_TIME = 2.0
SLC_BRAKE_ONSET_JERK = 0.15  # m/s^3: how fast braking may build after an SLC overshoot
SLC_BRAKE_ONSET_ACCEL = -0.3  # m/s^2: past this the brakes are engaged and normal jerk resumes
CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]
MIN_ALLOW_THROTTLE_SPEED = 2.5
NATIVE_ALLOW_THROTTLE_PROBABILITY = 0.4
NATIVE_PLAN_INPUTS = ('carControl', 'carState', 'controlsState', 'vehicleParameters',
                      'radarState', 'modelV2', 'selfdriveState')
NDA_PLAN_INPUT = 'naviData'  # optional input: present only while the NDA navi sender is running

# Lookup table for turns
_A_TOTAL_MAX_V = [1.7, 3.2]
_A_TOTAL_MAX_BP = [20., 40.]
_TAKEOFF_TOTAL_BP = [0., 5., 10., 20., 40.]
_TAKEOFF_TOTAL_MAX = [1.7, 1.7, 1.7, 1.7, 3.2]  # local: same as _A_TOTAL_MAX_V (stock 3.5 below 10 m/s)

# Local Bolt patch (2026-12-08): the pedal overshoots aTarget by ~0.3-0.5 m/s^2 at 5-25 km/h, so cap the
# final planned acceleration at low speed for every source (cruise, lead, e2e). Braking is untouched.
LAUNCH_ACCEL_CAP_BP = [0., 5., 10.]
LAUNCH_ACCEL_CAP_V = [1.3, 1.3, 2.0]

def launch_accel_cap(v_ego):
  return float(np.interp(v_ego, LAUNCH_ACCEL_CAP_BP, LAUNCH_ACCEL_CAP_V))

# Local Bolt patch (2026-12-09): no speeding up through a turn. On two right turns the lead was lost and
# openpilot accelerated (aT 1.1-1.3, up to 23 km/h) with the blinker on and the wheel at 80-160 deg.
# Wheel >= 45 deg -> 0.5 at <=10 km/h, 0 at >=20 km/h, blended in from 20 deg. Acceleration only; braking is untouched.
# The blinker-only rule (0.5 below 30 km/h) was removed the same evening: it slowed stop-and-go creeping with a
# blinker on. `blinker` is kept in the signature but ignored.
TURN_ANGLE_BP = [20., 45.]
TURN_SPEED_BP = [10. / 3.6, 20. / 3.6]
TURN_SPEED_ACCEL_V = [0.5, 0.0]

def turn_accel_cap(v_ego, steer_angle_deg, blinker, normal_cap):
  cap = normal_cap
  angle = abs(steer_angle_deg)
  if math.isfinite(angle) and angle > TURN_ANGLE_BP[0]:
    turn_cap = float(np.interp(v_ego, TURN_SPEED_BP, TURN_SPEED_ACCEL_V))
    cap = min(cap, float(np.interp(angle, TURN_ANGLE_BP, [normal_cap, turn_cap])))
  return min(normal_cap, max(cap, 0.0))

def get_max_accel(v_ego, faster_takeoffs=False):
  max_accel = np.interp(v_ego, A_CRUISE_MAX_BP, A_CRUISE_MAX_VALS)
  return max_accel  # local: stock raised this to 3.5 below 5 m/s with faster_takeoffs

def get_coast_accel(pitch):
  return np.sin(pitch) * -5.65 - 0.3  # fitted from data using xx/projects/allow_throttle/compute_coast_accel.py

def get_cruise_accel(e2e, v_cruise, v_ego, a_cruise_prev, angle_steers, CP, dt, accel_coast, allow_throttle,
                     profile: AppliedProfile | None = None,
                     base_brake_floor: float = A_CRUISE_MIN, selected_acceleration_max: float | None = None, faster_takeoffs: bool = False,
                     *, a_target_prev: float | None = None, ease_slc_braking: bool = False):
  ceiling = TAKEOFF_ACCEL_MAX if faster_takeoffs else ACCEL_MAX
  max_accel = ceiling if e2e else get_max_accel(v_ego, faster_takeoffs)
  if selected_acceleration_max is not None and not e2e:
    max_accel = selected_acceleration_max
  if profile is not None:
    max_accel = min(max_accel, profile.acceleration_max, ceiling)

  if selected_acceleration_max is not None:
    max_accel = min(max_accel, selected_acceleration_max, ceiling)

  if not e2e:
    a_total_max = np.interp(v_ego, _TAKEOFF_TOTAL_BP, _TAKEOFF_TOTAL_MAX) if faster_takeoffs else np.interp(v_ego, _A_TOTAL_MAX_BP, _A_TOTAL_MAX_V)
    a_y = v_ego ** 2 * angle_steers * CV.DEG_TO_RAD / (CP.steerRatio * CP.wheelbase)
    a_x_allowed = math.sqrt(max(a_total_max ** 2 - a_y ** 2, 0.))
    max_accel = min(max_accel, a_x_allowed)
    if not allow_throttle:
      clipped_accel_coast = max(accel_coast, ACCEL_MIN)
      coast_limit = np.interp(v_ego, [MIN_ALLOW_THROTTLE_SPEED, MIN_ALLOW_THROTTLE_SPEED*2], [max_accel, clipped_accel_coast])
      max_accel = min(max_accel, coast_limit)

  cruise_min = max(ACCEL_MIN, -profile.cruise_brake_magnitude) if profile is not None else max(ACCEL_MIN, base_brake_floor)
  speed_error = v_cruise - v_ego
  # Local Bolt patch (2026-12-07): soften the approach to the set speed with Faster Takeoffs too
  # (stock skipped this when faster_takeoffs, at every speed).
  if not e2e and v_ego >= MIN_ALLOW_THROTTLE_SPEED and speed_error > 0.:
    speed_error /= CRUISE_ACCEL_RESPONSE_TIME
  elif ease_slc_braking and speed_error < 0.:
    speed_error /= CRUISE_ACCEL_RESPONSE_TIME  # correct an SLC overshoot as gradually as an approach
  target_accel = np.clip(speed_error, cruise_min, max_accel)
  j_cruise = np.interp(v_ego, A_CRUISE_MAX_BP, J_CRUISE_VALS)
  decel_start = a_cruise_prev if a_target_prev is None else min(a_cruise_prev, a_target_prev)
  lower = decel_start - j_cruise * dt
  if ease_slc_braking and decel_start > SLC_BRAKE_ONSET_ACCEL:
    # Ease braking in from zero so friction brakes engage without a jolt; lifting off the throttle keeps normal jerk.
    lower = max(lower, min(decel_start, 0.) - SLC_BRAKE_ONSET_JERK * dt)
  target_accel = float(np.clip(target_accel, lower, a_cruise_prev + j_cruise * dt))

  return target_accel


class LongitudinalPlanner:
  def __init__(self, CP, init_v=0.0, init_a=0.0, dt=DT_MDL, clock_ns: Callable[[], int] = time.monotonic_ns, *,
               developer_tuning=None):
    self.CP = CP
    tuning = developer_tuning or {}
    self.action_delay_override = tuning.get("delay")
    self.stop_speed = tuning.get("stop_speed", .3)
    self.max_accel_override = tuning.get("max_accel")
    self.mpc = LongitudinalMpc(dt=dt)
    self.model_lead_history = ModelLeadHistory()
    self.fcw = False
    self.dt = dt
    self.clock_ns = clock_ns
    self.allow_throttle = True
    self.accel_boost = AccelBoost()
    self.encouragement = Encouragement()
    self.plan_drive_id = 0
    self.throttle_gate = ModelThrottleGate()
    self.ioniq6_throttle_gate_enabled = ioniq6_long_eligible(CP)
    self.force_stop_distance_braking = distance_braking_eligible(CP)
    self.lane_change_gap = LaneChangeGap()
    self.experimental_release = ExperimentalRelease()
    self.lead_approach = LeadApproach(dt, CP.longitudinalActuatorDelay)

    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, self.dt)
    self.a_cruise = init_a
    self.output_a_target = init_a
    self.output_should_stop = False

    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)
    self.last_cruise_ceiling_status = "absent"
    self.last_nda_limit_kph = 0.0
    self.nda_cam_key = None  # (limit_mps) of the camera being approached
    self.nda_cam_margin = 0.0
    self.nda_cam_log_frame = 0
    self.carrot_camera = CarrotCamera()
    self.carrot_slowdown = CameraSlowdown()
    self.carrot_cam_log_frame = 0
    self.lead_guard = LeadGuard(CP.carFingerprint, dt)
    self.lead_guard_log_frame = 0
    self.last_curve_ceiling_status = "absent"
    self.last_curve_ceiling_applied = False
    self.profile_smoother = ProfileSmoother()
    self.last_profile: AppliedProfile | None = None
    self.force_stop_plan = StopPlan()
    from openpilot.starpilot.audio.departure_alert import DepartureNotifications
    self.departure_notifications = DepartureNotifications()
    self.follow_jerk = FollowJerk(CP)
    self.vehicle_cost_owner = planner_cost_owner(CP)
    self.lead_takeoff = LeadTakeoff()
    self.button_cruise = highlander_cruise_owner(CP, dt)
    self.vehicle_far_follow = far_follow_owner(CP, dt)
    self.vision_stop_buffer = vision_stop_owner(CP)
    self.ford_stop_approach = ford_stop_owner(CP, STOP_DISTANCE - .5) or vw_stop_owner(CP, STOP_DISTANCE - .5)
    self.preap_adaptive = preap_adaptive_owner(CP)

  def update(self, sm, *, cruise_ceiling: CruiseCeiling | None = None,
             profile_tuning: ProfileTuning | None = None, curve_ceiling: CurveCeiling | None = None,
             curve_provider: Callable[[float | None], CurveCeiling | None] | None = None,
             traffic_mode: bool | None = False, lane_change_policy: LaneChangePolicy | None = None,
             global_braking_response: str | None = None, selected_profiles: SelectedProfileTuning | None = None,
             conditional_handoff: ConditionalHandoff | None = None,
             lead_approach_key: LeadApproachKey | None = None,
             force_stop_provider: Callable[[float], StopPlan] | None = None,
             faster_lead_takeoff: bool = False, takeoff_drive_id: int = 0,
             now_ns: int | None = None, drive_id: int = 0, wheel_coast=None, experimental_speed_nudge: bool = True,
             nda_limit_kph: float | None = None):
    if curve_ceiling is not None and curve_provider is not None:
      raise ValueError('choose explicit Curve ceiling or same-cycle provider')
    if self.plan_drive_id != drive_id:
      self.model_lead_history.clear()
    self.plan_drive_id = drive_id
    faster_takeoffs = bool(faster_lead_takeoff)
    accel_ceiling = TAKEOFF_ACCEL_MAX if faster_takeoffs else ACCEL_MAX
    if self.max_accel_override is not None:
      accel_ceiling = min(accel_ceiling, self.max_accel_override)
    sample_now_ns = self.clock_ns() if now_ns is None else now_ns
    if len(sm['carControl'].orientationNED) == 3:
      accel_coast = get_coast_accel(sm['carControl'].orientationNED[1])
    else:
      accel_coast = ACCEL_MAX

    v_ego = sm['carState'].vEgo
    v_cruise_kph = min(sm['carState'].vCruise, V_CRUISE_MAX)
    v_cruise = v_cruise_kph * CV.KPH_TO_MS
    ceiling = select_cruise_ceiling(
      cruise_ceiling, driver_v_cruise_kph=sm['carState'].vCruise, driver_cruise_mps=v_cruise,
      system_long_available=self.CP.openpilotLongitudinalControl,
      long_control_active=sm['controlsState'].longControlState != LongCtrlState.off,
      selfdrive_enabled=sm['selfdriveState'].enabled, force_decel=sm['controlsState'].forceDecel,
    )
    self.last_cruise_ceiling_status = ceiling.status
    if ceiling.effective_mps is not None:
      v_cruise = ceiling.effective_mps
    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off
    profile_eligible = (self.CP.openpilotLongitudinalControl and
                        sm['selfdriveState'].enabled and not long_control_off and sm['carControl'].longActive)
    if profile_eligible:
      self.last_profile = self.profile_smoother.sample(profile_tuning, sm['selfdriveState'].personality, self.dt,
                                                       traffic_mode=traffic_mode)
    else:
      self.profile_smoother.applied = None
      self.last_profile = None

    # Reset current state when not engaged, or user is controlling the speed
    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['selfdriveState'].enabled
    # PCM cruise speed may be updated a few cycles later, check if initialized
    v_cruise_initialized = sm['carState'].vCruise != V_CRUISE_UNSET
    reset_state = reset_state or not v_cruise_initialized

    throttle_probs = sm['modelV2'].meta.disengagePredictions.gasPressProbs
    throttle_prob = throttle_probs[1] if len(throttle_probs) > 1 else 1.0
    if self.ioniq6_throttle_gate_enabled and sm['carControl'].longActive and not reset_state:
      model_ns = getattr(sm, 'logMonoTime', {}).get('modelV2', 0)
      self.allow_throttle = self.throttle_gate.step(throttle_prob if len(throttle_probs) > 1 else float('nan'),
                                                    v_ego, low_speed_mps=MIN_ALLOW_THROTTLE_SPEED, model_ns=model_ns,
                                                    now_ns=sample_now_ns,
                                                    model_valid=(getattr(sm, 'valid', {}).get('modelV2', False) is True and
                                                                 getattr(sm, 'alive', {}).get('modelV2', False) is True))
    else:
      self.throttle_gate.reset()
      self.allow_throttle = throttle_prob > NATIVE_ALLOW_THROTTLE_PROBABILITY or v_ego <= MIN_ALLOW_THROTTLE_SPEED

    steer_angle_without_offset = sm['carState'].steeringAngleDeg - sm['vehicleParameters'].angleOffsetDeg

    if reset_state:
      self.v_desired_filter.x = v_ego
      self.output_a_target = np.clip(sm['carState'].aEgo, ACCEL_MIN, ACCEL_MAX)
      self.a_cruise = self.output_a_target

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))

    # No change cost when user is controlling the speed, or when standstill
    prev_accel_constraint = not (reset_state or sm['carState'].standstill)

    if self.CP.openpilotLongitudinalControl:
      self.mpc.set_cur_state(self.v_desired_filter.x, self.output_a_target)
    else:
      self.mpc.set_cur_state(v_ego, sm['carState'].aEgo)
    base_follow = self.last_profile.follow_seconds if self.last_profile is not None else get_T_FOLLOW(sm['selfdriveState'].personality)
    approach_follow = self.lead_approach.step(
      lead_approach_key, project_approach(sm, self.CP, sample_now_ns, lead_approach_key) if lead_approach_key is not None else None,
      base_follow, blocked=reset_state)
    gap_follow = self.lane_change_gap.step(
      lane_change_policy, project_lane_gap(sm, sample_now_ns) if lane_change_policy is not None else None,
      base_follow=base_follow, long_active=bool(self.CP.openpilotLongitudinalControl and sm['carControl'].longActive and
                                                not reset_state and sm['selfdriveState'].enabled and approach_follow is None))
    follow = approach_follow if approach_follow is not None else gap_follow
    selected_follow = follow if follow is not None else base_follow
    self.force_stop_plan = force_stop_provider(selected_follow) if force_stop_provider is not None else StopPlan()
    _diag_raw_stop_plan = self.force_stop_plan  # BOLT_DIAG
    if (reset_state or not profile_eligible or self.force_stop_plan.model_ns != getattr(sm, 'logMonoTime', {}).get('modelV2') or
        sm['carState'].gasPressed or sm['carState'].brakePressed or sm['controlsState'].forceDecel):
      self.force_stop_plan = StopPlan()
    if self.force_stop_plan.speed_ceiling_mps is not None:
      v_cruise = min(v_cruise, self.force_stop_plan.speed_ceiling_mps)
    follow_scale = self.follow_jerk.sample(sm, self.CP, sample_now_ns, selected_follow, self.force_stop_plan,
                                           active=profile_eligible and not reset_state, drive_id=drive_id)
    accelerating = sm['carState'].aEgo >= 0
    weights = None
    if self.vehicle_cost_owner is not None:
      # Current mode arbitration is retained; do not recreate old one-cycle delay.
      weights = self.vehicle_cost_owner.sample(
        sm, sample_now_ns, active=profile_eligible and not reset_state, drive_id=drive_id,
        mode='blended' if sm['selfdriveState'].experimentalMode else 'acc',
        acceleration_factor=(self.last_profile.acceleration_jerk if accelerating else self.last_profile.deceleration_jerk)
        if self.last_profile is not None else get_jerk_factor(sm['selfdriveState'].personality),
        speed_factor=(self.last_profile.speed_jerk if accelerating else self.last_profile.speed_decrease_jerk)
        if self.last_profile is not None else get_jerk_factor(sm['selfdriveState'].personality),
        danger_factor=self.last_profile.danger_jerk if self.last_profile is not None else get_jerk_factor(sm['selfdriveState'].personality),
        stop_plan=self.force_stop_plan, follow_scale=follow_scale, prev_accel_constraint=prev_accel_constraint)
    if weights is not None:
      self.mpc.set_cost_weights(weights.stage, weights.constraints)
    else:
      self.mpc.set_weights(prev_accel_constraint, personality=sm['selfdriveState'].personality,
                           acceleration_jerk=(self.last_profile.acceleration_jerk if accelerating else self.last_profile.deceleration_jerk)
                           if self.last_profile is not None else None,
                           speed_jerk=(self.last_profile.speed_jerk if accelerating else self.last_profile.speed_decrease_jerk)
                           if self.last_profile is not None else None,
                           danger_jerk=self.last_profile.danger_jerk if self.last_profile is not None else None,
                           stop_jerk_scale=self.force_stop_plan.jerk_scale, acceleration_change_scale=follow_scale)
    selected_acceleration = selected_profiles.acceleration_max if profile_eligible and selected_profiles is not None else None
    acceleration_cap = self.last_profile.acceleration_max if self.last_profile is not None else None
    if selected_acceleration is not None:
      acceleration_cap = selected_acceleration
    preap_acceleration_cap = None
    if self.preap_adaptive is not None:
      preap_acceleration_cap = self.preap_adaptive.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, upper=accel_ceiling if acceleration_cap is None else min(accel_ceiling, acceleration_cap),
        follow_seconds=selected_follow, active=profile_eligible and not reset_state)
      if preap_acceleration_cap is not None:
        acceleration_cap = preap_acceleration_cap
    planned_decel, guard_accel = None, 0.0
    try:
      planned_decel = self.lead_guard.planned_decel(sm['carControl'].orientationNED)
      if profile_eligible and not reset_state:
        guard_accel = self.lead_guard.brake_need(sm['radarState'].leadOne, v_ego, self.output_a_target)
    except Exception:
      planned_decel, guard_accel = None, 0.0
    self.mpc.update(sm['radarState'], personality=sm['selfdriveState'].personality,
                    follow_seconds=follow if follow is not None else
                    (self.last_profile.follow_seconds if self.last_profile is not None else None),
                    acceleration_max=acceleration_cap, faster_takeoffs=faster_takeoffs,
                    extra_stopped_gap_m=(selected_profiles.extra_stopped_gap_m if profile_eligible and selected_profiles is not None else 0.0),
                    stop_line_m=self.force_stop_plan.obstacle_m, modelV2=qualified_model_leads(sm, sample_now_ns, self.model_lead_history),
                    planned_decel=planned_decel)

    # MPC has selected the actual follow time for this model cycle. Its solve
    # does not use the Curve cruise cap, so a provider may now evaluate the
    # filtered lead condition without reading a stale saved preference.
    if curve_provider is not None:
      try:
        selected_follow = float(self.mpc.params[0, 4])
        if not math.isfinite(selected_follow) or not 0.5 <= selected_follow <= 3.0:
          selected_follow = None
      except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
        selected_follow = None
      curve_ceiling = curve_provider(selected_follow)
    curve = select_curve_ceiling(
      curve_ceiling, model_ns=getattr(sm, 'logMonoTime', {}).get('modelV2', 0),
      driver_v_cruise_kph=sm['carState'].vCruise, effective_cruise_mps=v_cruise,
      system_long_available=self.CP.openpilotLongitudinalControl,
      long_control_active=sm['controlsState'].longControlState != LongCtrlState.off,
      car_long_active=sm['carControl'].longActive, selfdrive_enabled=sm['selfdriveState'].enabled,
      force_decel=sm['controlsState'].forceDecel, driver_override=sm['carState'].gasPressed or sm['carState'].brakePressed,
    )
    self.last_curve_ceiling_status = curve.status
    self.last_curve_ceiling_applied = False
    if curve.effective_mps is not None:
      v_cruise = curve.effective_mps
    # Display-only navigation (local change): route guidance never lowers the cruise speed.
    navigation_target = (navigation_ceiling(sm, self.CP, sample_now_ns, v_cruise)
                         if profile_eligible and NAVIGATION_SPEED_CONTROL else None)
    if navigation_target is not None:
      v_cruise = min(v_cruise, navigation_target)
    self.last_nda_limit_kph = nda_limit_kph if nda_limit_kph is not None else 0.0
    if profile_eligible and nda_limit_kph is not None and nda_limit_kph > 0.0:
      v_cruise = min(v_cruise, nda_limit_kph * CV.KPH_TO_MS)
    # Local Bolt patch (2026-12-09): distance-based braking so the camera limit is reached before the camera.
    nda_cam = None
    if nda_limit_kph is not None and nda_limit_kph > 0.0:
      try:
        nda_age_s = (sample_now_ns - int(getattr(sm, 'logMonoTime', {}).get(NDA_PLAN_INPUT, sample_now_ns))) / 1e9
        nda_cam = nda_camera_approach(sm[NDA_PLAN_INPUT], nda_age_s, v_ego)
      except (KeyError, AttributeError, TypeError, ValueError):
        nda_cam = None
    if nda_cam is None:
      self.nda_cam_key = None
    elif self.nda_cam_key != round(nda_cam[0], 2):
      self.nda_cam_key = round(nda_cam[0], 2)
      self.nda_cam_margin = nda_camera_margin(v_ego * CV.MS_TO_KPH)
    nda_cam_accel = 0.0
    if nda_cam is not None and profile_eligible and not reset_state:
      nda_cam_accel = nda_camera_brake(v_ego, nda_cam[0], nda_cam[2], self.nda_cam_margin)
    # Local Bolt patch (2026-12-10): CarrotNavi speed cameras while NDA reports none. Only ever lowers the speed.
    carrot_cam, carrot_cam_accel = None, 0.0
    try:
      carrot_cam = self.carrot_camera.update(sample_now_ns / 1e9, v_ego)
      usable = profile_eligible and not reset_state and not (nda_limit_kph is not None and nda_limit_kph > 0.0)
      carrot_cap, carrot_cam_accel = self.carrot_slowdown.step(carrot_cam if usable else None, v_ego)
      if carrot_cap is not None:
        v_cruise = min(v_cruise, carrot_cap)
    except Exception:
      carrot_cam, carrot_cam_accel = None, 0.0
    coast_plan = None
    if wheel_coast is not None:
      owner, wheel_params = wheel_coast
      pulse_lead = any(lead.present and (v_ego - lead.vLead > 0.5 or lead.aLeadK < -0.4 or
                                        lead.dRel < max(18.0, 2.0 * v_ego))
                       for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))
      coast_plan = owner.sample(wheel_params, self.CP, sm, now_ns=sample_now_ns, target_mps=v_cruise,
        lead_relevant=bool(pulse_lead), stop_context=bool(sm['carState'].standstill or sm['controlsState'].forceDecel or
        self.force_stop_plan.forcing or sm['modelV2'].action.shouldStop or not self.allow_throttle))
      if coast_plan.speed_ceiling_mps is not None:
        v_cruise = min(v_cruise, coast_plan.speed_ceiling_mps)
    if sm['controlsState'].forceDecel or coast_plan is not None and coast_plan.force_decel:
      v_cruise = 0.0

    self.v_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.a_solution)
    self.j_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC[:-1], self.mpc.j_solution)

    # TODO counter is only needed because radar is glitchy, remove once radar is gone
    self.fcw = self.mpc.crash_cnt > 2 and not sm['carState'].standstill
    if self.CP.carFingerprint in ('SUBARU_CROSSTREK_2025', 'SUBARU_IMPREZA_2025'):
      self.fcw = self.fcw and should_trigger_planner_fcw(sm['radarState'].leadOne, float(v_ego))
    if self.fcw:
      cloudlog.info("FCW triggered")

    # Save starting point for next iteration
    a_prev = self.output_a_target

    action_delay = self.CP.longitudinalActuatorDelay if self.action_delay_override is None else self.action_delay_override
    action_t = action_delay + DT_MDL
    output_a_target_mpc = get_accel_from_plan(self.v_desired_trajectory, self.a_desired_trajectory, CONTROL_N_T_IDX,
                                              action_t=action_t)
    output_should_stop_mpc = forecast_should_stop(
      self.CP, self.v_desired_trajectory, CONTROL_N_T_IDX, action_t,
      fallback=should_stop(v_ego, output_a_target_mpc, self.stop_speed))
    output_a_target_e2e = sm['modelV2'].action.desiredAcceleration
    output_should_stop_e2e = sm['modelV2'].action.shouldStop
    if (self.force_stop_plan.resume_override and not self.force_stop_plan.forcing and
        not self.force_stop_plan.should_stop and not reset_state and not self.fcw and self.allow_throttle and
        abs(v_ego) < 2.0 and v_cruise > 0.3 and self.mpc.solution_status == 0 and
        not any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))):
      output_a_target_e2e = max(output_a_target_e2e, 0.2)
      output_should_stop_e2e = False

    relevant_lead = any(braking_lead_relevant(lead, v_ego) for lead in
                        (sm['radarState'].leadOne, sm['radarState'].leadTwo))
    global_magnitude = ({'standard': 1.2, 'eco': 0.6, 'sport': 2.4}.get(global_braking_response)
                        if type(global_braking_response) is str else None)
    selected_braking = (selected_profiles.cruise_brake_magnitude
                        if profile_eligible and selected_profiles is not None else None)
    if selected_braking is not None:
      global_magnitude = selected_braking  # One resolved response, never multiplied or stacked.
      global_braking_response = selected_profiles.braking_style
    global_selected = (global_magnitude is not None and profile_eligible and (traffic_mode is False or selected_braking is not None) and
                       not sm['controlsState'].forceDecel and not sm['carState'].standstill and
                       not sm['carState'].brakePressed and not sm['carState'].gasPressed and
                       not relevant_lead and not self.force_stop_plan.forcing and not sm['modelV2'].action.shouldStop and
                       not output_should_stop_mpc and
                       (selected_braking is not None or self.last_profile is None or profile_tuning is None or
                        profile_tuning.cruise_brake_magnitude is None))
    global_floor = -global_magnitude if global_selected else A_CRUISE_MIN
    cruise_profile = self.last_profile
    custom_traffic_braking = (traffic_mode is True and profile_eligible and cruise_profile is not None and
                              profile_tuning is not None and profile_tuning.traffic_braking_custom is True and
                              not sm['controlsState'].forceDecel)
    if custom_traffic_braking and (sm['carState'].standstill or sm['radarState'].leadOne.present or
                                   sm['radarState'].leadTwo.present):
      cruise_profile = replace(cruise_profile, cruise_brake_magnitude=TRAFFIC_CRUISE_BRAKE_MAGNITUDE)
      self.profile_smoother.applied = cruise_profile
      self.last_profile = cruise_profile
    if global_selected and cruise_profile is not None:
      cruise_profile = replace(cruise_profile, cruise_brake_magnitude=global_magnitude)
    if sm['controlsState'].forceDecel:
      cruise_profile = None
    elif curve.effective_mps is not None and cruise_profile is not None:
      # Curve approach retains native braking when the saved cruise response is softer.
      cruise_profile = replace(cruise_profile, cruise_brake_magnitude=max(cruise_profile.cruise_brake_magnitude,
                                                                          abs(A_CRUISE_MIN)))
    if curve.effective_mps is not None:
      global_floor = min(global_floor, A_CRUISE_MIN)
    if navigation_target is not None and not sm['controlsState'].forceDecel:
      # A later turn approach must remain reachable with a soft cruise profile.
      global_floor = min(global_floor, -NAVIGATION_BRAKE_MAGNITUDE)
      if cruise_profile is not None:
        cruise_profile = replace(cruise_profile, cruise_brake_magnitude=max(cruise_profile.cruise_brake_magnitude,
                                                                          NAVIGATION_BRAKE_MAGNITUDE))
    if selected_acceleration is not None and cruise_profile is not None:
      # The selected curve owns acceleration; following/jerks retain their owner.
      cruise_profile = replace(cruise_profile, acceleration_max=selected_acceleration)
    if coast_plan is not None and coast_plan.brake_floor is not None:
      global_floor = coast_plan.brake_floor
      cruise_profile = None
    if preap_acceleration_cap is not None:
      selected_acceleration = (preap_acceleration_cap if selected_acceleration is None else
                               min(selected_acceleration, preap_acceleration_cap))
    self.a_cruise = get_cruise_accel(sm['selfdriveState'].experimentalMode, v_cruise, v_ego,
                                     self.a_cruise, steer_angle_without_offset, self.CP, self.dt,
                                     accel_coast, self.allow_throttle, cruise_profile,
                                     base_brake_floor=global_floor, selected_acceleration_max=selected_acceleration, faster_takeoffs=faster_takeoffs,
                                     a_target_prev=self.output_a_target,
                                     ease_slc_braking=v_cruise == ceiling.effective_mps and not relevant_lead)
    if self.button_cruise is not None:
      button_target = self.button_cruise.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, target_speed=v_cruise,
        brake_floor=max(ACCEL_MIN, -cruise_profile.cruise_brake_magnitude if cruise_profile is not None else global_floor),
        speed=self.v_desired_filter.x, previous_accel=self.output_a_target, reference=self.mpc,
        blocked=bool(reset_state or not profile_eligible or not self.allow_throttle or traffic_mode is not False or self.fcw or
                     self.force_stop_plan.forcing or self.force_stop_plan.should_stop or output_should_stop_mpc or
                     sm['modelV2'].action.shouldStop or wheel_coast is not None or
                     any(lead.present for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo))))
      if button_target is not None:
        self.a_cruise = button_target
    cruise_should_stop = should_stop(v_ego, self.a_cruise, self.stop_speed)

    encouraged_model = self.encouragement.update(
      sm, self.CP, now_ns=sample_now_ns, drive_id=drive_id, dt=self.dt, target_speed=v_cruise,
      model_accel=output_a_target_e2e, mpc_accel=output_a_target_mpc, cruise_accel=self.a_cruise,
      lateral_accel=(v_ego ** 2 * steer_angle_without_offset * CV.DEG_TO_RAD / (self.CP.steerRatio * self.CP.wheelbase)
                     if self.CP.steerRatio > 0 and self.CP.wheelbase > 0 else math.inf),
      blocked=bool(experimental_speed_nudge is not True or reset_state or self.fcw or not self.allow_throttle or self.force_stop_plan.forcing or
                   output_should_stop_mpc or cruise_should_stop or self.mpc.solution_status != 0 or
                   curve.effective_mps is not None or traffic_mode is not False))
    manual_model = self.accel_boost.update(sm, output_a_target_e2e, output_a_target_mpc, self.a_cruise)
    output_a_target_e2e = max(manual_model, encouraged_model)

    candidates = [(output_a_target_mpc, self.mpc.source, output_should_stop_mpc),
                  (self.a_cruise, LongitudinalPlanSource.cruise, cruise_should_stop)]
    if self.force_stop_distance_braking and self.force_stop_plan.forcing and self.force_stop_plan.obstacle_m is not None:
      stop_target = distance_target(v_ego, sm['carState'].aEgo, self.force_stop_plan.obstacle_m, action_t)
      candidates.append((stop_target, LongitudinalPlanSource.cruise, False))
    if nda_cam_accel < 0.0:
      nda_cam_accel = max(nda_cam_accel, min(a_prev, 0.0) - NDA_CAM_ONSET_JERK * self.dt)
      if nda_cam_accel < self.a_cruise:
        candidates.append((nda_cam_accel, LongitudinalPlanSource.cruise, False))
    if nda_cam is not None:
      self.nda_cam_log_frame += 1
      if self.nda_cam_log_frame % 10 == 1:
        cloudlog.event('nda_cam', reported=round(nda_cam[1], 1), real=round(nda_cam[2], 1), limit=round(nda_cam[0] * 3.6, 1),
                       v=round(v_ego * 3.6, 1), margin=self.nda_cam_margin, accel=round(nda_cam_accel, 2),
                       a_cruise=round(float(self.a_cruise), 2), active=bool(profile_eligible))
    else:
      self.nda_cam_log_frame = 0
    if carrot_cam_accel < 0.0:
      carrot_cam_accel = max(carrot_cam_accel, min(a_prev, 0.0) - NDA_CAM_ONSET_JERK * self.dt)
      if carrot_cam_accel < self.a_cruise:
        candidates.append((carrot_cam_accel, LongitudinalPlanSource.cruise, False))
    if carrot_cam is not None:
      self.carrot_cam_log_frame += 1
      if self.carrot_cam_log_frame % 10 == 1:
        cloudlog.event('carrot_cam', dist=round(carrot_cam.distance_m, 1), limit=round(carrot_cam.limit_mps * 3.6, 1), hold=carrot_cam.hold,
                       v=round(v_ego * 3.6, 1), cap=round(v_cruise * 3.6, 1), accel=round(carrot_cam_accel, 2),
                       a_cruise=round(float(self.a_cruise), 2), active=bool(profile_eligible))
    else:
      self.carrot_cam_log_frame = 0
    if guard_accel < 0.0:
      if guard_accel < min(c[0] for c in candidates) - 0.1:
        self.lead_guard_log_frame += 1
        if self.lead_guard_log_frame % 10 == 1:
          lead = sm['radarState'].leadOne
          cloudlog.event('lead_guard', need=round(guard_accel, 2), mpc=round(float(output_a_target_mpc), 2), d=round(lead.dRel, 1),
                         vl=round(lead.vLead * 3.6, 1), al=round(lead.aLeadK, 2), v=round(v_ego * 3.6, 1))
      candidates.append((guard_accel, LongitudinalPlanSource.lead0, False))
    if sm['selfdriveState'].experimentalMode:
      candidates.append((output_a_target_e2e, LongitudinalPlanSource.e2e, output_should_stop_e2e))

    mpc_source = self.mpc.source
    output_a_target, self.mpc.source, _ = min(candidates, key=lambda c: c[0])
    # A curve candidate alone cannot own driver feedback. Lead/e2e braking and
    # an equal or lower SLC ceiling retain their own attribution.
    self.last_curve_ceiling_applied = (curve.effective_mps is not None and self.a_cruise < output_a_target_mpc and
                                      (not sm['selfdriveState'].experimentalMode or self.a_cruise < output_a_target_e2e))
    self.output_should_stop = self.force_stop_plan.should_stop or any(should_stop for _, _, should_stop in candidates)
    if conditional_handoff is None:
      self.experimental_release.reset()
    else:
      mpc_lead_index = {LongitudinalPlanSource.lead0: 0, LongitudinalPlanSource.lead1: 1}.get(mpc_source)
      release_cap = self.experimental_release.step(
        conditional_handoff, project_release(sm, self.CP, sample_now_ns, lead_index=mpc_lead_index,
                                             conditional_handoff=conditional_handoff),
        previous_target=a_prev, target=output_a_target, follow_seconds=float(self.mpc.params[0, 4]),
        blocked=bool(reset_state or self.output_should_stop or self.fcw))
      if release_cap is not None:
        output_a_target = min(output_a_target, release_cap)
    output_a_target = adjust_lead_behavior(
      target=output_a_target, sm=sm, cp=self.CP, now_ns=sample_now_ns, key=conditional_handoff,
      follow_seconds=float(self.mpc.params[0, 4]), mpc_target=output_a_target_mpc,
      cruise_target=self.a_cruise, model_target=output_a_target_e2e, stopping=self.output_should_stop,
      force_stop=self.force_stop_plan.forcing, traffic_mode=traffic_mode, accel_min=ACCEL_MIN)
    if faster_lead_takeoff:
      # Dom takeoff bypasses the standstill cruise slew, never its final bounds.
      takeoff_max = accel_ceiling if sm['selfdriveState'].experimentalMode else get_max_accel(v_ego, faster_takeoffs)
      if selected_acceleration is not None and not sm['selfdriveState'].experimentalMode:
        takeoff_max = selected_acceleration
      if cruise_profile is not None:
        takeoff_max = min(takeoff_max, cruise_profile.acceleration_max)
      if selected_acceleration is not None:
        takeoff_max = min(takeoff_max, selected_acceleration)
      a_total_max = np.interp(v_ego, _TAKEOFF_TOTAL_BP, _TAKEOFF_TOTAL_MAX) if faster_takeoffs else np.interp(v_ego, _A_TOTAL_MAX_BP, _A_TOTAL_MAX_V)
      a_y = v_ego ** 2 * steer_angle_without_offset * CV.DEG_TO_RAD / (self.CP.steerRatio * self.CP.wheelbase)
      takeoff_max = min(takeoff_max, math.sqrt(max(a_total_max ** 2 - a_y ** 2, 0.)), max(0., v_cruise - v_ego))
      takeoff_frame = project_takeoff(
        sm, self.CP, now_ns=sample_now_ns, drive_id=takeoff_drive_id, stop_plan=self.force_stop_plan,
        acceleration_max=takeoff_max, mpc_accel=output_a_target_mpc, follow_seconds=float(self.mpc.params[0, 4]),
        blocked=bool(experimental_speed_nudge is not True or reset_state or self.fcw or not self.allow_throttle or traffic_mode is not False or
                     self.mpc.solution_status != 0))
      _diag_stop_in = self.output_should_stop  # BOLT_DIAG
      output_a_target, self.output_should_stop = self.lead_takeoff.step(
        True, takeoff_frame, output_a_target, self.output_should_stop)
      bolt_diag.takeoff(sm, sample_now_ns, frame=takeoff_frame, raw_plan=_diag_raw_stop_plan,  # BOLT_DIAG
                        plan=self.force_stop_plan, stop_in=_diag_stop_in, stop_out=self.output_should_stop,
                        target=output_a_target, nudge=experimental_speed_nudge, reset=reset_state, fcw=self.fcw,
                        allow_throttle=self.allow_throttle, traffic_mode=traffic_mode,
                        solution=self.mpc.solution_status, profile_eligible=profile_eligible,
                        takeoff_state=self.lead_takeoff)
    else:
      self.lead_takeoff.reset()
    if self.vehicle_far_follow is not None:
      output_a_target = self.vehicle_far_follow.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, active=profile_eligible and not reset_state,
        target=float(output_a_target), previous_target=float(a_prev), follow_seconds=float(self.mpc.params[0, 4]),
        blocked=bool(self.output_should_stop or self.fcw or self.force_stop_plan.forcing or
                     self.force_stop_plan.approach_distance_m > 0 or self.mpc.solution_status != 0))
    if self.vision_stop_buffer is not None:
      output_a_target, self.output_should_stop = self.vision_stop_buffer.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, target=float(output_a_target),
        stopping=self.output_should_stop, accel_min=ACCEL_MIN,
        active=profile_eligible and not reset_state and self.mpc.solution_status == 0)
    if preap_acceleration_cap is not None:
      output_a_target = min(output_a_target, preap_acceleration_cap)
    if self.ford_stop_approach is not None:
      output_a_target, self.output_should_stop = self.ford_stop_approach.sample(
        sm, now_ns=sample_now_ns, drive_id=drive_id, target=float(output_a_target),
        stopping=self.output_should_stop, accel_min=ACCEL_MIN, active=profile_eligible and not reset_state)
    normal_cap = min(accel_ceiling, launch_accel_cap(v_ego))
    self.output_a_target = np.clip(output_a_target, ACCEL_MIN, turn_accel_cap(
      v_ego, steer_angle_without_offset, bool(sm['carState'].leftBlinker or sm['carState'].rightBlinker), normal_cap))

    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.output_a_target + a_prev) / 2.0

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    plan_send.valid = sm.all_checks(NATIVE_PLAN_INPUTS)

    longitudinalPlan = plan_send.longitudinalPlan
    longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    longitudinalPlan.processingDelay = (plan_send.logMonoTime - sm.logMonoTime['modelV2']) / 1e9
    longitudinalPlan.solverExecutionTime = self.mpc.solve_time

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.present
    longitudinalPlan.longitudinalPlanSource = self.mpc.source
    longitudinalPlan.fcw = self.fcw

    longitudinalPlan.aTarget = float(self.output_a_target)
    longitudinalPlan.accelBoost = float(self.accel_boost.total_boost)
    longitudinalPlan.shouldStop = bool(self.output_should_stop)
    longitudinalPlan.allowBrake = True
    longitudinalPlan.allowThrottle = bool(self.allow_throttle)

    companion = messaging.new_message('starpilotLongitudinalPlan')
    companion.logMonoTime = plan_send.logMonoTime
    companion.valid = bool(plan_send.valid and 0 < self.plan_drive_id < longitudinalPlan.modelMonoTime <= plan_send.logMonoTime)
    hold = companion.starpilotLongitudinalPlan
    hold.version = 1
    hold.sourcePlanMonoTime = plan_send.logMonoTime
    hold.modelMonoTime = longitudinalPlan.modelMonoTime
    hold.driveStartMonoTime = self.plan_drive_id
    hold.forceStopHolding = bool(self.force_stop_plan.manual_hold)
    hold.forceStopBraking = bool(self.force_stop_distance_braking and self.force_stop_plan.forcing and
                                self.force_stop_plan.should_stop)
    hold.forceStopEpisodeMonoTime = self.force_stop_plan.episode_ns
    pm.send('longitudinalPlan', plan_send)
    hold.departureAlertKind, hold.departureAlertMonoTime = self.departure_notifications.sample(sm, self.CP, self)
    pm.send('starpilotLongitudinalPlan', companion)

