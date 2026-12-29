"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import json
import math
import time
from dataclasses import dataclass
from typing import Any
from collections.abc import Callable

from iqpilot.cereal import car

from iqpilot.common.boot_phase import mark as boot_phase
from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog, ForwardingHandler

from iqdbc.car import gen_empty_fingerprint, structs
from iqdbc.car.can_definitions import CanData, CanRecvCallable, CanSendCallable
from iqdbc.car.carlog import carlog
from iqdbc.car.fingerprints import MIGRATION
from iqdbc.car.fw_versions import ObdCallback
from iqdbc.car.car_helpers import get_car, interfaces
from iqdbc.car.interfaces import CarInterfaceBase
from iqpilot.sab import apply_aol_experience_flags, apply_aol_brand_overrides
from iqpilot.talos.car import helpers as iqpilot_interfaces
from iqpilot.talos.car.helpers import convert_to_capnp

BENCH_CAN_WAIT_S = 0.25


def stored_car(cp_bytes) -> tuple[str, str]:
  if not cp_bytes:
    return "", ""
  try:
    with car.CarParams.from_bytes(cp_bytes) as cp:
      return cp.brand, cp.carFingerprint
  except Exception:
    cloudlog.exception("card: unreadable stored CarParams")
    return "", ""


def known_car(cp_bytes) -> str:
  brand, fingerprint = stored_car(cp_bytes)
  return "" if brand == "mock" else MIGRATION.get(fingerprint, fingerprint)


def forget_values_of_another_car(params, prev_cp, CP) -> None:
  if not CP.carFingerprint or CP.brand == "mock":
    return
  before = known_car(prev_cp) or known_car(params.get("CarParamsPrevRoute"))
  if before and before != CP.carFingerprint:
    params.remove("IQSteerDelayCache")
    params.remove("LiveTorqueParameters")


def can_comm_callbacks(logcan, sendcan) -> tuple[CanRecvCallable, CanSendCallable]:
  import iqpilot.cereal.messaging as messaging
  from iqpilot.talos.pandad import can_list_to_can_capnp

  def can_recv(wait_for_one: bool = False) -> list[list[CanData]]:
    ret = []
    for can in messaging.drain_sock(logcan, wait_for_one=wait_for_one):
      ret.append([CanData(msg.address, msg.dat, msg.src) for msg in can.can])
    return ret

  def can_send(msgs: list[CanData]) -> None:
    sendcan.send(can_list_to_can_capnp(msgs, msgtype='sendcan'))

  return can_recv, can_send


@dataclass
class CardInit:
  CI: CarInterfaceBase
  RI: Any
  CP: Any
  CP_IQ: structs.IQCarParams
  CP_IQ_capnp: Any
  cp_bytes: bytes
  cp_iq_bytes: bytes
  controller_available: bool
  stock_autosteer_standby: bool
  is_metric: bool
  joystick_debug_mode: bool
  experimental_mode: bool
  can_callbacks: tuple[CanRecvCallable, CanSendCallable]
  params: Any


def obd_callback(params: Params) -> ObdCallback:
  def set_obd_multiplexing(obd_multiplexing: bool):
    if params.get_bool("ObdMultiplexingEnabled") != obd_multiplexing:
      cloudlog.warning(f"Setting OBD multiplexing to {obd_multiplexing}")
      params.remove("ObdMultiplexingChanged")
      params.put_bool("ObdMultiplexingEnabled", obd_multiplexing)
      params.get_bool("ObdMultiplexingChanged", block=True)
      cloudlog.warning("OBD multiplexing set successfully")
  return set_obd_multiplexing


def bench_mock_car(is_release: bool, is_release_iq: bool) -> CarInterfaceBase:
  CarInterface = interfaces["MOCK"]
  fingerprints = gen_empty_fingerprint()
  CP = CarInterface.get_params("MOCK", fingerprints, [], False, is_release, docs=False)
  CP.fingerprintSource = structs.CarParams.FingerprintSource.fixed
  CP_IQ = CarInterface.get_params_iq(CP, "MOCK", fingerprints, [], False, is_release_iq, docs=False)
  return CarInterface(CP, CP_IQ)


def learned_factor_attrs(CI) -> tuple[str, ...]:
  if CI.CC is None:
    return ()
  return tuple(attr for attr in ("gasfactor", "windfactor") if hasattr(CI.CC, attr))


def stored_learned_factors(params) -> dict:
  stored = params.get("IQLongLearnedFactors")
  if isinstance(stored, bytes | str):
    try:
      stored = json.loads(stored)
    except ValueError:
      stored = None
  return stored if isinstance(stored, dict) else {}


