"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import importlib

from iqdbc.car.can_definitions import CanData
from iqpilot.cereal import car, custom, log
from iqpilot.talos.car.helpers import convert_iq_car_control_compact, convert_to_capnp
from iqpilot.talos.pandad import can_list_to_can_capnp


class BrandBridge:
  def __init__(self, brand: str, candidate: str):
    interface = importlib.import_module(f"iqdbc.car.{brand}.interface").CarInterface
    self.CP = interface.get_non_essential_params(candidate)
    self.CP_IQ = interface.get_non_essential_params_iq(self.CP, candidate)
    self.CI = interface(self.CP, self.CP_IQ)
    self.can_data = CanData
    self.can_valid = True

  def update(self, packets):
    CS, CS_IQ = self.CI.update(packets)
    CS_IQ = convert_to_capnp(CS_IQ)
    self.can_valid = CS.canValid

    cs_event = log.Event.new_message(valid=CS.canValid, logMonoTime=0)
    cs_event.init("carState")
    cs_event.carState = CS
    cs_event.carState.canErrorCounter = 0
    cs_event.carState.loopLagMs = 0.0

    iq_event = log.Event.new_message(valid=CS.canValid, logMonoTime=0)
    iq_event.init("iqCarState")
    iq_event.iqCarState = CS_IQ
    return cs_event.to_bytes(), iq_event.to_bytes()

  def apply(self, control_event: bytes, iq_control_event: bytes | None, now_nanos: int):
    with log.Event.from_bytes(control_event) as event:
      CC = event.carControl
      if iq_control_event is None:
        cc_iq = convert_iq_car_control_compact(custom.IQCarControl.new_message(), include_leads=True)
      else:
        with log.Event.from_bytes(iq_control_event) as iq_event:
          cc_iq = convert_iq_car_control_compact(iq_event.iqCarControl, include_leads=True)
      actuators, can_sends = self.CI.apply(CC, cc_iq, now_nanos, None)

    out_event = log.Event.new_message(valid=True, logMonoTime=0)
    out_event.init("carOutput")
    out_event.carOutput.actuatorsOutput = actuators
    sendcan = can_list_to_can_capnp(can_sends, msgtype="sendcan", valid=self.can_valid)
    with log.Event.from_bytes(sendcan) as sc:
      rebuilt = sc.as_builder()
    rebuilt.logMonoTime = 0
    return out_event.to_bytes(), rebuilt.to_bytes()
