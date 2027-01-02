"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import os
os.environ.setdefault("XDG_CACHE_HOME", "/data/.cache")
import sys
import time

from iqpilot.system.hardware import TICI

os.environ.setdefault("GMMU", "0")
from iqpilot.talos.iqmodeld.egpu_helpers import apply_dock_power_limit
apply_dock_power_limit()
if TICI:
  os.environ.setdefault("DEV", "MSM:IR3")
else:
  os.environ.setdefault("DEV", "CPU")

import numpy as np
from setproctitle import setproctitle

import iqpilot.cereal.messaging as messaging
from iqpilot.cereal import car, log
from iqpilot.cereal.messaging import SubMaster
from iqpilot.cereal.services import SERVICE_LIST

from iqpilot.common.utils import mem_available_mb
from iqpilot.common.params import Params
from iqpilot.common.realtime import DT_MDL
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.controls.lib.action_engine import ActionEngine
from iqpilot.system import crashcap

from iqpilot.common.steer_delay import lateral_action_delay
from iqpilot.talos.iqmodeld.camera import CalibrationAtlas
from iqpilot.talos.iqmodeld.camera_ingress import CameraIngress, FrameDropMeter
from iqpilot.talos.iqmodeld.driving_action import (
  DESIRE_LEN, LAT_SMOOTH_SECONDS, LONG_SMOOTH_SECONDS, get_action_from_model,
)
from iqpilot.talos.iqmodeld.egpu_sched import MODEL_CORE, CpuBudgetGuard, enter_realtime, enter_setup
from iqpilot.talos.iqmodeld.egpu_helpers import (
  NATIVE_FIELD, egpu_native_path, egpu_present_consented, egpu_selected, free_dock_lock, quarantine_artifact, resolve_backend,
  usbgpu_present,
)
from iqpilot.talos.iqmodeld.dock_models import DockModelChanged, DockModelNotListed, listed_size, read_listed
from iqpilot.talos.iqmodeld.egpu_model import resolve_egpu_model
from iqpilot.talos.iqmodeld.egpu_helpers import DockWatch
from iqpilot.talos.iqmodeld.aux_inputs import AuxModelInputs, nav_geometry_contract
from iqpilot.talos.iqmodeld.iqmodel_io import publish_outputs
from iqpilot.talos.iqmodeld.egpu_policy import EgpuOutputInvalid, EgpuPipeline, EgpuPipelineError, make_big_channel_payload
from iqpilot.talos.iqmodeld.egpu_helpers import EgpuDockTelemetry
from iqpilot.talos.iqmodeld.messaging import (
  LANE_CHANGE_GATE_SERVICE, DrivePacketMemory, populate_drive_messages, populate_odometry_message, update_lane_change_messages,
)
from iqpilot.talos.iqmodeld.metadata import Meta20hz
from iqpilot.talos.iqmodeld.model_channel import BIG_CHANNEL, ModelChannel
from iqpilot.talos.iqmodeld.egpu_policy import BEHAVIOR_COND_INPUT, ModelBehaviorFeed, ModelFidxFeed, StatefulPolicyRunner
from iqpilot.talos.iqmodeld.model_warp import FrameWarp
from iqpilot.talos.iqmodeld.parser import PhaseParser

PROCESS_NAME = "iqpilot.talos.iqmodeld.iqegpumodeld"

PRESENCE_POLL_S = 5.0
DOCK_POLL_FRAMES = 20
LINK_UP_TIMEOUT_S = 10.0
SETUP_EXIT_AFTER = 3
MIN_LOAD_AVAIL_MB = 350
MEMORY_WAIT_S = 90.0
SETUP_RETRY_BASE_S = 3.0
SETUP_RETRY_MAX_S = 30.0
MAX_INVALID_STREAK = 20
STATE_GAP_RESET_FRAMES = 20
STATEFUL_WARMUP_FRAMES = 128
DOCK_MIN_SUPPLY_MV = 5000
DOCK_POWER_STABLE_POLLS = 4
DOCK_POWER_POLL_S = 0.1
DOCK_POWER_TIMEOUT_S = 30.0


class DockBusy(RuntimeError):
  pass


