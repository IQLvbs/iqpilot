"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import ctypes

from iqpilot.talos.controls.native import ctrlcore
from iqpilot.talos.controls.native.lat_bridge import _fill_filter, _fill_pid

LEAD_SOURCES = ("lead0", "lead1", "lead2")


class NativeLong:
  def __init__(self, lib, long_control, comfort):
    self.lib = lib
    self.state = ctrlcore.Long()
    s = self.state
    s.state = int(long_control.long_control_state)
    _fill_pid(s.pid, long_control.pid)
    s.last_output_accel = float(long_control.last_output_accel)
    s.stop_event_id = int(long_control.stop_event_id)
    s.stopping_decel_rate = float(long_control.stopping_decel_rate)
    s.stop_accel = float(long_control.CP.stopAccel)
    s.start_accel = float(long_control.CP.startAccel)
    s.v_ego_starting = float(long_control.CP.vEgoStarting)
    s.starting_state = int(long_control.CP.startingState)
    s.start_confirm_frames = long_control.start_confirm_frames
    s.smooth.enabled = int(long_control.smooth.enabled)
    s.smooth.frame = int(long_control.smooth.frame)
    s.smooth.v_min = float(long_control.smooth._v_min)
    s.speed_error_pid = int(long_control.speed_error_pid)
    s.filter_a_ego = int(long_control.filter_a_ego)
    s.enable_gas_interceptor = int(bool(long_control.CP_IQ.enableGasInterceptor))
    _fill_filter(s.a_ego_filter, long_control.a_ego_filter)
    c = s.comfort
    c.native_jerk, c.native_band = int(comfort.native_jerk), int(comfort.native_band)
    c.max_up, c.max_down, c.dt = float(comfort.max_up), float(comfort.max_down), float(comfort.dt)
    c.ramp_time = float(comfort._ramp_time)
    c.above = c.below = float(comfort._above)

  def smooth_read_due(self):
    return bool(self.lib.ctrl_long_smooth_read_due(ctypes.byref(self.state)))

  def update(self, active, CS, a_target, should_stop, accel_limits, lead_distance, has_lead, gas_override, v_target_now,
             comfort_enabled, fcw, plan_source, lead_assist_active, stop_distance, stop_event_id, smooth_param):
    cs = ctrlcore.LongCarState(CS.vEgo, CS.aEgo, CS.vCruise, int(bool(CS.standstill)), int(bool(CS.brakePressed)),
                               int(bool(CS.cruiseState.standstill)), int(bool(CS.gasPressed)))
    i = ctrlcore.LongInput(int(bool(active)), cs, a_target, int(bool(should_stop)), accel_limits[0], accel_limits[1],
                           lead_distance, int(bool(has_lead)), int(bool(gas_override)), v_target_now,
                           int(bool(comfort_enabled)), int(bool(fcw)), int(str(plan_source) in LEAD_SOURCES),
                           int(bool(lead_assist_active)), int(stop_distance is not None),
                           float(stop_distance) if stop_distance is not None else 0.0, int(stop_event_id), int(bool(smooth_param)))
    o = ctrlcore.LongOutput()
    self.lib.ctrl_long_update(ctypes.byref(self.state), ctypes.byref(i), ctypes.byref(o))
    return o
