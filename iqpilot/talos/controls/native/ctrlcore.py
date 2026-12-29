"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import ctypes
from pathlib import Path

MAX_POINTS = 16
PLAN_SOURCE_PLAN = 3
LOOKAHEAD_CONTRACT_V1 = 1
LIBRARY_PATH = Path(__file__).with_name("libctrlcore.so")


class PidState(ctypes.Structure):
  _fields_ = (
    [(f"{gain}_{axis}", ctypes.c_double * MAX_POINTS) for gain in ("kp", "ki", "kd") for axis in ("x", "y")]
    + [("kp_n", ctypes.c_size_t), ("ki_n", ctypes.c_size_t), ("kd_n", ctypes.c_size_t)]
    + [(name, ctypes.c_double) for name in ("pos_limit", "neg_limit", "i_dt", "speed", "p", "i", "d", "f", "control")]
  )


class VehicleModelState(ctypes.Structure):
  _fields_ = [(name, ctypes.c_double) for name in ("m", "j", "l", "aF", "aR", "chi", "cF_orig", "cR_orig", "cF", "cR", "sR")]


D = ctypes.c_double
F = ctypes.c_float
I = ctypes.c_int
U64 = ctypes.c_uint64
ST = ctypes.c_size_t
SMALL_MAX = 16
HISTORY_MAX = 128
TABLE_MAX = 1024


class Filter(ctypes.Structure):
  _fields_ = [("x", D), ("alpha", D), ("initialized", I)]


class SmallTable(ctypes.Structure):
  _fields_ = [("n", ST), ("x", D * SMALL_MAX), ("y", D * SMALL_MAX)]


class LatInput(ctypes.Structure):
  _fields_ = [("active", I), ("steering_angle_deg", D), ("steering_rate_deg", D), ("v_ego", D), ("steering_pressed", I),
              ("roll", D), ("angle_offset_deg", D), ("desired_curvature", D), ("lat_delay", D),
              ("steer_limited_by_safety", I), ("curvature_limited", I)]


class LatOutput(ctypes.Structure):
  _fields_ = ([("torque", D), ("angle", D), ("active", I), ("saturated", I)]
              + [(name, D) for name in ("error", "error_rate", "p", "i", "d", "f", "output", "actual_lateral_accel",
                                        "desired_lateral_accel", "desired_lateral_jerk", "steering_angle_deg",
                                        "steering_rate_deg", "steering_angle_desired_deg", "angle_error")]
              + [("version", I)])


class Lat(ctypes.Structure):
  _fields_ = [
    ("kind", I), ("dt", D), ("sat_limit", D), ("sat_time", D), ("sat_check_min_speed", D), ("steer_max", D),
    ("vm", VehicleModelState), ("pid", PidState),
    ("use_steer_limited_by_safety", I), ("ff_factor", D), ("ff_volt", I),
    ("lat_accel_factor", D), ("lat_accel_offset", D), ("friction", D), ("steering_angle_deadzone_deg", D),
    ("table_model", I), ("table_n", ST), ("table_lataccel", D * TABLE_MAX), ("table_torque", D * TABLE_MAX),
    ("history_len", ST), ("history", D * HISTORY_MAX), ("history_head", ST), ("lookahead_frames", I),
    ("jerk_filter", Filter), ("version", I), ("friction_scale", D),
    ("tucson_tune", I), ("kp_base_x", D * MAX_POINTS), ("kp_base_y", D * MAX_POINTS), ("kp_base_n", ST),
    ("fb_factor", D), ("ff_factor_param", D), ("fric_offset", D), ("fric_friction", D), ("fric_factor", D),
    ("hb_elapsed", D), ("sp_sign", D), ("fric_err_lp", D), ("hb_active", I),
    ("tucson_lat_accel_factor", SmallTable), ("tucson_kp_scale", SmallTable), ("tucson_friction", SmallTable),
    ("tucson_jerk_gain", SmallTable), ("tucson_ff_factor", SmallTable), ("tucson_ff_scale", SmallTable),
    ("live_torque_valid", I), ("factor_filter", Filter), ("offset_filter", Filter),
    ("previous_measurement", D), ("measurement_rate_filter", Filter),
  ]


