"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import ctypes

from iqdbc.car.volkswagen.values import VolkswagenFlags
from iqpilot.cereal import log
from iqpilot.talos.controls.lib.longcontrol import read_smooth_stops_enabled
from iqpilot.talos.controls.lib.stop_offset import CONTROLLER_VERSION
from iqpilot.talos.controls.native import ctrlcore, lat_bridge, long_bridge

LEAD_SOURCES = ("lead0", "lead1", "lead2")
TOO_DISTRACTED = log.OnroadEvent.EventName.tooDistracted


def _enum_raw(value):
  return int(getattr(value, "raw", value))


def fill_nav_view(view, nav):
  view.active = int(bool(nav.active))
  view.current_segment_index = int(nav.currentSegmentIndex)
  view.turn_signal_direction = _enum_raw(nav.turnSignalDirection)
  view.should_send_lane_change_desire = int(bool(nav.shouldSendLaneChangeDesire))
  view.next_maneuver_type = _enum_raw(nav.nextManeuverType)
  view.should_send_turn_desire = int(bool(nav.shouldSendTurnDesire))
  view.turn_desire_direction = _enum_raw(nav.turnDesireDirection)
  view.maneuver_phase = _enum_raw(nav.maneuverPhase)
  view.should_send_lane_positioning = int(bool(nav.shouldSendLanePositioning))
  view.next_maneuver_distance = float(nav.nextManeuverDistance)
  view.command = _enum_raw(nav.command)
  view.command_direction = _enum_raw(nav.commandDirection)
  view.known_turn_id = int(nav.knownTurnId)
  view.known_turn_curvature = float(nav.knownTurnCurvature)
  view.known_turn_heading = float(nav.knownTurnHeading)
  view.known_turn_start_distance = float(nav.knownTurnStartDistance)