def restart_for_recovery(params: Params, reason: str) -> None:
  cloudlog.error(f"iqegpumodeld recovering by restart: {reason}")
  params.put("UsbGpuLastError", reason[:512])
  params.put_bool("UsbGpuReady", False)
  params.put_bool("UsbGpuFailed", True)
  sys.exit(1)


def park(reason: str) -> None:
  cloudlog.warning(f"iqegpumodeld parked: {reason}")
  params = Params()
  params.put_bool("UsbGpuFailed", True)
  params.put("UsbGpuLastError", reason[:512])
  while True:
    time.sleep(1)


def _rest_after_failure(params: Params) -> None:
  if params.get_bool("UsbGpuFailed"):
    _clear_ready(params)
    park(params.get("UsbGpuLastError") or "the dock failed earlier in this drive")


def _announce_load(params: Params) -> None:
  params.put_bool("UsbGpuLoading", not params.get_bool("UsbGpuFailed"))


def _wait_for_egpu(params: Params) -> None:
  was_absent = False
  while not usbgpu_present():
    if not was_absent:
      was_absent = True
      params.put_bool("UsbGpuPresent", False)
      params.put_bool("UsbGpuLoading", False)
      params.put("UsbGpuLastError", "eGPU dock not detected; check its USB cable and power")
    time.sleep(PRESENCE_POLL_S)
  params.put_bool("UsbGpuPresent", True)
  if was_absent:
    _announce_load(params)
  try:
    from iqpilot.system.hardware.egpu_dock.flash import link_up
  except Exception:
    return
  deadline = time.monotonic() + LINK_UP_TIMEOUT_S
  while time.monotonic() < deadline:
    try:
      if link_up():
        break
    except Exception:
      return
    time.sleep(0.5)
  _wait_for_dock_power(params)


def dock_power_ready(reading) -> bool:
  voltage, _current, fault = reading
  return int(voltage) >= DOCK_MIN_SUPPLY_MV and not fault


def _wait_for_dock_power(params: Params) -> None:
  telemetry = EgpuDockTelemetry(None, big=False)
  deadline = time.monotonic() + DOCK_POWER_TIMEOUT_S
  stable = 0
  warned = False
  try:
    while time.monotonic() < deadline:
      try:
        reading = telemetry._read_ina()
      except Exception:
        return
      if reading is None:
        return
      stable = stable + 1 if dock_power_ready(reading) else 0
      if stable >= DOCK_POWER_STABLE_POLLS:
        return
      if stable == 0 and not warned:
        warned = True
        cloudlog.warning(f"iqegpumodeld dock supply not ready {reading}; waiting for a stable 5V rail")
        params.put("UsbGpuLastError", f"dock supply not ready (voltage={reading[0]}mV fault={reading[2]}); waiting")
      time.sleep(DOCK_POWER_POLL_S)
    cloudlog.warning("iqegpumodeld dock supply never stabilised; continuing")
  finally:
    handle = getattr(telemetry, "_asm_usb", None)
    if handle is not None:
      try:
        handle.close()
      except Exception:
        pass


_native_device = None


class NotPrefetched(RuntimeError):
  pass


def _native_dock(firmware_dir: str | None = None):
  global _native_device
  if _native_device is None:
    from iqpilot.talos.iqmodeld.egpu_native import open_native_device
    os.environ.setdefault("IQ_WARP_BACKEND", "meowgrad")
    _native_device = open_native_device(firmware_dir)
  return _native_device


def _clear_ready(params: Params) -> None:
  for key in ("UsbGpuLoading", "UsbGpuCompiled", "UsbGpuReady"):
    params.put_bool(key, False)
  params.put("UsbGpuSetupProgress", "0.0")


def _load_native_infer_fn(path: str, meta: dict, firmware_dir: str, data: bytearray):
  from iqpilot.talos.iqmodeld.egpu_native import load_native_runner
  _wait_for_memory(MIN_LOAD_AVAIL_MB)
  try:
    return load_native_runner(path, meta, _native_dock(firmware_dir), data)
  except RuntimeError as e:
    if "sha" in str(e) or "output_len" in str(e):
      quarantine_artifact(path, str(e))
    raise