class ComfortControl(ctypes.Structure):
  _fields_ = [("valid", I), ("jerk_up", D), ("jerk_down", D), ("accel_deviation_above", D), ("accel_deviation_below", D),
              ("comfort_enabled", I), ("bypass_jerk_limit", I), ("bypass_jerk_down_limit", I)]


class Comfort(ctypes.Structure):
  _fields_ = [("native_jerk", I), ("native_band", I), ("max_up", D), ("max_down", D), ("dt", D),
              ("control", ComfortControl), ("active", I), ("lead_assist_active", I), ("ramp_time", D),
              ("has_speed_baseline", I), ("has_episode_speed", I), ("speed_baseline", D), ("episode_speed", D),
              ("edit_episode", I), ("edit_quiet_time", D), ("suppressed", I), ("resume_time", D),
              ("has_last_target", I), ("last_target", D), ("brake_hold", D), ("steady_time", D), ("above", D), ("below", D)]


class Smooth(ctypes.Structure):
  _fields_ = [("enabled", I), ("frame", I), ("v_min", D), ("stall_s", D)]


class Long(ctypes.Structure):
  _fields_ = [("state", I), ("pid", PidState), ("last_output_accel", D), ("stop_event_id", I),
              ("stopping_decel_rate", D), ("stop_accel", D), ("start_accel", D), ("v_ego_starting", D),
              ("starting_state", I), ("start_confirm_frames", I), ("smooth", Smooth), ("speed_error_pid", I),
              ("filter_a_ego", I), ("enable_gas_interceptor", I), ("a_ego_filter", Filter), ("comfort", Comfort)]


class LongCarState(ctypes.Structure):
  _fields_ = [("v_ego", D), ("a_ego", D), ("v_cruise", D), ("standstill", I), ("brake_pressed", I),
              ("cruise_standstill", I), ("gas_pressed", I)]


class LongInput(ctypes.Structure):
  _fields_ = [("active", I), ("cs", LongCarState), ("a_target", D), ("should_stop", I), ("limit_lo", D), ("limit_hi", D),
              ("lead_distance", D), ("has_lead", I), ("gas_override", I), ("v_target_now", D),
              ("comfort_enabled_param", I), ("fcw", I), ("plan_source_lead", I), ("lead_assist_active", I),
              ("has_stop_distance", I), ("stop_distance", D), ("stop_event_id", I), ("smooth_param", I)]


class LongOutput(ctypes.Structure):
  _fields_ = [("accel", D), ("state", I), ("comfort", ComfortControl)]


class NavStateView(ctypes.Structure):
  _fields_ = [("active", I), ("current_segment_index", ctypes.c_uint), ("turn_signal_direction", I),
              ("should_send_lane_change_desire", I), ("next_maneuver_type", I), ("should_send_turn_desire", I),
              ("turn_desire_direction", I), ("maneuver_phase", I), ("should_send_lane_positioning", I),
              ("next_maneuver_distance", D), ("command", I), ("command_direction", I), ("known_turn_id", ctypes.c_uint),
              ("known_turn_curvature", D), ("known_turn_heading", D), ("known_turn_start_distance", D)]