def seed_learned_factors(CI, CP, params) -> None:
  attrs = learned_factor_attrs(CI)
  if not attrs:
    return
  factors = stored_learned_factors(params).get(str(CP.carFingerprint), {})
  for attr in attrs:
    value = factors.get(attr)
    if isinstance(value, int | float) and math.isfinite(value):
      setattr(CI.CC, attr, float(value))


def save_learned_factors(CI, CP, params) -> None:
  attrs = learned_factor_attrs(CI)
  if not attrs:
    return
  stored = stored_learned_factors(params)
  stored[str(CP.carFingerprint)] = {attr: float(getattr(CI.CC, attr)) for attr in attrs}
  params.put_nonblocking("IQLongLearnedFactors", stored)


def wait_for_can(recv_one: Callable[[], int], params, monotonic: Callable[[], float] = lambda: time.monotonic()) -> bool:
  print("Waiting for CAN messages...")
  deadline = monotonic() + BENCH_CAN_WAIT_S
  while True:
    if recv_one() > 0:
      return True
    if monotonic() > deadline and params.get_bool("DevBenchIgnitionActive"):
      return False


def fast_fingerprint_inputs(params) -> tuple[dict | None, structs.CarParamsT | None]:
  record = params.get("CarFingerprintPersistent")
  raw = params.get("CarParamsPersistent")
  if not isinstance(record, dict) or raw is None:
    return None, None
  try:
    with car.CarParams.from_bytes(raw) as persistent:
      return record, persistent.as_builder()
  except Exception:
    cloudlog.exception("card: unreadable CarParamsPersistent, fingerprinting in full")
    return None, None


def run_optional_pre_init(CI, CP, CP_IQ, can_callbacks) -> None:
  pre_init = getattr(CI, "pre_init", None)
  if callable(pre_init):
    pre_init(CP, CP_IQ, *can_callbacks)


def initialize(params, can_callbacks: tuple[CanRecvCallable, CanSendCallable], recv_one: Callable[[], int],
               num_pandas: Callable[[], int], CI=None, RI=None) -> CardInit:
  is_release = params.get_bool("IsReleaseBranch")
  is_release_iq = params.get_bool("IsReleaseIqBranch")

  if CI is None and not wait_for_can(recv_one, params):
    cloudlog.warning("card: bench ignition and no CAN on the bus; running the mock car")
    CI = bench_mock_car(is_release, is_release_iq)
    RI = interfaces[CI.CP.carFingerprint].RadarInterface(CI.CP, CI.CP_IQ)

  if CI is None:
    alpha_long_allowed = params.get_bool("AlphaLongitudinalEnabled")
    panda_count = num_pandas()

    cached_params = None
    cached_params_raw = params.get("CarParamsCache")
    if cached_params_raw is not None:
      with car.CarParams.from_bytes(cached_params_raw) as _cached_params:
        cached_params = _cached_params

    fixed_fingerprint = (params.get("CarPlatformBundle") or {}).get("platform", None)
    if fixed_fingerprint and fixed_fingerprint not in interfaces:
      cloudlog.warning(f"card: stored car selection {fixed_fingerprint} is not a known platform, ignoring it")
      fixed_fingerprint = None
    init_params_list_iq = iqpilot_interfaces.initialize_params(params)

    fast_record, persistent_params = fast_fingerprint_inputs(params)

    boot_phase("card: fingerprinting")
    fingerprint_start = time.monotonic()
    CI = get_car(*can_callbacks, obd_callback(params), alpha_long_allowed, is_release, panda_count, cached_params,
                 fixed_fingerprint, init_params_list_iq, is_release_iq, fast_record=fast_record, persistent_params=persistent_params,
                 record_sink=lambda record: params.put_nonblocking("CarFingerprintPersistent", record), identify_car_hardware=True)
    path = "fast" if getattr(CI, "fast_fingerprinted", False) else "full"
    boot_phase(f"card: fingerprinted {path} {CI.CP.carFingerprint} {CI.CP.fingerprintSource} in {time.monotonic() - fingerprint_start:.2f}s")
    iqpilot_interfaces.apply_iq_car_config(CI, params)
    RI = interfaces[CI.CP.carFingerprint].RadarInterface(CI.CP, CI.CP_IQ)
    CP = CI.CP
    CP_IQ = CI.CP_IQ

    params.put_bool("FirmwareQueryDone", True)
  else:
    CP, CP_IQ = CI.CP, CI.CP_IQ

  CP.alternativeExperience = 0
  apply_aol_experience_flags(CP, CP_IQ, params)
  apply_aol_brand_overrides(CP, CP_IQ, params)

  stock_autosteer_standby = CP.brand == "tesla" and params.get_bool("TeslaStockAutosteerActive")
  iqpilot_enabled_toggle = (params.get_bool("OpenpilotEnabledToggle") and not params.get_bool("DashcamMode") and
                              not stock_autosteer_standby)
  run_optional_pre_init(CI, CP, CP_IQ, can_callbacks)
  controller_available = CI.CC is not None and iqpilot_enabled_toggle and not CP.dashcamOnly
  CP.passive = not controller_available or CP.dashcamOnly
  if CP.passive:
    safety_config = structs.CarParams.SafetyConfig()
    safety_config.safetyModel = structs.CarParams.SafetyModel.noOutput
    CP.safetyConfigs = [safety_config]

  if CP.secOcRequired:
    try:
      with open("/cache/params/SecOCKey") as f:
        user_key = f.readline().strip()
        if len(user_key) == 32:
          params.put("SecOCKey", user_key)
    except Exception:
      pass

    secoc_key = params.get("SecOCKey")
    if secoc_key is not None:
      saved_secoc_key = bytes.fromhex(secoc_key.strip())
      if len(saved_secoc_key) == 16:
        CP.secOcKeyAvailable = True
        CI.CS.secoc_key = saved_secoc_key
        if controller_available:
          CI.CC.secoc_key = saved_secoc_key
      else:
        cloudlog.warning("Saved SecOC key is invalid")

  if controller_available:
    seed_learned_factors(CI, CP, params)

  prev_cp = params.get("CarParamsPersistent")
  forget_values_of_another_car(params, prev_cp, CP)
  if prev_cp is not None and stored_car(prev_cp)[0] != "mock":
    params.put("CarParamsPrevRoute", prev_cp)

  cp_bytes = CP.to_bytes()
  params.put("CarParams", cp_bytes)
  boot_phase("card: CarParams written")
  params.put_nonblocking("CarParamsCache", cp_bytes)
  params.put_nonblocking("CarParamsPersistent", cp_bytes)

  CP_IQ_capnp = convert_to_capnp(CP_IQ)
  cp_iq_bytes = CP_IQ_capnp.to_bytes()
  params.put("IQCarParams", cp_iq_bytes)
  params.put_nonblocking("IQCarParamsCache", cp_iq_bytes)
  params.put_nonblocking("IQCarParamsPersistentV2", cp_iq_bytes)

  iqpilot_interfaces.log_fingerprint(CP)

  return CardInit(CI=CI, RI=RI, CP=CP, CP_IQ=CP_IQ, CP_IQ_capnp=CP_IQ_capnp, cp_bytes=cp_bytes, cp_iq_bytes=cp_iq_bytes,
                  controller_available=controller_available, stock_autosteer_standby=stock_autosteer_standby,
                  is_metric=params.get_bool("IsMetric"), joystick_debug_mode=params.get_bool("JoystickDebugMode"),
                  experimental_mode=params.get_bool("AlphaLongitudinalEnabled"),
                  can_callbacks=can_callbacks, params=params)


