"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqdbc.car import structs
from iqdbc.car.can_definitions import CanData
from iqpilot.cereal import car, custom, log
from iqpilot.common.params import UnknownKeyName
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.car import card_init
from iqpilot.talos.car.cruise import ENGAGE_AT_CURRENT_SPEED_CARS, VCruiseHelper
from iqpilot.talos.car.helpers import asdictref, convert_iq_car_control_compact, convert_to_capnp, invalidate_stale_longitudinal_comfort
from iqpilot.talos.pandad import can_list_to_can_capnp


class StepBridge:
  def __init__(self, handle):
    self.handle = handle
    self.CI, self.RI, self.CP, self.CP_IQ = handle.CI, handle.RI, handle.CP, handle.CP_IQ
    self.params = handle.params
    self.needs_iq_lead_data = self.CP.brand == "hyundai"
    self.can_data = CanData
    self.can_valid = True
    self.cruise = VCruiseHelper(self.CP, self.CP_IQ)

  def cruise_car(self):
    return (int(self.CP.pcmCruise), int(self.CP.openpilotLongitudinalControl), int(self.CP_IQ.pcmCruiseSpeed),
            int(self.CP.brand == "volkswagen"), int(self.CP.carFingerprint in ENGAGE_AT_CURRENT_SPEED_CARS))

  def cruise_config(self):
    self.cruise.read_custom_set_speed_params()
    c = self.cruise
    return (c._tap_step, c._hold_step, int(c.set_speed_to_limit), c.iq_set_speed_mode, int(c.iq_set_speed_use_current),
            c.iq_set_speed_mph)

  def params_snapshot(self):
    params = self.params
    is_metric = int(params.get_bool("IsMetric"))
    experimental = int(bool(self.CP.openpilotLongitudinalControl))
    joystick = int(params.get_bool("JoystickDebugMode"))
    return (is_metric, joystick, experimental, *self.cruise_config())

  def perf_mirror(self, event_class, severity, frame_id, total_time_us, flags, detail):
    cloudlog.event("iq_perf_trace", process="card", event_class=event_class, severity=severity, frame_id=frame_id,
                   total_time_us=total_time_us, dropped_frames=0, flags=flags, detail=detail)

  def put_bool(self, key, value):
    self.params.put_bool(key, value)

  def put_joystick_request(self, value):
    try:
      self.params.put("JoystickAolRequest", value)
    except UnknownKeyName:
      pass

  def initial_output(self):
    event = log.Event.new_message(valid=False, logMonoTime=0)
    event.init("carOutput")
    event.carOutput.actuatorsOutput = structs.CarControl.Actuators()
    return event.to_bytes()

  def update(self, packets):
    CS, CS_IQ = self.CI.update(packets)
    CS_IQ = convert_to_capnp(CS_IQ)
    RD = self.RI.update(packets)
    self.can_valid = CS.canValid

    cs_event = log.Event.new_message(valid=CS.canValid, logMonoTime=0)
    cs_event.init("carState")
    cs_event.carState = CS
    iq_event = log.Event.new_message(valid=CS.canValid, logMonoTime=0)
    iq_event.init("iqCarState")
    iq_event.iqCarState = CS_IQ

    radar = None
    if RD is not None:
      radar_event = log.Event.new_message(valid=not any(RD.errors.to_dict().values()), logMonoTime=0)
      radar_event.init("radarTracks")
      radar_event.radarTracks = RD
      radar = radar_event.to_bytes()

    cc = self.CI.CC
    extras = (float(getattr(cc, "hca_session_sec", 0.0)), min(int(getattr(cc, "hca_reset_count", 0)), 65535),
              bool(getattr(cc, "eps_timer_soft_disable_alert", False)))
    return cs_event.to_bytes(), iq_event.to_bytes(), radar, extras, bool(CS.canValid)

  def _finish(self, actuators, can_sends):
    out_event = log.Event.new_message(valid=True, logMonoTime=0)
    out_event.init("carOutput")
    out_event.carOutput.actuatorsOutput = actuators
    return out_event.to_bytes(), can_list_to_can_capnp(can_sends, msgtype="sendcan", valid=self.can_valid)

  def apply_controls(self, control_event, iq_event, now_nanos, model_event, iq_log_mono, iq_valid):
    with log.Event.from_bytes(control_event) as event:
      CC = event.carControl
      if iq_event is None:
        iq_reader = custom.IQCarControl.new_message().as_reader()
        cc_iq = convert_iq_car_control_compact(iq_reader, include_leads=self.needs_iq_lead_data)
      else:
        with log.Event.from_bytes(iq_event) as iq:
          cc_iq = convert_iq_car_control_compact(iq.iqCarControl, include_leads=self.needs_iq_lead_data)
      invalidate_stale_longitudinal_comfort(cc_iq, now_nanos, iq_log_mono, iq_valid)
      if model_event is None:
        actuators, can_sends = self.CI.apply(CC, cc_iq, now_nanos, None)
      else:
        with log.Event.from_bytes(model_event) as model:
          actuators, can_sends = self.CI.apply(CC, cc_iq, now_nanos, model.modelV2)
    return self._finish(actuators, can_sends)

  def apply_fallback(self, control_event, now_nanos):
    cc_iq = convert_iq_car_control_compact(custom.IQCarControl.new_message(), include_leads=self.needs_iq_lead_data)
    self.CI.CC.alc_card_fallback = True
    try:
      with log.Event.from_bytes(control_event) as event:
        actuators, can_sends = self.CI.apply(event.carControl, cc_iq, now_nanos)
    finally:
      self.CI.CC.alc_card_fallback = False
    return self._finish(actuators, can_sends)

  def ci_init(self):
    self.CI.init(self.CP, self.CP_IQ, *self.handle.can_callbacks)

  def put_bool_nonblocking(self, key, value):
    self.params.put_bool_nonblocking(key, value)

  def save_learned_factors(self):
    try:
      card_init.save_learned_factors(self.CI, self.CP, self.params)
    except Exception:
      cloudlog.exception("failed to persist learned longitudinal factors")

  def car_params_event(self):
    event = log.Event.new_message(valid=True, logMonoTime=0)
    event.init("carParams")
    event.carParams = self.CP
    return event.to_bytes()

  def iq_car_params_event(self):
    event = log.Event.new_message(valid=True, logMonoTime=0)
    event.init("iqCarParams")
    event.iqCarParams = self.handle.CP_IQ_capnp
    return event.to_bytes()

  def report_can_invalid(self, can_timeout):
    try:
      invalid = [message for parser in self.CI.can_parsers.values() for message in parser.invalid_messages()]
      cloudlog.event("card.can_invalid", invalid=invalid, canTimeout=can_timeout, error=True)
    except Exception:
      cloudlog.exception("failed to report invalid CAN messages")

  def finish(self):
    finish = getattr(self.handle, "finish", None)
    if callable(finish):
      finish()