class CoreConfig(ctypes.Structure):
  _fields_ = [("min_steer_speed", D), ("steer_at_standstill", I), ("steer_is_angle", I),
              ("long_active_with_gas_override", I), ("iqpilot_long", I), ("pcm_cruise_speed", I),
              ("comfort_enabled_param", I), ("tucson_4th_gen", I), ("lookahead_enabled", I),
              ("blinker_pause_enabled", I), ("blinker_pause_speed", D), ("maneuver_mode", I),
              ("navigation_enabled", I), ("nav_exit_lane_change", I), ("pcm_cruise", I), ("vw_curvature", I),
              ("enable_speed_limit_control", I), ("enable_speed_limit_predicative", I),
              ("enable_pred_react_to_speed_limits", I), ("enable_pred_react_to_curves", I),
              ("force_rhd_for_bsm", I), ("stock_lateral_yield", I)]


class CoreInput(ctypes.Structure):
  _fields_ = ([(name, D) for name in ("v_ego", "a_ego", "steering_angle_deg", "steering_rate_deg", "yaw_rate", "v_cruise_kph")]
              + [(name, I) for name in ("standstill", "steer_fault_temporary", "steer_fault_permanent", "left_blinker",
                                         "right_blinker", "steering_pressed", "gas_pressed", "brake_pressed",
                                         "cruise_standstill", "cruise_fault_lateral_mode")]
              + [(name, D) for name in ("stiffness_factor", "steer_ratio", "angle_offset_deg", "roll")]
              + [(name, I) for name in ("enabled", "stock_active", "aol_available", "aol_active", "override_longitudinal")]
              + [("plan_speeds", ctypes.POINTER(D)), ("plan_speeds_len", ST)]
              + [(name, D) for name in ("launch_speed", "a_target", "lead_distance")]
              + [(name, I) for name in ("should_stop", "has_lead", "fcw", "lead_assist_active", "plan_source_lead",
                                         "stop_valid", "stop_event_id")]
              + [("stop_distance", D), ("accel_limit_lo", D), ("accel_limit_hi", D), ("smooth_param", I),
                 ("model_desired_curvature", D), ("model_source_plan", I), ("lookahead_contract_v1", I),
                 ("lookahead_curvature", D), ("lookahead_horizon", D), ("maneuver_valid", I), ("maneuver_curvature", D),
                 ("nav_alive", I), ("nav_valid", I), ("nav", NavStateView), ("nav_frames_since_recv", I),
                 ("live_torque_apply", I), ("live_torque_valid", I), ("live_lat_accel_factor", D),
                 ("live_lat_accel_offset", D), ("live_friction", D), ("lat_delay", D), ("invalid_lkas_setting", I),
                 ("aol_enabled", I), ("soft_disabling", I)])


class CoreOutput(ctypes.Structure):
  _fields_ = ([(name, I) for name in ("lat_active", "long_active", "left_blinker", "right_blinker", "long_control_state")]
              + [(name, D) for name in ("actuator_curvature", "actuator_torque", "actuator_steering_angle_deg",
                                         "actuator_accel", "actuator_speed", "actuator_launch_speed", "curvature",
                                         "roll_compensation", "desired_curvature")]
              + [(name, I) for name in ("lateral_action_selection", "curvature_limited", "nonfinite_mask")]
              + [("lat", LatOutput), ("long_state_after", I), ("comfort", ComfortControl), ("pid_p", D), ("pid_i", D),
                 ("pid_f", D), ("input_fault", I), ("tolerated_fault", I), ("long_input_fault", I)])


class PoseCalibrator(ctypes.Structure):
  _fields_ = [("calib_from_device", D * 9), ("calib_valid", I)]


class CalibratedPose(ctypes.Structure):
  _fields_ = [("orientation_ned", D * 3), ("angular_velocity", D * 3)]


