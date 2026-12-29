import time

from iqdbc.car import get_safety_config, structs, uds
from iqdbc.car.carlog import carlog
from iqdbc.car.interfaces import ACCEL_MAX, ACCEL_MIN, CarInterfaceBase
from iqdbc.car.isotp_parallel_query import IsoTpParallelQuery
from iqdbc.car.volkswagen.alc_capability import MQB_DIRECT_PLA_ENTRIES, alc_provides, mqb_unlocked
from iqdbc.car.volkswagen.alc_runtime import alc_has_direct_pla, angle_toggle, latch_angle_toggle, load_alc_module
from iqdbc.car.volkswagen.carcontroller import CarController
from iqdbc.car.volkswagen.carstate import CarState
from iqdbc.car.volkswagen.values import (
  mqb_alc_safety_param, pq_alc_safety_param, CAR, CanBus, CarControllerParams, DashcamOnlyReason, MLB_ACC_COORDINATOR_MSGS, MLB_GEARBOX_MSGS, MLB_MSG_ACC_10,
  MLB_MSG_GATEWAY_05, MLB_MSG_LH_EPS_03, NetworkLocation, PQ_BUS0_ONLY_REQUIRED_MSGS, PQ_DIRECT_PLA_EPS_VERSION, PQ_EPS_CALL_BUDGET,
  PQ_EPS_SILENT_REASONS, PQ_EPS_WAIT_PAUSE, PQ_EPS_WAIT_WINDOW, RADAR_DISABLE_STATE, TransmissionType,
  VolkswagenFlags, VolkswagenSafetyFlags, VolkswagenFlagsIQ, get_longitudinal_stopping_speed_override,
)
from iqdbc.car.volkswagen.radar_interface import RadarInterface
import sys
import os
iqpilot_path = os.path.join(os.path.dirname(__file__), '..', '..', '..')
sys.path.insert(0, iqpilot_path)
try:
  from iqpilot.common.params import Params
except ImportError:
  pass

try:
  from iqpilot.system.proprietary_runtime._verified_import import import_verified_module
except Exception:
  import_verified_module = None


ALC_LOAD_ATTEMPTS = 3
ALC_LOAD_RETRY_S = 0.3


def _alc_direct_pla() -> bool:
  return alc_has_direct_pla(load_alc_module())


def _alc_mqb_direct_pla() -> bool:
  module = load_alc_module()
  return alc_has_direct_pla(module) and alc_provides(module, MQB_DIRECT_PLA_ENTRIES)


def _alc_mqb_direct_unlocked() -> bool:
  return mqb_unlocked(load_alc_module(), "mqb_direct_pla_locked")


def _angle_refusal_flags(geometry: int, params) -> int:
  if geometry == 0:
    return VolkswagenFlagsIQ.IQ_ANGLE_UNSUPPORTED.value
  return _module_missing_flags(params)


def _module_missing_flags(params) -> int:
  repair = params.get("AlcModuleRepair")
  flags = VolkswagenFlagsIQ.IQ_ANGLE_MODULE_MISSING.value
  if repair == "restart":
    flags |= VolkswagenFlagsIQ.IQ_ALC_RESTART.value
  elif repair == "update":
    flags |= VolkswagenFlagsIQ.IQ_ALC_UPDATE.value
  elif repair == "none":
    flags |= VolkswagenFlagsIQ.IQ_ALC_RESTART.value | VolkswagenFlagsIQ.IQ_ALC_UPDATE.value
  return flags


def _alc_bundle_loadable(sleep=time.sleep) -> bool:
  for attempt in range(ALC_LOAD_ATTEMPTS):
    try:
      from iqpilot.system.proprietary_runtime import _verified_import
      if _verified_import.import_verified_module("iqpilot_alc_private", "iqpilot_private.konn3kt.iqlvbs.alc") is not None:
        return True
      carlog.warning(f"ALC bundle import returned nothing (attempt {attempt + 1})")
    except ModuleNotFoundError as e:
      carlog.info(f"ALC bundle unavailable: {e}")
      return False
    except Exception as e:
      if str(e).startswith("bundle not found"):
        carlog.info(f"ALC bundle unavailable: {e}")
        return False
      carlog.error(f"ALC bundle not loadable (attempt {attempt + 1}): {type(e).__name__}: {e}")
    if attempt + 1 < ALC_LOAD_ATTEMPTS:
      sleep(ALC_LOAD_RETRY_S)
  return False