def _prefetched_files(meta: dict) -> tuple[str, str, bytearray]:
  from iqpilot.talos.iqmodeld.egpu_native import prepare_firmware_dir
  path = egpu_native_path(meta)
  offered = str((meta.get(NATIVE_FIELD) or {}).get("sha256") or "")
  size = listed_size(meta["key"], offered)
  if not os.path.isfile(path):
    raise NotPrefetched(f"no native eGPU artifact for {meta['key']}; it is fetched while parked")
  try:
    firmware_dir = prepare_firmware_dir(fetch=False)
  except RuntimeError as e:
    raise NotPrefetched(f"{e}; it is fetched while parked") from e
  _wait_for_memory(MIN_LOAD_AVAIL_MB + size // (1 << 20))
  try:
    return path, firmware_dir, read_listed(path, meta["key"], offered)
  except (DockModelChanged, OSError) as e:
    quarantine_artifact(path, str(e))
    raise NotPrefetched(f"{e}; it is fetched again while parked") from e


def _wait_for_memory(need_mb: int) -> None:
  deadline = time.monotonic() + MEMORY_WAIT_S
  avail = mem_available_mb()
  while avail < need_mb and time.monotonic() < deadline:
    cloudlog.warning(f"iqegpumodeld waiting for memory: {avail}MB available, need {need_mb}MB")
    time.sleep(5.0)
    avail = mem_available_mb()
  if avail < need_mb:
    raise RuntimeError(f"insufficient memory to load the dock model: {avail}MB available, need {need_mb}MB")


def _warmup(infer_fn, input_spec: dict, output_len: int) -> float:
  t0 = time.perf_counter()
  if isinstance(infer_fn, StatefulPolicyRunner):
    out = infer_fn.run(np.zeros(input_spec["new_img"][0], dtype=np.uint8), np.zeros(input_spec["desire"][0][0], dtype=np.float32),
                       np.zeros(2, dtype=np.float32), np.zeros(2, dtype=np.float32))
    infer_fn.reset()
  else:
    img = input_spec["img"][0]
    out = infer_fn.run(np.zeros((2, 6, img[2], img[3]), dtype=np.uint8), np.zeros(input_spec["desire_pulse"][0][2], dtype=np.float32),
                       np.zeros(2, dtype=np.float32), np.zeros(2, dtype=np.float32))
  dt = time.perf_counter() - t0
  if out.shape[0] != output_len or not np.isfinite(out).all():
    raise RuntimeError(f"warmup produced invalid output (len={out.shape[0]})")
  return dt


def main(demo: bool = False) -> None:
  cloudlog.warning("iqegpumodeld init")
  cloudlog.bind(daemon=PROCESS_NAME)
  setproctitle(PROCESS_NAME)
  enter_setup()

  params = Params()
  backend = resolve_backend(params.get_bool("IQEmacEnabled"), egpu_selected(params), egpu_present_consented(params))
  if backend != "egpu":
    park(f"backend resolution is {backend!r}, not egpu; refusing to own the big channel")

  channel = ModelChannel(BIG_CHANNEL, create=True)
  if params.get_bool("UsbGpuLoading") and not params.get_bool("UsbGpuFailed"):
    params.put_bool("UsbGpuFailed", True)
    params.put("UsbGpuLastError", "the dock program stopped while it was loading the model")
  _rest_after_failure(params)

  cloudlog.warning("iqegpumodeld waiting for camerad")
  cameras = CameraIngress(None)
  layout = cameras.layout

  _wait_for_egpu(params)
  _rest_after_failure(params)
  _announce_load(params)
  attempt = 0
  opened_dock = False
  while True:
    try:
      meta = resolve_egpu_model(params, allow_refresh=False)
      if meta is None:
        raise NotPrefetched("selected big model is not in the catalog; refresh the catalog while parked or pick another model")
      if meta.get("split"):
        params.put_bool("UsbGpuLoading", False)
        park(f"model {meta['key']} needs the Mac backend; the eGPU runs fused models only")
      cam_size = (int(cameras._primary.width), int(cameras._primary.height))
      native_path, firmware_dir, native_model = _prefetched_files(meta)
      _announce_load(params)
      held = free_dock_lock()
      if held:
        raise DockBusy("eGPU dock is held by another process: " + ", ".join(f"pid {pid} {cmd[:60]}" for pid, cmd in held))
      opened_dock = True
      infer_fn, input_spec = _load_native_infer_fn(native_path, meta, firmware_dir, native_model)
      del native_model
      warp = FrameWarp(cam_size[0], cam_size[1], meta["frame_skip"])
      warm_s = _warmup(infer_fn, input_spec, meta["output_len"])
      break
    except (DockModelNotListed, NotPrefetched) as e:
      _clear_ready(params)
      park(str(e))
    except Exception as e:
      attempt += 1
      params.put_bool("UsbGpuFailed", True)
      params.put_bool("UsbGpuLoading", False)
      subs = "; ".join(f"{type(x).__name__}: {x}" for x in (getattr(e, "exceptions", None) or []))
      params.put("UsbGpuLastError", (f"{e} [{subs}]" if subs else str(e))[:512])
      cloudlog.warning(f"iqegpumodeld setup attempt {attempt} failed: {e}; {subs}; retrying")
      if opened_dock:
        cloudlog.error("iqegpumodeld dock init failed; exiting for a clean restart")
        sys.exit(1)
      if attempt >= SETUP_EXIT_AFTER:
        cloudlog.error(f"iqegpumodeld giving up after {attempt} setup failures; exiting for a clean restart")
        sys.exit(1)
      if not usbgpu_present():
        params.put_bool("UsbHostRepairRequested", True)
        _wait_for_egpu(params)
      time.sleep(min(SETUP_RETRY_MAX_S, SETUP_RETRY_BASE_S * attempt))

  params.put_bool("UsbGpuLoading", False)
  params.put_bool("UsbGpuCompiled", True)
  params.put_bool("UsbGpuReady", True)
  params.put("UsbGpuSetupProgress", "1.0")
  cloudlog.warning(f"iqegpumodeld model: {meta['key']} ({meta['model_name']})")
  cloudlog.warning(f"iqegpumodeld model up (warmup {warm_s * 1e3:.0f}ms, warp on device)")

  _native_dock().set_signal_timeout(3000)
  pipeline = EgpuPipeline(meta, infer_fn)
  aux_inputs = AuxModelInputs(input_spec, geometry_contract=nav_geometry_contract(meta))
  fidx_feed = ModelFidxFeed(params) if "fidx" in input_spec else None
  behavior_feed = ModelBehaviorFeed(params) if BEHAVIOR_COND_INPUT in input_spec else None
  warmup_frames = int(meta.get("warmup_frames") or STATEFUL_WARMUP_FRAMES)
  telemetry_pm = messaging.PubMaster(["egpuDockState"])
  telemetry = EgpuDockTelemetry(telemetry_pm, big=True)
  telemetry_every = max(1, round((1.0 / DT_MDL) / SERVICE_LIST["egpuDockState"].frequency))

  sub = SubMaster(["deviceState", "carState", "roadCameraState", "extrinsicsCalibration",
                   "driverMonitoringState", "carControl", "controlsState", "lateralDelay", "iqNavState", "radarState",
                   LANE_CHANGE_GATE_SERVICE])
  if demo:
    from iqdbc.car.car_helpers import get_demo_car_params
    CP = get_demo_car_params()
  else:
    CP = messaging.log_from_bytes(params.get("CarParams", block=True), car.CarParams)
  long_delay = CP.longitudinalActuatorDelay + LONG_SMOOTH_SECONDS

  parser = PhaseParser()
  memory = DrivePacketMemory()
  desire_logic = ActionEngine()
  frame_meter = FrameDropMeter(20.0)
  warps = CalibrationAtlas()
  prev_action = log.ModelDataV2.Action()
  slices = {k: v for k, v in meta["output_slices"].items() if k != "pad"}

  dock_watch = DockWatch()
  produced = 0
  stats: dict[str, list[float]] = {k: [] for k in ("pull", "warp", "infer", "publish", "loop")}
  iter_count = 0
  skip_count = 0
  invalid_streak = 0
  last_pulled_fid = -1
  last_frame_mono = time.monotonic()
  t_loop = time.perf_counter()
  budget = CpuBudgetGuard() if enter_realtime() else None
  cloudlog.warning(f"iqegpumodeld starting ({'realtime' if budget else 'normal priority'} on core {MODEL_CORE})")

  while True:
    if budget is not None:
      budget.tick()
    frame_pair = cameras.pull()
    t_pull = time.perf_counter()
    if frame_pair is None:
      if time.monotonic() - last_frame_mono > 2.0:
        cloudlog.warning("iqegpumodeld camera stream silent >2s; reconnecting VisionIPC")
        cameras = CameraIngress(None)
        last_frame_mono = time.monotonic()
      continue
    last_frame_mono = time.monotonic()
    main_buf, extra_buf, main_stamp, extra_stamp = frame_pair

    stats["pull"].append(t_pull - t_loop)
    stats["loop"].append(time.perf_counter() - t_loop)
    t_loop = time.perf_counter()
    if last_pulled_fid >= 0 and main_stamp.frame_id > last_pulled_fid + 1:
      skip_count += main_stamp.frame_id - last_pulled_fid - 1
    if pipeline.stateful and last_pulled_fid >= 0 and not 0 <= main_stamp.frame_id - last_pulled_fid <= STATE_GAP_RESET_FRAMES:
      cloudlog.warning(f"iqegpumodeld frame gap {last_pulled_fid}->{main_stamp.frame_id}: resetting model state")
      pipeline.reset_state()
    last_pulled_fid = main_stamp.frame_id
    iter_count += 1
    if iter_count % 200 == 0:
      pcts = {k: {"p50": round(sorted(v)[len(v) // 2] * 1e3, 1),
                  "p90": round(sorted(v)[int(len(v) * 0.9)] * 1e3, 1)}
              for k, v in stats.items() if v}
      cloudlog.event("iqegpu_stats", **pcts, cam_skips=skip_count, window=iter_count)
      msg = " ".join(f"{k}=p50:{v['p50']:.0f}/p90:{v['p90']:.0f}ms" for k, v in pcts.items())
      cloudlog.warning(f"iqegpumodeld stages: {msg} cam_skips={skip_count} over {iter_count}")
      for v in stats.values():
        v.clear()
      skip_count = 0

    if iter_count % DOCK_POLL_FRAMES == 0 and dock_watch.lost(usbgpu_present()):
      restart_for_recovery(params, "eGPU dock disconnected; reopening it")

    sub.update(0)

    v_ego = max(sub["carState"].vEgo, 0.0)
    lat_delay = lateral_action_delay(params, CP, sub["lateralDelay"].lateralDelay) + LAT_SMOOTH_SECONDS
    main_tfm, extra_tfm, live_calib_seen = warps.refresh(sub, layout.main_is_wide, layout.dual_camera)
    dropped_frames, frame_drop_ratio, _ = frame_meter.sample(main_stamp.frame_id)

    traffic = np.zeros(2, dtype=np.float32)
    traffic[int(sub["driverMonitoringState"].isRHD)] = 1
    desire_vec = np.zeros(DESIRE_LEN, dtype=np.float32)
    if 0 <= desire_logic.desire < DESIRE_LEN:
      desire_vec[desire_logic.desire] = 1

    frame_delay = DT_MDL
    action_delay = DT_MDL / 2
    lat_action_t = lat_delay + frame_delay + action_delay
    long_action_t = long_delay + frame_delay + action_delay
    action_t = np.array([lat_action_t, long_action_t], dtype=np.float32)

    aux_inputs.poll()
    aux_extras = aux_inputs.extras()
    if fidx_feed is not None:
      aux_extras = {**aux_extras, "fidx": fidx_feed.next()}
    if behavior_feed is not None:
      aux_extras = {**aux_extras, BEHAVIOR_COND_INPUT: behavior_feed.next()}

    started_at = time.perf_counter()
    t_warp = started_at
    try:
      try:
        warped = warp.run(main_buf, extra_buf, main_tfm, extra_tfm)
      except Exception as e:
        restart_for_recovery(params, f"warp run failed: {e}")
      t_warp = time.perf_counter()
      output = pipeline.run(warped, desire_vec, traffic, action_t, aux_extras)
    except EgpuOutputInvalid as e:
      invalid_streak += 1
      if invalid_streak == 1 or invalid_streak % MAX_INVALID_STREAK == 0:
        cloudlog.warning(f"iqegpumodeld dropping frame {main_stamp.frame_id}: {e} (streak {invalid_streak})")
      if invalid_streak >= MAX_INVALID_STREAK:
        params.put("UsbGpuLastError", f"{e} for {invalid_streak} consecutive frames"[:512])
        params.put_bool("UsbGpuFailed", True)
        cloudlog.error(f"iqegpumodeld output invalid for {invalid_streak} frames; exiting for a clean restart")
        sys.exit(1)
      frame_meter.commit(main_stamp.frame_id)
      continue
    except EgpuPipelineError as e:
      restart_for_recovery(params, str(e))
    except Exception as e:
      restart_for_recovery(params, f"eGPU inference failed: {e}")
    invalid_streak = 0
    t_infer = time.perf_counter()
    stats["warp"].append(t_warp - started_at)
    stats["infer"].append(t_infer - t_warp)
    if pipeline.warm_frames < warmup_frames:
      frame_meter.commit(main_stamp.frame_id)
      continue

    execution_time = time.perf_counter() - started_at
    sliced = {k: output[np.newaxis, sl] for k, sl in slices.items()}
    outputs = parser.parse_vision_outputs(sliced)

    action = get_action_from_model(outputs, prev_action, v_ego, float(lat_action_t), float(long_action_t),
                                   lat_smooth_seconds=meta.get("lat_smooth_seconds"),
                                   lat_active=sub["carControl"].latActive, current_curvature=sub["controlsState"].curvature)
    prev_action = action

    model_msg = messaging.new_message("modelV2")
    driving_msg = messaging.new_message("drivingModelData")
    pose_msg = messaging.new_message("cameraOdometry")
    iq_msg = messaging.new_message("iqDriveModelData")

    populate_drive_messages(
      driving_msg, model_msg, outputs, action, memory,
      main_stamp.frame_id, extra_stamp.frame_id, sub["roadCameraState"].frameId,
      frame_drop_ratio, main_stamp.timestamp_eof, execution_time,
      live_calib_seen, Meta20hz,
    )

    model_msg.modelV2.big = True
    driving_msg.drivingModelData.big = True

    update_lane_change_messages(desire_logic, sub, model_msg.modelV2, driving_msg.drivingModelData, iq_msg.iqDriveModelData)
    publish_outputs(model_msg.modelV2, iq_msg.iqDriveModelData, outputs)

    populate_odometry_message(pose_msg, outputs, main_stamp.frame_id, dropped_frames,
                              main_stamp.timestamp_eof, live_calib_seen)

    channel.write(main_stamp.frame_id, make_big_channel_payload(
      main_stamp.frame_id, live_calib_seen, execution_time, (t_infer - t_warp) * 1e3, {
        "modelV2": model_msg.to_bytes(),
        "drivingModelData": driving_msg.to_bytes(),
        "cameraOdometry": pose_msg.to_bytes(),
        "iqDriveModelData": iq_msg.to_bytes(),
      }))
    stats["publish"].append(time.perf_counter() - t_infer)
    produced += 1
    if produced == 1 or produced % 100 == 0:
      infer_ms = (t_infer - t_warp) * 1e3
      cloudlog.warning(f"iqegpumodeld producing: frame={main_stamp.frame_id} total={execution_time * 1e3:.0f}ms infer={infer_ms:.0f}ms count={produced}")

    if produced % telemetry_every == 0:
      telemetry.send()

    frame_meter.commit(main_stamp.frame_id)


if __name__ == "__main__":
  try:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()
    main(demo=args.demo)
  except KeyboardInterrupt:
    cloudlog.warning("iqegpumodeld got SIGINT")
  except Exception:
    import traceback
    crashcap.capture_exception()
    cloudlog.exception("iqegpumodeld crashed, restarting")
    Params().put("UsbGpuLastError", f"crashed: {traceback.format_exc(limit=8)}"[:512])
    Params().put_bool("UsbGpuFailed", True)
    sys.exit(1)