class PublishInput(ctypes.Structure):
  _fields_ = [
    ("enabled", I), ("cs_can_valid", I), ("cruise_state_enabled", I), ("cruise_state_standstill", I),
    ("v_cruise_cluster_kph", D), ("should_stop", I), ("has_lead", I), ("lead_distance", D), ("personality", I),
    ("alert_hud_visual", I), ("alert_sound", I), ("alert_type", ctypes.c_char_p), ("driver_assistance_valid", I),
    ("left_lane_depart", I), ("right_lane_depart", I), ("has_too_distracted", I),
    ("car_output_steering_angle_deg", D), ("car_output_torque", D), ("car_state_mono_time", U64),
    ("device_motion_mono_time", U64), ("long_plan_mono_time", U64), ("model_v2_mono_time", U64),
    ("device_motion_all_checks", I), ("device_motion_sensors_ok", I), ("device_motion_ang_vel_valid", I),
    ("dm_awareness_status", D), ("talos_state", I), ("invalid_lkas_setting", I),
  ]


class PublishOutput(ctypes.Structure):
  _fields_ = [
    ("valid", I), ("steer_limited", I), ("force_rhd_for_bsm", I), ("long_comfort_mode", I),
    ("current_curvature", F), ("roll_compensation", F), ("has_orientation_ned", I), ("orientation_ned", F * 3),
    ("has_angular_velocity", I), ("angular_velocity", F * 3), ("cruise_override", I), ("cruise_cancel", I),
    ("cruise_resume", I), ("cruise_speed_limit", I), ("cruise_speed_limit_predicative", I),
    ("cruise_speed_limit_pred_react_to_sl", I), ("cruise_speed_limit_pred_react_to_curves", I),
    ("hud_set_speed", F), ("hud_speed_visible", I), ("hud_lanes_visible", I), ("hud_lead_visible", I),
    ("hud_lead_distance", F), ("hud_lead_distance_bars", I), ("hud_lead_follow_time", F),
    ("hud_visual_alert", I), ("hud_audible_alert", I), ("hud_driver_unresponsive", I),
    ("hud_right_lane_visible", I), ("hud_left_lane_visible", I), ("hud_left_lane_depart", I),
    ("hud_right_lane_depart", I), ("cs_curvature", F), ("cs_long_plan_mono_time", U64),
    ("cs_lat_plan_mono_time", U64), ("cs_desired_curvature", F), ("cs_lateral_action_selection", I),
    ("cs_long_control_state", I), ("cs_up_accel_cmd", F), ("cs_ui_accel_cmd", F), ("cs_uf_accel_cmd", F),
    ("cs_force_decel", I),
  ]


class SlcState(ctypes.Structure):
  _fields_ = [("has_limit", I), ("limit_kph", D), ("has_pending", I), ("pending_kph", D)]


class SlcInput(ctypes.Structure):
  _fields_ = [("iqpilot_long", I), ("talos_enabled", I), ("speed_limit_final_last", D), ("assist_enabled", I),
              ("current_set_speed_kph", D)]


class SlcOutput(ctypes.Structure):
  _fields_ = [("emit", I), ("value", ctypes.c_char * 32)]


class InputFault(ctypes.Structure):
  _fields_ = [("frames", I), ("latched", I)]


class Core(ctypes.Structure):
  _fields_ = [("config", CoreConfig), ("lat", Lat), ("lon", Long), ("pose_calibrator", PoseCalibrator),
              ("has_calibrated_pose", I), ("calibrated_pose", CalibratedPose), ("steer_fault_clear_frames", I),
              ("steer_limited_by_safety", I), ("curvature", D), ("desired_curvature", D), ("roll_compensation", D),
              ("nav_turn_signals", ctypes.c_void_p), ("nav_turn_ctx", ctypes.c_void_p), ("known_turn", ctypes.c_void_p),
              ("known_turn_ctx", ctypes.c_void_p), ("held_inputs", D * 9),
              ("lateral_fault", InputFault), ("long_fault", InputFault),
              ("long_command", D), ("long_fault_cycles", I), ("long_comfort", ComfortControl)]


def load_pose(path):
  lib = ctypes.CDLL(str(path))
  pc = ctypes.POINTER(PoseCalibrator)
  lib.iq_pose_calibrator_init.argtypes = [pc]
  lib.iq_pose_calibrator_feed.argtypes = [pc, I, I, ctypes.POINTER(ctypes.c_float)]
  lib.iq_pose_calibrator_build.argtypes = [pc, ctypes.POINTER(D), ctypes.POINTER(D), ctypes.POINTER(CalibratedPose)]
  return lib