def _read_pq_eps(params, can_recv, can_send, window: float = 0.0) -> tuple[str, str | None, bool]:
  status, version, attempts, reason = "raised", None, 0, "unavailable"
  start = time.monotonic()
  try:
    if import_verified_module is not None:
      flasher = import_verified_module("iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.hephaestus.vw_pq_flasher")
      start = time.monotonic()
      while True:
        status, version, tries, reason = flasher.identify_eps_patch(1, can_recv, can_send)
        attempts += tries
        if reason not in PQ_EPS_SILENT_REASONS or time.monotonic() - start + PQ_EPS_WAIT_PAUSE + PQ_EPS_CALL_BUDGET > window:
          break
        time.sleep(PQ_EPS_WAIT_PAUSE)
  except Exception:
    pass
  result = reason
  if reason == "done":
    result = status if status != "unknown" else "unrecognised version" if version is None else "limits not recognised"
  carlog.warning(f"pq eps check: version={version or 'none'} result={result} attempts={attempts} duration={time.monotonic() - start:.2f}s")
  if version is not None:
    params.put("VwPqEpsVersion", version)
  return status, version, reason in PQ_EPS_SILENT_REASONS


class CarInterface(CarInterfaceBase):
  pq_eps_pla_proven = False
  pq_eps_silent = False

  CarState = CarState
  CarController = CarController
  RadarInterface = RadarInterface

  DRIVABLE_GEARS = (structs.CarState.GearShifter.eco, structs.CarState.GearShifter.sport,
                    structs.CarState.GearShifter.manumatic, structs.CarState.GearShifter.neutral)

  def update(self, can_packets):
    self.CS.update_panda_rule(can_packets)
    return super().update(can_packets)

  @staticmethod
  def get_pid_accel_limits(CP, CP_IQ, current_speed, cruise_speed):
    if CP.flags & VolkswagenFlags.MLB:
      return CarControllerParams.MLB_ACCEL_MIN, CarControllerParams.ACCEL_MAX
    return ACCEL_MIN, ACCEL_MAX

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate: CAR, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:
    ret.brand = "volkswagen"
    ret.radarUnavailable = True
    _params = Params()
    toggle = angle_toggle(_params)
    angle_lat_enabled = toggle and _alc_bundle_loadable()
    pq_direct_pla = False
    joystick_mode = _params.get_bool("JoystickDebugMode")
    mqb_direct_pla = False
    mqb_safety_param = 0

    if ret.flags & VolkswagenFlags.PQ:
      safety_configs = [get_safety_config(structs.CarParams.SafetyModel.volkswagenPq)]
      if candidate == CAR.SEAT_ALHAMBRA_MK1:
        ret.flags |= VolkswagenFlagsIQ.IQ_PQ_TIMEBOMB.value
      pq_bus0_only = not fingerprint[1] and all(msg in fingerprint[0] for msg in PQ_BUS0_ONLY_REQUIRED_MSGS)
      if pq_bus0_only:
        ret.flags |= VolkswagenFlagsIQ.IQ_PQ_BUS0_ONLY.value
        safety_configs[0].safetyParam |= VolkswagenSafetyFlags.PQ_BUS0_ONLY.value
        angle_lat_enabled = False
        if toggle:
          ret.flags |= VolkswagenFlagsIQ.IQ_ANGLE_UNSUPPORTED.value
      if not toggle and not (ret.flags & VolkswagenFlagsIQ.IQ_PQ_TIMEBOMB) and _params.get_bool("VwPqEpsPatched"):
        ret.minSteerSpeed = 0
      if toggle and not pq_bus0_only:
        alc_1_param = 0 if ret.flags & VolkswagenFlagsIQ.IQ_PQ_TIMEBOMB else pq_alc_safety_param(ret.wheelbase, ret.steerRatio)
        pq_direct_usable = alc_1_param != 0 and angle_lat_enabled and _alc_direct_pla()
        pq_direct_pla = pq_direct_usable and CarInterface.pq_eps_pla_proven
        if pq_direct_pla:
          ret.minSteerSpeed = 0
          ret.flags |= VolkswagenFlagsIQ.IQ_PQ_DIRECT_PLA.value
          safety_configs[0].safetyParam |= alc_1_param
        elif pq_direct_usable:
          ret.flags |= VolkswagenFlagsIQ.IQ_PQ_EPS_UNPROVEN.value
          if CarInterface.pq_eps_silent:
            ret.flags |= VolkswagenFlagsIQ.IQ_PQ_EPS_SILENT.value
        else:
          ret.flags |= _angle_refusal_flags(alc_1_param, _params)
      ret.enableBsm = 0x3BA in fingerprint[0]

      if 0x440 in fingerprint[0] or docs:
        ret.transmissionType = TransmissionType.automatic
      else:
        ret.transmissionType = TransmissionType.manual

      has_acc = 0x368 in fingerprint[0] or 0x56A in fingerprint[0]
      if not has_acc:
        has_radar = 0x366 in fingerprint[0]
        if has_radar:
          ret.flags |= VolkswagenFlagsIQ.IQ_CC_ONLY.value
        else:
          ret.flags |= VolkswagenFlagsIQ.IQ_CC_ONLY_NO_RADAR.value

      cc_only_flags = VolkswagenFlagsIQ.IQ_CC_ONLY | VolkswagenFlagsIQ.IQ_CC_ONLY_NO_RADAR
      if ret.flags & cc_only_flags and not pq_bus0_only:
        safety_configs[0].safetyParam |= VolkswagenSafetyFlags.PQ_NO_CAM_BUS.value
      if (ret.flags & cc_only_flags) and not fingerprint[0]:
        ret.flags |= VolkswagenFlagsIQ.IQ_PQ_LOWLINE.value
        safety_configs[0].safetyParam |= VolkswagenSafetyFlags.PQ_LOWLINE.value

      if any(msg in fingerprint[1] for msg in (0x1A0, 0xC2)):
        ret.networkLocation = NetworkLocation.gateway
      else:
        ret.networkLocation = NetworkLocation.fwdCamera

      ret.dashcamOnly = False

    elif ret.flags & VolkswagenFlags.MLB:
      safety_configs = [get_safety_config(structs.CarParams.SafetyModel.volkswagenMlb)]
      ret.enableBsm = 0x30F in fingerprint[0]
      ret.networkLocation = NetworkLocation.gateway
      ret.transmissionType = TransmissionType.automatic
      ret.dashcamOnly = False

      ecan_msgs = fingerprint[0] | fingerprint[2]
      fingerprinted = bool(ecan_msgs or fingerprint[1])

      if fingerprinted and not ecan_msgs:
        ret.flags |= VolkswagenFlagsIQ.IQ_MLB_NO_ECAN.value
        safety_configs[0].safetyParam |= VolkswagenSafetyFlags.MLB_NO_ECAN.value
        ret.dashcamOnly = True

      has_acc = any(msg in ecan_msgs for msg in MLB_ACC_COORDINATOR_MSGS)
      if fingerprinted and not has_acc:
        if MLB_MSG_ACC_10 in ecan_msgs:
          ret.flags |= VolkswagenFlagsIQ.IQ_CC_ONLY.value
        else:
          ret.flags |= VolkswagenFlagsIQ.IQ_CC_ONLY_NO_RADAR.value

      pt_msgs = fingerprint[1] if ret.flags & VolkswagenFlagsIQ.IQ_MLB_NO_ECAN else ecan_msgs

      if fingerprinted and MLB_MSG_LH_EPS_03 not in pt_msgs:
        ret.flags |= VolkswagenFlagsIQ.IQ_MLB_NO_HCA_EPS.value

      all_msgs = ecan_msgs | fingerprint[1]
      gearbox_seen = any(msg in all_msgs for msg in MLB_GEARBOX_MSGS)
      transmission_ecu = any(fw.ecu == structs.CarParams.Ecu.transmission for fw in car_fw)
      reverse_switch_seen = MLB_MSG_GATEWAY_05 in fingerprint[1]
      if fingerprinted and not gearbox_seen and not transmission_ecu and reverse_switch_seen:
        ret.transmissionType = TransmissionType.manual

    elif ret.flags & (VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO):
      if ret.flags & VolkswagenFlags.MEB:
        safety_configs = [get_safety_config(structs.CarParams.SafetyModel.volkswagenMeb)]
      else:
        safety_configs = [get_safety_config(structs.CarParams.SafetyModel.volkswagenMqbEvo)]

      if ret.flags & VolkswagenFlags.MEB_GEN2:
        safety_configs[0].safetyParam |= VolkswagenSafetyFlags.ALT_CRC_VARIANT_1.value
      if ret.flags & VolkswagenFlags.MQB_EVO:
        safety_configs[0].safetyParam |= VolkswagenSafetyFlags.NO_GAS_OFFSET.value

      ret.enableBsm = 0x24C in fingerprint[0]
      ret.transmissionType = TransmissionType.direct
      ret.steerControlType = structs.CarParams.SteerControlType.curvatureDEPRECATED
      ret.steerAtStandstill = True

      if any(msg in fingerprint[1] for msg in (0x520, 0x86, 0xFD, 0x13D)):
        ret.networkLocation = NetworkLocation.gateway
      else:
        ret.networkLocation = NetworkLocation.fwdCamera

      if ret.networkLocation == NetworkLocation.gateway:
        ret.radarUnavailable = False

      if ret.networkLocation == NetworkLocation.fwdCamera:
        ret.flags |= VolkswagenFlags.DISABLE_RADAR.value
        safety_configs[0].safetyParam |= VolkswagenSafetyFlags.DISABLE_RADAR.value

      if ret.flags & VolkswagenFlags.MQB_EVO and 0x30B in fingerprint[0]:
        ret.flags |= VolkswagenFlags.KOMBI_PRESENT.value
      if 0x25D in fingerprint[0]:
        ret.flags |= VolkswagenFlags.STOCK_KLR_PRESENT.value
      if all(msg in fingerprint[1] for msg in (0x462, 0x463, 0x464)):
        ret.flags |= VolkswagenFlags.STOCK_PSD_PRESENT.value
      if 0x464 in fingerprint[0]:
        ret.flags |= VolkswagenFlags.STOCK_PSD_06_PRESENT.value
      if 0x6B2 in fingerprint[0]:
        ret.flags |= VolkswagenFlags.STOCK_DIAGNOSE_01_PRESENT.value
      if 0x3DC in fingerprint[0]:
        ret.flags |= VolkswagenFlags.ALT_GEAR.value

    else:
      safety_configs = [get_safety_config(structs.CarParams.SafetyModel.volkswagen)]
      ret.enableBsm = 0x30F in fingerprint[0]

      if 0xAD in fingerprint[0] or docs:
        ret.transmissionType = TransmissionType.automatic
      elif 0x187 in fingerprint[0]:
        ret.transmissionType = TransmissionType.direct
      else:
        ret.transmissionType = TransmissionType.manual

      if any(msg in fingerprint[1] for msg in (0x40, 0x86, 0xB2, 0xFD)):
        ret.networkLocation = NetworkLocation.gateway
      else:
        ret.networkLocation = NetworkLocation.fwdCamera

      if 0x126 in fingerprint[2]:
        ret.flags |= VolkswagenFlags.STOCK_HCA_PRESENT.value
      if 0x6B8 in fingerprint[0]:
        ret.flags |= VolkswagenFlags.KOMBI_PRESENT.value

      has_acc = 0x122 in fingerprint[0] or 0x12E in fingerprint[0]
      if not has_acc:
        has_radar = 0x117 in fingerprint[0]
        if has_radar:
          ret.flags |= VolkswagenFlagsIQ.IQ_CC_ONLY.value
        else:
          ret.flags |= VolkswagenFlagsIQ.IQ_CC_ONLY_NO_RADAR.value

    ret.steerLimitTimer = 0.4
    if ret.flags & VolkswagenFlags.PQ:
      ret.steerActuatorDelay = 0.2
      ret.longitudinalTuning.kf = 1.2
      ret.longitudinalTuning.kpBP = [0.]
      ret.longitudinalTuning.kpV = [.45]
      ret.longitudinalTuning.kiBP = [0.]
      ret.longitudinalTuning.kiV = [.69]
      ret.longitudinalActuatorDelay = 0.6
      if pq_direct_pla:
        ret.steerControlType = structs.CarParams.SteerControlType.angle
        ret.steerAtStandstill = bool(joystick_mode)
      else:
        CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)
    elif ret.flags & VolkswagenFlags.MLB:
      ret.steerActuatorDelay = 0.2
      if angle_lat_enabled:
        ret.steerControlType = structs.CarParams.SteerControlType.angle
        ret.steerAtStandstill = bool(joystick_mode)
      else:
        if toggle:
          ret.flags |= _module_missing_flags(_params)
        CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)
    elif ret.flags & (VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO):
      ret.steerActuatorDelay = 0.3
    else:
      ret.steerActuatorDelay = 0.1
      if toggle and _alc_mqb_direct_unlocked():
        alc_1_param = mqb_alc_safety_param(ret.wheelbase, ret.steerRatio)
        mqb_direct_pla = alc_1_param != 0 and angle_lat_enabled and _alc_mqb_direct_pla()
        if mqb_direct_pla:
          ret.flags |= VolkswagenFlagsIQ.IQ_MQB_DIRECT_PLA.value
          mqb_safety_param = VolkswagenSafetyFlags.MQB_DIRECT_PLA.value | alc_1_param
        else:
          ret.flags |= _angle_refusal_flags(alc_1_param, _params)
      if mqb_direct_pla:
        ret.steerControlType = structs.CarParams.SteerControlType.angle
        ret.steerAtStandstill = bool(joystick_mode)
      else:
        CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    if ret.flags & VolkswagenFlags.MEB:
      ret.longitudinalActuatorDelay = 0.5
      ret.radarDelay = 0.8
      ret.longitudinalTuning.kiBP = [0., 30.]
      ret.longitudinalTuning.kiV = [0.4, 0.]
      ret.startingState = True
      ret.startAccel = 0.8
      ret.vEgoStarting = 0.5

    ret.alphaLongitudinalAvailable = ret.networkLocation == NetworkLocation.gateway or docs or bool(ret.flags & VolkswagenFlags.DISABLE_RADAR)

    if ret.flags & VolkswagenFlags.MLB and ret.flags & (VolkswagenFlagsIQ.IQ_CC_ONLY | VolkswagenFlagsIQ.IQ_CC_ONLY_NO_RADAR):
      ret.alphaLongitudinalAvailable = False
      alpha_long = False

    if ret.flags & VolkswagenFlagsIQ.IQ_PQ_LOWLINE and fingerprint[1]:
      ret.alphaLongitudinalAvailable = False
      alpha_long = False

    if ret.flags & VolkswagenFlagsIQ.IQ_PQ_BUS0_ONLY:
      ret.alphaLongitudinalAvailable = False
      alpha_long = False

    if alpha_long:
      ret.openpilotLongitudinalControl = True
      safety_configs[0].safetyParam |= VolkswagenSafetyFlags.LONG_CONTROL.value
      safety_configs[0].safetyParam |= VolkswagenSafetyFlags.ALLOW_LONG_ACCEL_WITH_GAS_PRESSED.value
      if ret.transmissionType == TransmissionType.manual:
        ret.minEnableSpeed = 4.5

    unsupported_radar_overlay = (VolkswagenFlags.PQ | VolkswagenFlags.MLB | VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO |
                                 VolkswagenFlags.DISABLE_RADAR | VolkswagenFlagsIQ.IQ_CC_ONLY | VolkswagenFlagsIQ.IQ_CC_ONLY_NO_RADAR)
    if (ret.openpilotLongitudinalControl and
        ret.networkLocation == NetworkLocation.gateway and not (ret.flags & unsupported_radar_overlay) and
        all(address in fingerprint[2] for address in (0x122, 0x12E)) and
        all(address in fingerprint[0] for address in (0x120, 0x12B))):
      safety_configs[0].safetyParam |= VolkswagenSafetyFlags.MQB_RADAR_STANDBY.value

    if mqb_safety_param:
      safety_configs[0].safetyParam |= mqb_safety_param

    if candidate == CAR.PORSCHE_MACAN_MK1:
      ret.steerActuatorDelay = 0.07

    if candidate in (CAR.VOLKSWAGEN_PASSAT_B7, CAR.SEAT_ALHAMBRA_MK1) and not ret.flags & VolkswagenFlagsIQ.IQ_PQ_BUS0_ONLY:
      ret.flags |= VolkswagenFlagsIQ.IQ_PQ_ACC_FTS_EPB.value
      safety_configs[0].safetyParam |= VolkswagenSafetyFlags.PQ_ACC_FTS_EPB.value

    ret.pcmCruise = not ret.openpilotLongitudinalControl
    ret.stopAccel = -0.55
    ret.autoResumeSng = ret.minEnableSpeed == -1
    if _params.get_bool("AllowLateralWhenLongUnavailable") and _params.get_bool("AolEnabled"):
      safety_configs[0].safetyParam |= VolkswagenSafetyFlags.LATERAL_WHEN_CRUISE_FAULTED.value

    CAN = CanBus(fingerprint=fingerprint)
    if CAN.pt >= 4:
      safety_configs.insert(0, get_safety_config(structs.CarParams.SafetyModel.noOutput))
    ret.safetyConfigs = safety_configs

    return ret

  @staticmethod
  def identify_car(CP: structs.CarParams, can_recv, can_send) -> bool:
    CarInterface.pq_eps_pla_proven = False
    CarInterface.pq_eps_silent = False
    params = Params()
    latched = latch_angle_toggle(params)
    if not (CP.flags & VolkswagenFlags.PQ and CP.flags & (VolkswagenFlagsIQ.IQ_PQ_DIRECT_PLA | VolkswagenFlagsIQ.IQ_PQ_EPS_UNPROVEN)):
      return latched
    status, version, CarInterface.pq_eps_silent = _read_pq_eps(params, can_recv, can_send, PQ_EPS_WAIT_WINDOW)
    CarInterface.pq_eps_pla_proven = status == "pla" and version == PQ_DIRECT_PLA_EPS_VERSION
    return True

  @staticmethod
  def pre_init(CP: structs.CarParams, CP_IQ: structs.IQCarParams, can_recv, can_send):
    angle_toggle_on = CP.flags & (VolkswagenFlagsIQ.IQ_PQ_DIRECT_PLA | VolkswagenFlagsIQ.IQ_ANGLE_MODULE_MISSING |
                                  VolkswagenFlagsIQ.IQ_ANGLE_UNSUPPORTED | VolkswagenFlagsIQ.IQ_PQ_EPS_UNPROVEN)
    if not (CP.flags & VolkswagenFlags.PQ) or (CP.flags & VolkswagenFlagsIQ.IQ_PQ_TIMEBOMB) or angle_toggle_on:
      return
    params = Params()
    if params.get_bool("VwPqEpsPatched"):
      return
    status, version, _ = _read_pq_eps(params, can_recv, can_send)
    # 3502 stays out of this persistent flag: it only ever stood for the 2501/3501 timer patch.
    if status == "patched" and version in ("2501", "3501"):
      params.put_bool("VwPqEpsPatched", True)

  @staticmethod
  def init(CP: structs.CarParams, CP_IQ: structs.IQCarParams, can_recv, can_send):
    if CP.openpilotLongitudinalControl and (CP.flags & VolkswagenFlags.DISABLE_RADAR):
      RADAR_DISABLE_STATE["error"] = False
      if CP.flags & (VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO):
        if CarInterface._is_engine_state_allowed_meb(can_recv):
          carlog.warning("VW MEB/MQBevo: disabling radar for longitudinal control")
          if not CarInterface._radar_communication_control(CP, can_recv, can_send):
            RADAR_DISABLE_STATE["error"] = True
        else:
          RADAR_DISABLE_STATE["error"] = True
          carlog.warning("VW MEB/MQBevo: radar cannot be disabled — engine is on")

  @staticmethod
  def deinit(CP: structs.CarParams, can_recv, can_send):
    if CP.openpilotLongitudinalControl and (CP.flags & VolkswagenFlags.DISABLE_RADAR):
      if CP.flags & (VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO):
        CarInterface._radar_communication_control(CP, can_recv, can_send, disable=False)

  @staticmethod
  def _radar_communication_control(CP, can_recv, can_send, disable=True) -> bool:
    bus = CanBus(CP).pt
    addr_radar = 0x757
    addr_diag = 0x700
    vw_rx_offset = 0x6A

    tp_req       = bytes([uds.SERVICE_TYPE.TESTER_PRESENT, 0x00])
    tp_resp      = bytes([uds.SERVICE_TYPE.TESTER_PRESENT + 0x40, 0x00])
    ext_diag_req  = bytes([uds.SERVICE_TYPE.DIAGNOSTIC_SESSION_CONTROL, uds.SESSION_TYPE.EXTENDED_DIAGNOSTIC])
    ext_diag_resp = bytes([uds.SERVICE_TYPE.DIAGNOSTIC_SESSION_CONTROL + 0x40, uds.SESSION_TYPE.EXTENDED_DIAGNOSTIC])
    flash_req    = bytes([uds.SERVICE_TYPE.DIAGNOSTIC_SESSION_CONTROL, uds.SESSION_TYPE.PROGRAMMING])
    empty_resp   = b''

    txt = "disable" if disable else "enable"

    for attempt in range(3):
      try:
        if disable:
          query = IsoTpParallelQuery(can_send, can_recv, bus, [(addr_radar, None)],
                                     [tp_req], [tp_resp], vw_rx_offset, functional_addrs=[addr_diag])
          if not query.get_data(0.5):
            carlog.warning(f"VW radar {txt}: TesterPresent no response on attempt {attempt + 1}")
            continue

          query = IsoTpParallelQuery(can_send, can_recv, bus, [(addr_radar, None)],
                                     [ext_diag_req], [ext_diag_resp], vw_rx_offset)
          if not query.get_data(0.5):
            carlog.warning(f"VW radar {txt}: ExtendedDiagSession no response on attempt {attempt + 1}")
            continue

          query = IsoTpParallelQuery(can_send, can_recv, bus, [(addr_radar, None)],
                                     [flash_req], [empty_resp], vw_rx_offset)
          query.get_data(0)
          carlog.warning(f"VW radar {txt}: programming session sent on attempt {attempt + 1}")

        return True

      except Exception as e:
        carlog.error(f"VW radar {txt}: exception on attempt {attempt + 1}: {repr(e)}")
        continue

    carlog.error(f"VW radar {txt}: all attempts failed")
    return False

  @staticmethod
  def _is_engine_state_allowed_meb(can_recv, timeout: float = 0.5) -> bool:
    end_time = time.monotonic() + timeout
    while time.monotonic() < end_time:
      packets = can_recv(wait_for_one=True) or []
      for packet in packets:
        for msg in packet:
          if msg.address != 0x14C:
            continue
          engine_on = bool((msg.dat[9] >> 5) & 0x01)
          if engine_on:
            carlog.warning(f"VW radar disable: engine is on, skipping")
            return False
          else:
            carlog.warning(f"VW radar disable: engine is off, proceeding")
            return True
    carlog.warning("VW radar disable: Motor_54 not seen within timeout, assuming allowed")
    return True

  @staticmethod
  def _get_params_iq(stock_cp: structs.CarParams, ret: structs.IQCarParams, candidate, fingerprint: dict[int, dict[int, int]], car_fw: list[structs.CarParams.CarFw], alpha_long: bool, is_release_iq: bool, docs: bool) -> structs.IQCarParams:
    ret.longitudinalStoppingSpeedOverride = get_longitudinal_stopping_speed_override(candidate, stock_cp.flags)
    override_excluded_platforms = VolkswagenFlags.MLB | VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO
    ret.longActiveWithGasOverride = alpha_long and not bool(stock_cp.flags & override_excluded_platforms)
    if not stock_cp.flags & (VolkswagenFlags.PQ | VolkswagenFlags.MLB):
      actuation = ret.longitudinalActuation
      actuation.jerkControl = actuation.JerkControl.nativeAsymmetric
      actuation.comfortBand = actuation.ComfortBand.asymmetric
      actuation.maxJerkUp = actuation.maxJerkDown = 5.0
    return ret