class NativeCore:
  def __init__(self, lib, controls, siglin_tables=None):
    self.lib = lib
    self.core = ctrlcore.Core()
    lib.ctrl_core_init(ctypes.byref(self.core))
    self.core.lat = lat_bridge.NativeLat(lib, controls.LaC, controls.VM, siglin_tables).state
    self.core.lon = long_bridge.NativeLong(lib, controls.LoC, controls.longitudinal_comfort).state
    cp, cp_iq = controls.CP, controls.CP_IQ
    cfg = self.core.config
    cfg.min_steer_speed = float(cp.minSteerSpeed)
    cfg.steer_at_standstill = int(bool(cp.steerAtStandstill))
    cfg.steer_is_angle = int(controls.LaC.__class__.__name__ == "LatControlAngle")
    cfg.long_active_with_gas_override = int(bool(cp_iq.longActiveWithGasOverride))
    cfg.iqpilot_long = int(bool(cp.openpilotLongitudinalControl))
    cfg.pcm_cruise_speed = int(bool(cp_iq.pcmCruiseSpeed))
    cfg.comfort_enabled_param = int(cp.brand != "tesla")
    cfg.tucson_4th_gen = int(cp.carFingerprint == "HYUNDAI_TUCSON_4TH_GEN")
    cfg.lookahead_enabled = int(bool(controls.curvature_lookahead_enabled))
    cfg.blinker_pause_enabled = int(bool(getattr(controls, "_blinker_pause_enabled", False)))
    cfg.blinker_pause_speed = float(getattr(controls, "_blinker_pause_speed", 0.0))
    cfg.maneuver_mode = int(bool(getattr(controls, "_maneuver_mode", False)))
    cfg.navigation_enabled = int(bool(controls.navigation_enabled))
    cfg.nav_exit_lane_change = int(bool(controls.nav_exit_lane_change))
    cfg.pcm_cruise = int(bool(cp.pcmCruise))
    cfg.vw_curvature = int(cp.brand == "volkswagen" and bool(cp.flags & (VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO)))
    cfg.enable_speed_limit_control = int(bool(controls.enable_speed_limit_control))
    cfg.enable_speed_limit_predicative = int(bool(controls.enable_speed_limit_predicative))
    cfg.enable_pred_react_to_speed_limits = int(bool(controls.enable_pred_react_to_speed_limits))
    cfg.enable_pred_react_to_curves = int(bool(controls.enable_pred_react_to_curves))
    cfg.force_rhd_for_bsm = int(bool(controls.force_rhd_for_bsm))
    cfg.stock_lateral_yield = int(cp.brand == "tesla")
    self.params = controls.params
    self.speeds = (ctypes.c_double * 64)()

    self.output = ctrlcore.CoreOutput()
    self.pub_output = ctrlcore.PublishOutput()

  def attach_nav_assist(self, nav_lib, supported):
    nav_lib.iq_nav_turn_signals_size.restype = ctypes.c_size_t
    nav_lib.iq_known_turn_assist_size.restype = ctypes.c_size_t
    nav_lib.iq_nav_turn_signals_init.argtypes = [ctypes.c_void_p, ctypes.c_int]
    nav_lib.iq_known_turn_assist_init.argtypes = [ctypes.c_void_p]
    self._turn_signals_ctx = ctypes.create_string_buffer(nav_lib.iq_nav_turn_signals_size())
    self._known_turn_ctx = ctypes.create_string_buffer(nav_lib.iq_known_turn_assist_size())
    nav_lib.iq_nav_turn_signals_init(self._turn_signals_ctx, int(supported))
    nav_lib.iq_known_turn_assist_init(self._known_turn_ctx)
    self.core.nav_turn_signals = ctypes.cast(nav_lib.iq_nav_turn_signals_update, ctypes.c_void_p).value
    self.core.nav_turn_ctx = ctypes.addressof(self._turn_signals_ctx)
    self.core.known_turn = ctypes.cast(nav_lib.iq_known_turn_assist_update, ctypes.c_void_p).value
    self.core.known_turn_ctx = ctypes.addressof(self._known_turn_ctx)

  def sync_config(self, controls):
    cfg = self.core.config
    cfg.navigation_enabled = int(bool(controls.navigation_enabled))
    cfg.nav_exit_lane_change = int(bool(controls.nav_exit_lane_change))
    cfg.enable_speed_limit_control = int(bool(controls.enable_speed_limit_control))
    cfg.enable_speed_limit_predicative = int(bool(controls.enable_speed_limit_predicative))
    cfg.enable_pred_react_to_speed_limits = int(bool(controls.enable_pred_react_to_speed_limits))
    cfg.enable_pred_react_to_curves = int(bool(controls.enable_pred_react_to_curves))
    cfg.force_rhd_for_bsm = int(bool(controls.force_rhd_for_bsm))

  def feed_calib(self, calib):
    rpy = list(calib.rpyCalib)
    buf = (ctypes.c_float * len(rpy))(*rpy)
    status_calibrated = int(calib.calStatus == log.ExtrinsicsCalibration.Status.calibrated)
    self.lib.ctrl_core_feed_calib(ctypes.byref(self.core), status_calibrated, len(rpy), buf)

  def feed_device_motion(self, dm):
    orient = (ctypes.c_double * 3)(dm.orientationNED.x, dm.orientationNED.y, dm.orientationNED.z)
    ang = (ctypes.c_double * 3)(dm.angularVelocityDevice.x, dm.angularVelocityDevice.y, dm.angularVelocityDevice.z)
    self.lib.ctrl_core_feed_device_motion(ctypes.byref(self.core), orient, ang)

  def publish(self, controls, step_out=None):
    self.sync_config(controls)
    sm = controls.sm
    cs = sm["carState"]
    sd = sm["talosState"]
    plan = sm["longitudinalPlan"]
    co = sm["carOutput"]
    dm = sm["deviceMotion"]
    dmon = sm["driverMonitoringState"]
    da = sm["driverAssistance"]
    p = ctrlcore.PublishInput()
    p.enabled = int(bool(sd.enabled))
    p.cs_can_valid = int(bool(cs.canValid))
    p.cruise_state_enabled = int(bool(cs.cruiseState.enabled))
    p.cruise_state_standstill = int(bool(cs.cruiseState.standstill))
    p.v_cruise_cluster_kph = float(cs.vCruiseCluster)
    p.should_stop = int(bool(plan.shouldStop))
    p.has_lead = int(bool(plan.hasLead))
    p.lead_distance = float(plan.leadDistance)
    p.personality = _enum_raw(sd.personality)
    p.alert_hud_visual = _enum_raw(sd.alertHudVisual)
    p.alert_sound = _enum_raw(sd.alertSound)
    alert_bytes = str(sd.alertType).encode("utf-8")
    p.alert_type = alert_bytes
    p.driver_assistance_valid = int(bool(sm.valid["driverAssistance"]))
    p.left_lane_depart = int(bool(da.leftLaneDeparture))
    p.right_lane_depart = int(bool(da.rightLaneDeparture))
    p.has_too_distracted = int(any(e.name == TOO_DISTRACTED for e in sm["onroadEvents"]))
    p.car_output_steering_angle_deg = float(co.actuatorsOutput.steeringAngleDeg)
    p.car_output_torque = float(co.actuatorsOutput.torque)
    p.car_state_mono_time = int(sm.logMonoTime["carState"])
    p.device_motion_mono_time = int(sm.logMonoTime["deviceMotion"])
    p.long_plan_mono_time = int(sm.logMonoTime["longitudinalPlan"])
    p.model_v2_mono_time = int(sm.logMonoTime["modelV2"])
    p.device_motion_all_checks = int(bool(sm.all_checks(["deviceMotion"])))
    p.device_motion_sensors_ok = int(bool(dm.sensorsOK))
    p.device_motion_ang_vel_valid = int(bool(dm.angularVelocityDevice.valid))
    p.dm_awareness_status = float(dmon.awarenessStatus)
    p.talos_state = _enum_raw(sd.state)
    p.invalid_lkas_setting = int(bool(getattr(cs, "invalidLkasSetting", False)))
    out = step_out if step_out is not None else self.output
    self.lib.ctrl_core_publish(ctypes.byref(self.core), ctypes.byref(out), ctypes.byref(p), ctypes.byref(self.pub_output))
    return self.pub_output

  def smooth_read_due(self):
    return bool(self.lib.ctrl_core_smooth_read_due(ctypes.byref(self.core)))

  def step(self, controls, accel_limits, lat_delay):
    sm, cs, lp = controls.sm, controls.sm["carState"], controls.sm["vehicleParameters"]
    plan, model = sm["longitudinalPlan"], sm["modelV2"]
    i = ctrlcore.CoreInput()
    i.v_ego, i.a_ego = cs.vEgo, getattr(cs, "aEgo", 0.0)
    i.steering_angle_deg, i.steering_rate_deg = cs.steeringAngleDeg, cs.steeringRateDeg
    i.yaw_rate, i.v_cruise_kph = getattr(cs, "yawRate", 0.0), getattr(cs, "vCruise", 0.0)
    i.standstill = int(bool(cs.standstill))
    i.steer_fault_temporary = int(bool(getattr(cs, "steerFaultTemporary", False)))
    i.steer_fault_permanent = int(bool(getattr(cs, "steerFaultPermanent", False)))
    i.left_blinker = int(bool(getattr(cs, "leftBlinker", False)))
    i.right_blinker = int(bool(getattr(cs, "rightBlinker", False)))
    i.steering_pressed = int(bool(cs.steeringPressed))
    i.gas_pressed = int(bool(cs.gasPressed))
    i.brake_pressed = int(bool(getattr(cs, "brakePressed", False)))
    cruise = getattr(cs, "cruiseState", None)
    i.cruise_standstill = int(bool(getattr(cruise, "standstill", False)))
    i.cruise_fault_lateral_mode = int(bool(getattr(cs, "cruiseFaultLateralMode", False)))
    i.stiffness_factor, i.steer_ratio = lp.stiffnessFactor, lp.steerRatio
    i.angle_offset_deg, i.roll = lp.angleOffsetDeg, lp.roll
    sd = sm["talosState"]
    i.enabled, i.stock_active = int(bool(sd.enabled)), int(bool(sd.active))
    aol = sm["iqState"].aol
    i.aol_available = int(bool(getattr(aol, "available", False)))
    i.aol_active = int(bool(aol.active))
    i.aol_enabled = int(bool(getattr(aol, "enabled", False)))
    i.soft_disabling = int(getattr(sd, "state", None) == "softDisabling")
    i.override_longitudinal = int(any(e.overrideLongitudinal for e in sm["onroadEvents"]))
    speeds = list(plan.speeds)
    for index, value in enumerate(speeds):
      self.speeds[index] = value
    i.plan_speeds = ctypes.cast(self.speeds, ctypes.POINTER(ctypes.c_double))
    i.plan_speeds_len = len(speeds)
    i.launch_speed, i.a_target, i.lead_distance = plan.launchSpeed, plan.aTarget, plan.leadDistance
    i.should_stop, i.has_lead, i.fcw = int(bool(plan.shouldStop)), int(bool(plan.hasLead)), int(bool(plan.fcw))
    i.lead_assist_active = int(bool(getattr(plan, "leadAssistActive", False)))
    i.plan_source_lead = int(str(plan.longitudinalPlanSource) in LEAD_SOURCES)
    stop = plan.stopOffset
    valid = stop.version == CONTROLLER_VERSION and stop.valid
    i.stop_valid = int(bool(valid))
    if valid:
      i.stop_distance, i.stop_event_id = stop.distance, stop.eventId
    i.accel_limit_lo, i.accel_limit_hi = accel_limits
    i.smooth_param = int(bool(read_smooth_stops_enabled(self.params))) if self.smooth_read_due() else 0
    action = model.action
    i.model_desired_curvature = action.desiredCurvature
    i.model_source_plan = int(action.lateralActionSource.raw == ctrlcore.PLAN_SOURCE_PLAN)
    candidate = action.legacyLookahead
    i.lookahead_contract_v1 = int(candidate.contract.raw == ctrlcore.LOOKAHEAD_CONTRACT_V1)
    i.lookahead_curvature, i.lookahead_horizon = candidate.desiredCurvature, candidate.horizonSeconds
    i.maneuver_valid = int(bool(sm.valid["lateralManeuverPlan"]))
    if i.maneuver_valid:
      i.maneuver_curvature = sm["lateralManeuverPlan"].desiredCurvature
    i.nav_alive = int(bool(sm.alive["iqNavState"]))
    if i.nav_alive:
      fill_nav_view(i.nav, sm["iqNavState"])
    i.nav_valid = int(bool(sm.valid["iqNavState"]))
    i.nav_frames_since_recv = sm.frame - sm.recv_frame["iqNavState"]
    live = self._live_torque(controls)
    if live is not None:
      i.live_torque_apply = 1
      i.live_torque_valid = int(bool(live.valid))
      i.live_lat_accel_factor = live.latAccelFactorFiltered
      i.live_lat_accel_offset = live.latAccelOffsetFiltered
      i.live_friction = live.frictionCoefficientFiltered
    i.lat_delay = lat_delay
    i.invalid_lkas_setting = int(bool(getattr(cs, "invalidLkasSetting", False)))
    self.core.steer_limited_by_safety = int(bool(controls.steer_limited_by_safety))
    self.lib.ctrl_core_step(ctypes.byref(self.core), ctypes.byref(i), ctypes.byref(self.output))
    return self.output

  @staticmethod
  def _live_torque(controls):
    if not hasattr(controls.LaC, "update_live_torque_params"):
      return None
    params = controls.sm["lateralTorqueParameters"]
    if controls.sm.all_checks(["lateralTorqueParameters"]) and params.useParams:
      return params
    return None