def load(path: Path = LIBRARY_PATH) -> ctypes.CDLL:
  lib = ctypes.CDLL(str(path))
  dbl = ctypes.c_double
  lib.ctrl_interp.restype = dbl
  lib.ctrl_interp.argtypes = [dbl, ctypes.POINTER(dbl), ctypes.POINTER(dbl), ctypes.c_size_t]
  lib.ctrl_clip.restype = dbl
  lib.ctrl_clip.argtypes = [dbl, dbl, dbl]
  lib.ctrl_pid_reset.argtypes = [ctypes.POINTER(PidState)]
  lib.ctrl_pid_update.restype = dbl
  lib.ctrl_pid_update.argtypes = [ctypes.POINTER(PidState), dbl, dbl, dbl, dbl, ctypes.c_int]
  lib.ctrl_clip_curvature.restype = dbl
  lib.ctrl_clip_curvature.argtypes = [dbl, dbl, dbl, dbl, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
  vm = ctypes.POINTER(VehicleModelState)
  lib.ctrl_vm_init.argtypes = [vm] + [dbl] * 8
  lib.ctrl_vm_update_params.argtypes = [vm, dbl, dbl]
  for name in ("roll_compensation", "calc_curvature", "steer_from_curvature"):
    fn = getattr(lib, f"ctrl_vm_{name}")
    fn.restype = dbl
    fn.argtypes = [vm] + [dbl] * 3
  lib.ctrl_vm_roll_compensation.argtypes = [vm, dbl, dbl]
  lat = ctypes.POINTER(Lat)
  lib.ctrl_lat_reset.argtypes = [lat]
  lib.ctrl_lat_update_limits.argtypes = [lat]
  lib.ctrl_lat_update_live_torque_params.argtypes = [lat, dbl, dbl, dbl]
  lib.ctrl_lat_set_siglin.argtypes = [lat, dbl, dbl, dbl, dbl]
  lib.ctrl_lat_update.argtypes = [lat, ctypes.POINTER(LatInput), ctypes.POINTER(LatOutput)]
  long_ptr = ctypes.POINTER(Long)
  lib.ctrl_long_smooth_read_due.restype = ctypes.c_int
  lib.ctrl_long_smooth_read_due.argtypes = [long_ptr]
  lib.ctrl_long_update.argtypes = [long_ptr, ctypes.POINTER(LongInput), ctypes.POINTER(LongOutput)]
  long_reset = getattr(lib, "ctrl_long_reset", None)
  if long_reset is not None:
    long_reset.argtypes = [long_ptr]
  if hasattr(lib, "ctrl_core_step"):
    core = ctypes.POINTER(Core)
    lib.ctrl_core_init.argtypes = [core]
    lib.ctrl_core_feed_calib.argtypes = [core, I, I, ctypes.POINTER(F)]
    lib.ctrl_core_feed_device_motion.argtypes = [core, ctypes.POINTER(D), ctypes.POINTER(D)]
    lib.ctrl_slc_sync.argtypes = [ctypes.POINTER(SlcState), ctypes.POINTER(SlcInput), ctypes.POINTER(SlcOutput)]
    lib.ctrl_core_step.argtypes = [core, ctypes.POINTER(CoreInput), ctypes.POINTER(CoreOutput)]
    lib.ctrl_core_publish.argtypes = [core, ctypes.POINTER(CoreOutput), ctypes.POINTER(PublishInput),
                                      ctypes.POINTER(PublishOutput)]
    lib.ctrl_core_smooth_read_due.restype = ctypes.c_int
    lib.ctrl_core_smooth_read_due.argtypes = [core]
  return lib
