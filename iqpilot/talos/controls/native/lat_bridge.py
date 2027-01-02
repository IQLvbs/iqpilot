"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import ctypes

from iqpilot.talos.controls.lib import latcontrol_torque as torque_module
from iqpilot.talos.controls.lib.latcontrol import LatControlAngle, LatControlPID
from iqpilot.talos.controls.native import ctrlcore

KIND_BY_CLASS = {
  "LatControlAngle": 0,
  "LatControlPID": 1,
  "LatControlTorque": 2,
  "LatControlTorquePQ": 3,
  "LatControlTorqueV0": 4,
}
SMALL_TABLES = {
  "tucson_lat_accel_factor": "TUCSON_LAT_ACCEL_FACTOR",
  "tucson_kp_scale": "TUCSON_KP_SCALE",
  "tucson_friction": "TUCSON_FRICTION",
  "tucson_jerk_gain": "TUCSON_JERK_GAIN",
  "tucson_ff_factor": "TUCSON_FF_FACTOR",
  "tucson_ff_scale": "TUCSON_FF_SCALE",
}


def _fill_table(table, xs, ys):
  table.n = len(xs)
  table.x[:len(xs)] = xs
  table.y[:len(ys)] = ys


def _fill_filter(target, source):
  target.x = float(source.x)
  target.alpha = float(source.alpha)
  target.initialized = int(source.initialized)


def _fill_pid(state, pid):
  for gain, table in (("kp", pid._k_p), ("ki", pid._k_i), ("kd", pid._k_d)):
    getattr(state, f"{gain}_x")[:len(table[0])] = list(table[0])
    getattr(state, f"{gain}_y")[:len(table[1])] = list(table[1])
    setattr(state, f"{gain}_n", len(table[0]))
  state.pos_limit = float(pid.pos_limit)
  state.neg_limit = float(pid.neg_limit)
  state.i_dt = float(pid.i_dt)
  state.speed = float(pid.speed)
  state.p, state.i, state.d, state.f, state.control = (float(v) for v in (pid.p, pid.i, pid.d, pid.f, pid.control))


class NativeLat:
  def __init__(self, lib, controller, vehicle_model, siglin_tables=None):
    self.lib = lib
    self.state = ctrlcore.Lat()
    s = self.state
    s.kind = KIND_BY_CLASS[type(controller).__name__]
    s.dt, s.sat_limit, s.sat_time = float(controller.dt), float(controller.sat_limit), float(controller.sat_time)
    s.sat_check_min_speed, s.steer_max = float(controller.sat_check_min_speed), float(controller.steer_max)
    vm = vehicle_model
    lib.ctrl_vm_init(ctypes.byref(s.vm), vm.m, vm.j, vm.l, vm.aF, vm.chi,
                     vm.cF_orig, vm.cR_orig, vm.sR)
    lib.ctrl_vm_update_params(ctypes.byref(s.vm), 1.0, vm.sR)
    s.vm.cF, s.vm.cR, s.vm.sR = vm.cF, vm.cR, vm.sR
    if isinstance(controller, LatControlAngle):
      s.use_steer_limited_by_safety = int(controller.use_steer_limited_by_safety)
      return
    if isinstance(controller, LatControlPID):
      _fill_pid(s.pid, controller.pid)
      s.ff_factor = float(controller.ff_factor)
      s.ff_volt = int(getattr(controller.get_steer_feedforward, "__name__", "") == "get_steer_feedforward_volt")
      return
    params = controller.torque_params
    s.lat_accel_factor, s.lat_accel_offset, s.friction = (float(v) for v in (params.latAccelFactor, params.latAccelOffset,
                                                                             params.friction))
    s.steering_angle_deadzone_deg = float(controller.steering_angle_deadzone_deg)
    if siglin_tables is not None:
      lib.ctrl_lat_set_siglin(ctypes.byref(s), *siglin_tables)
    s.history_len = controller.lat_accel_request_buffer_len
    for index, value in enumerate(controller.lat_accel_request_buffer):
      s.history[index] = value
    s.history_head = 0
    _fill_pid(s.pid, controller.pid)
    s.version = {2: torque_module.VERSION, 3: torque_module.PQ_VERSION, 4: torque_module.V0_VERSION}[s.kind]
    s.friction_scale = float(getattr(controller, "friction_scale", 1.0))
    if hasattr(controller, "jerk_filter"):
      s.lookahead_frames = int(controller.lookahead_frames)
      _fill_filter(s.jerk_filter, controller.jerk_filter)
    if s.kind == 2:
      s.tucson_tune = int(controller.tucson_tune)
      if controller.tucson_tune:
        base = controller._kp_base
        s.kp_base_n = len(base[0])
        s.kp_base_x[:s.kp_base_n] = base[0]
        s.kp_base_y[:s.kp_base_n] = base[1]
        for field, name in SMALL_TABLES.items():
          xs, ys = getattr(torque_module, name)
          _fill_table(getattr(s, field), xs, ys)
    if s.kind == 3:
      s.live_torque_valid = int(controller.live_torque_valid)
      _fill_filter(s.factor_filter, controller.lat_accel_factor_filter)
      _fill_filter(s.offset_filter, controller.lat_accel_offset_filter)
    if s.kind == 4:
      s.previous_measurement = float(controller.previous_measurement)
      _fill_filter(s.measurement_rate_filter, controller.measurement_rate_filter)

  def reset(self):
    self.lib.ctrl_lat_reset(ctypes.byref(self.state))

  def update_live_torque_params(self, factor, offset, friction):
    self.lib.ctrl_lat_update_live_torque_params(ctypes.byref(self.state), factor, offset, friction)

  def set_live_torque_valid(self, valid):
    self.state.live_torque_valid = int(bool(valid))

  def update(self, active, CS, params, steer_limited_by_safety, desired_curvature, curvature_limited, lat_delay):
    i = ctrlcore.LatInput(int(bool(active)), CS.steeringAngleDeg, CS.steeringRateDeg, CS.vEgo, int(bool(CS.steeringPressed)),
                          params.roll, params.angleOffsetDeg, desired_curvature, lat_delay,
                          int(bool(steer_limited_by_safety)), int(bool(curvature_limited)))
    o = ctrlcore.LatOutput()
    self.lib.ctrl_lat_update(ctypes.byref(self.state), ctypes.byref(i), ctypes.byref(o))
    return o