def native_start(send_sendcan: Callable[[bytes], None]) -> CardInit:
  import iqpilot.cereal.messaging as messaging
  from iqpilot.talos.pandad import can_list_to_can_capnp
  from iqdbc.car.can_definitions import CanData

  carlog.addHandler(ForwardingHandler(cloudlog))
  can_sock = messaging.sub_sock('can', timeout=20)
  sm = messaging.SubMaster(['pandaStates'])

  def can_recv(wait_for_one: bool = False) -> list[list[CanData]]:
    ret = []
    for can in messaging.drain_sock(can_sock, wait_for_one=wait_for_one):
      ret.append([CanData(msg.address, msg.dat, msg.src) for msg in can.can])
    return ret

  def can_send(msgs: list[CanData]) -> None:
    send_sendcan(can_list_to_can_capnp(msgs, msgtype='sendcan'))

  params = Params()
  return initialize(params, (can_recv, can_send), lambda: len(messaging.recv_one_retry(can_sock).can),
                    lambda: len(messaging.recv_one_retry(sm.sock['pandaStates']).pandaStates))


def helper_start(send_sendcan: Callable[[bytes], None]):
  from iqpilot.talos.car.card_init_helper import RecordingParams
  import iqpilot.cereal.messaging as messaging
  from iqpilot.talos.pandad import can_list_to_can_capnp

  carlog.addHandler(ForwardingHandler(cloudlog))
  can_sock = messaging.sub_sock('can', timeout=20)
  sm = messaging.SubMaster(['pandaStates'])
  pub = messaging.pub_sock('sendcan')
  can_recv, can_send = can_comm_callbacks(can_sock, pub)
  recorder = RecordingParams(Params())
  handle = initialize(recorder, (can_recv, can_send), lambda: len(messaging.recv_one_retry(can_sock).can),
                      lambda: len(messaging.recv_one_retry(sm.sock['pandaStates']).pandaStates))
  return handle, recorder
