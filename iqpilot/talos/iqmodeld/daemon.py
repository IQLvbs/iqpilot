#!/usr/bin/env python3
from __future__ import annotations

import os
import queue
import sys
import time
from dataclasses import dataclass
from typing import Any

from iqpilot.system.manager.early_ui import EARLY_MODEL_PID, exit_status, record_exit
from iqpilot.talos.iqmodeld.model_load import LOAD_CORES, MODEL_CORE, cpu_online, EarlyModelLoad, load_model_runner as _load_model_runner, load_on_cores, prepare_runner

if __name__ == "__main__":
  # the isolated model core idles until inference starts; the boot's other imports crowd the shared cores
  load_on_cores(LOAD_CORES)
  _early_prefetch = EarlyModelLoad()
else:
  _early_prefetch = None

import iqpilot.cereal.messaging as messaging
import numpy as np

from iqpilot.cereal import car, log
from iqpilot.cereal.messaging import PubMaster, SubMaster
from iqpilot.cereal.visionipc import VisionStreamType
from msgq.visionipc import VisionBuf, VisionIpcClient
from setproctitle import setproctitle

from iqpilot.common.filter_simple import FirstOrderFilter
from iqpilot.common.iq_perf import PerfSample, PerfTraceEmitter, PerfTraceRing
from iqpilot.common.params import Params
from iqpilot.common.realtime import DT_MDL, config_realtime_process
from iqpilot.common.swaglog import cloudlog
from iqpilot.common.utils import on_mainline_kernel
from iqpilot.common.transformations.model import (
  FULLFRAME_INPUT_SIZE,
  MEDMODEL_INPUT_SIZE,
  model_frame_size,
)
from iqpilot.talos.controls.lib.action_engine import ActionEngine
from iqpilot.talos.controls.lib.drive_helpers import (
  MODEL_SMOOTHING_MAX_TOTAL_SEC,
  dynamic_lat_smooth_extra_seconds,
  get_accel_from_plan,
  smooth_value,
)
from iqpilot.system import crashcap

from iqpilot.common.steer_delay import cached_steer_delay, lateral_action_delay
from iqpilot.talos.iqmodeld.models.helpers import (
  _ACTIVE_BUNDLE_KEY, get_active_bundle, forced_active_bundle, get_cached_model_bundles,
)
from iqpilot.talos.iqmodeld.pose_source import (
  NeuralPoseRunner, POSE_SOURCE_OVERRIDE, PoseFrame, PoseSample, PoseSource, PoseSourceError, failed_sample, find_pose_bundle, odometry_inputs,
  pose_source_name,
)
from iqpilot.common.gpu_turn import GpuTurn
from iqpilot.talos.iqmodeld.camera import CalibrationAtlas
from iqpilot.talos.iqmodeld.plan_curvature_guard import PlanCurvatureGuard
from iqpilot.talos.iqmodeld.config import Plan
from iqpilot.talos.iqmodeld.messaging import (
  LANE_CHANGE_GATE_SERVICE,
  DrivePacketMemory,
  pick_curvature,
  populate_drive_messages,
  populate_odometry_message,
  update_lane_change_messages,
)
from iqpilot.talos.iqmodeld.metadata import declared_meta_layout, select_meta_layout
from iqpilot.talos.iqmodeld.iqmodel_io import IQModelIO
from iqpilot.common.utils import release_heap
from iqpilot.common.boot_phase import mark as boot_phase
from iqpilot.talos.iqmodeld.cpu_warp import opencl_available
from iqpilot.talos.iqmodeld.model_switch import FrameContext, Phase, ReleaseLedger, SeamlessSwitch, SwitchPolicy, shadow_output_sane

try:
  from iqpilot.talos.iqmodeld.native.iqmodel_pyx import RoadProjector, WarpContext
except ModuleNotFoundError:
  class WarpContext:
    def __init__(self, *args, **kwargs):
      raise ModuleNotFoundError("iqpilot.talos.iqmodeld.native.iqmodel_pyx is not built")

  class RoadProjector:
    def __init__(self, *args, **kwargs):
      raise ModuleNotFoundError("iqpilot.talos.iqmodeld.native.iqmodel_pyx is not built")


PROCESS_NAME = "iqpilot.talos.iqmodeld.daemon"
IQMODEL_EVAL_WARN_US = int(DT_MDL * 1_000_000)
IQMODEL_EVAL_ERROR_US = IQMODEL_EVAL_WARN_US * 2
STAGE_LOG_FRAMES = 600
STAGE_NAMES = ("warp", "prepare", "model", "gpu", "slices", "tick", "rpc", "srv", "wait", "sync", "submit", "parse", "total")
IDLE_STAGES = (0.0, 0.0, 0.0, -1.0, 0.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0)


class StageTimes:
  def __init__(self, every: int = STAGE_LOG_FRAMES):
    self._every = every
    self._rows: list[tuple[float, ...]] = []

  def add(self, stage_ms: tuple[float, ...], total_ms: float) -> str | None:
    self._rows.append((*stage_ms, total_ms))
    if len(self._rows) < self._every:
      return None
    cols = np.array(self._rows, dtype=np.float64)
    self._rows = []
    p50, p95, peak = np.percentile(cols, 50, axis=0), np.percentile(cols, 95, axis=0), cols.max(axis=0)
    summary = " ".join(f"{name}={a:.1f}/{b:.1f}/{c:.1f}" for name, a, b, c in zip(STAGE_NAMES, p50, p95, peak, strict=True))
    slices, ticks = STAGE_NAMES.index("slices"), STAGE_NAMES.index("tick")
    trace = "".join(f"{max(int(t), 0) % 10}{int(n) % 10}" for t, n in zip(cols[:, ticks], cols[:, slices], strict=True))
    return f"{summary} trace={trace}"
OFFROAD_FRAMES_EXIT_S = 2.0
_FRAME_STARVED_BACKOFF_POLLS = 5
_FRAME_STARVED_BACKOFF_SECONDS = 0.005
_FRAME_STARVED_LOG_EVERY = 200
POSE_FAILURE_LOG_EVERY = 200
POSE_STALE_S = 0.15


def _pin_to_model_core() -> None:
  # the model loads offroad to be ready at ignition; power save takes the big cluster offline and the kernel then drops the pin
  try:
    config_realtime_process(MODEL_CORE, 54)
  except OSError:
    pass


def _plan_y_std_1s(outputs: dict[str, np.ndarray]) -> float:
  # plan_stds is (batch, IDX_N, PLAN_WIDTH); index 10 ~= 1s ahead (see ModelConstants.T_IDXS),
  # POSITION is an (x, y, z) slice within PLAN_WIDTH so [1] picks the lateral (y) std.
  try:
    return float(outputs["plan_stds"][0, 10, Plan.POSITION][1])
  except (KeyError, IndexError):
    return 0.0


def _model_lat_smooth_max_sec(params: Params) -> float:
  if not params.get_bool("ModelSmoothingEnabled"):
    return 0.0
  try:
    raw = params.get("ModelLatSmoothSec", return_default=True)
    raw = 0 if raw is None else int(raw)
  except (ValueError, TypeError):
    raw = 0
  return min(max(raw, 0), 30) * 0.01


@dataclass
class CaptureStamp:
  frame_id: int = 0
  timestamp_sof: int = 0
  timestamp_eof: int = 0

  @classmethod
  def from_vipc(cls, client: VisionIpcClient) -> "CaptureStamp":
    return cls(client.frame_id, client.timestamp_sof, client.timestamp_eof)


@dataclass(frozen=True)
class PendingOdometry:
  main_stamp: CaptureStamp
  dropped_frames: int
  live_calib_seen: bool
  publish: bool
  submitted_at: float
  resolved: bool
  sample: PoseSample | None


@dataclass(frozen=True)
class StreamLayout:
  dual_camera: bool
  main_is_wide: bool
  primary_stream: VisionStreamType


class WarpedFrames(dict):
  history_ready = False


class ReplayLedger:
  def __init__(self, tensor_shapes: dict[str, tuple[int, ...]], frame_inputs: list[str], input_dtypes: dict | None = None):
    self.inputs: dict[str, np.ndarray] = {}
    self.archive: dict[str, np.ndarray] = {}
    self.selectors: dict[str, np.ndarray] = {}
    self._frame_inputs = set(frame_inputs)
    self._pulse_name: str | None = None
    self._pulse_memory: np.ndarray | None = None

    feature_shape = tensor_shapes.get("features_buffer")
    for tensor_name, tensor_shape in tensor_shapes.items():
      if tensor_name in self._frame_inputs:
        continue

      dtype = (input_dtypes or {}).get(tensor_name, "float32")
      self.inputs[tensor_name] = np.zeros(tensor_shape, dtype=dtype if np.dtype(dtype).kind in "bu" else np.float32)
      if len(tensor_shape) != 3 or tensor_shape[1] <= 1:
        continue

      history_len = self._history_length(tensor_shape, feature_shape)
      self.archive[tensor_name] = np.zeros((1, history_len, tensor_shape[2]), dtype=np.float32)
      export_index = self._export_index(tensor_shape, history_len, feature_shape)
      if export_index is not None:
        self.selectors[tensor_name] = export_index

      if tensor_name.startswith("desire"):
        self._pulse_name = tensor_name
        self._pulse_memory = np.zeros(tensor_shape[2], dtype=np.float32)

  @staticmethod
  def _history_length(tensor_shape: tuple[int, ...], feature_shape: tuple[int, ...] | None) -> int:
    if tensor_shape[1] >= 99:
      return tensor_shape[1]
    if tensor_shape[1] in (24, 25) and feature_shape is not None and feature_shape[1] == 24:
      return (feature_shape[1] + 1) * 4
    return tensor_shape[1] * 4

  @staticmethod
  def _export_index(tensor_shape: tuple[int, ...], history_len: int,
                    feature_shape: tuple[int, ...] | None) -> np.ndarray | None:
    if tensor_shape[1] in (24, 25) and feature_shape is not None and feature_shape[1] == 24:
      stride = int(-history_len / tensor_shape[1])
      return np.arange(stride, stride * (tensor_shape[1] + 1), stride)[::-1]
    if tensor_shape[1] == 25:
      skip = history_len // tensor_shape[1]
      return np.arange(history_len)[-1 - (skip * (tensor_shape[1] - 1))::skip]
    if tensor_shape[1] >= 99:
      return np.arange(tensor_shape[1])
    return None

  @property
  def pulse_name(self) -> str:
    if self._pulse_name is None:
      raise KeyError("No desire-like pulse input present in model inputs")
    return self._pulse_name

  def _shift_archive(self, tensor_name: str) -> np.ndarray:
    history = self.archive[tensor_name]
    history[0, :-1] = history[0, 1:]
    return history

  def inject_pulse(self, pulse_values: np.ndarray) -> None:
    pulse = pulse_values.copy()
    pulse[0] = 0
    assert self._pulse_memory is not None
    rising = np.where(pulse - self._pulse_memory > 0.99, pulse, 0)
    self._pulse_memory[:] = pulse

    history = self._shift_archive(self.pulse_name)
    history[0, -1] = rising
    exported_shape = self.inputs[self.pulse_name].shape
    if history.shape[1] > exported_shape[1]:
      stride = history.shape[1] // exported_shape[1]
      self.inputs[self.pulse_name][:] = history[0].reshape(
        exported_shape[0], exported_shape[1], stride, -1
      ).max(axis=2)
      return
    self.inputs[self.pulse_name][:] = history[0, self.selectors[self.pulse_name]]

  def merge_inputs(self, fresh_inputs: dict[str, np.ndarray]) -> None:
    pulse_name = self.pulse_name
    for tensor_name, tensor_value in fresh_inputs.items():
      if tensor_name in self.inputs and tensor_name != pulse_name:
        self.inputs[tensor_name][:] = tensor_value

  def note_hidden_state(self, hidden_state: np.ndarray) -> None:
    if "features_buffer" not in self.archive:
      return
    history = self._shift_archive("features_buffer")
    history[0, -1] = hidden_state[0]
    self.inputs["features_buffer"][:] = history[0, self.selectors["features_buffer"]]

  def note_feedback(self, tensor_name: str, values: np.ndarray, zero_export: bool = False) -> None:
    if tensor_name not in self.archive:
      if tensor_name not in self.inputs:
        return
      target = self.inputs[tensor_name]
      values = np.asarray(values)
      if values.shape != target.shape or values.dtype != target.dtype or not np.isfinite(values).all():
        target.fill(0)
        raise ValueError(f"Invalid feedback tensor: {tensor_name}")
      target[:] = 0 if zero_export else values
      return
    history = self._shift_archive(tensor_name)
    history[0, -1, :] = values[0]
    exported = history[0, self.selectors[tensor_name]]
    self.inputs[tensor_name][:] = 0 * exported if zero_export else exported

  def reset_feedback(self, tensor_name: str) -> None:
    if tensor_name in self.inputs:
      self.inputs[tensor_name].fill(0)


def _planplus_gain(vehicle_speed: float) -> float:
  return 0.75 if vehicle_speed >= 25.0 else 1.0


def _merged_plan(runtime_state: "NeuralEngineState", outputs: dict[str, np.ndarray], vehicle_speed: float) -> np.ndarray:
  base_plan = outputs["plan"][0]
  if "planplus" not in outputs:
    return base_plan
  return base_plan + (runtime_state.PLANPLUS_CONTROL * _planplus_gain(vehicle_speed)) * outputs["planplus"][0]


def frame_sizes_for(runner) -> dict[str, tuple[int, int]]:
  shapes = runner.input_shapes
  return {
    stream_name: model_frame_size(shapes[stream_name]) if stream_name in shapes else MEDMODEL_INPUT_SIZE
    for stream_name in runner.vision_input_names
  }


def projectors_for(gpu_context: WarpContext | None, runner, frame_sizes: dict[str, tuple[int, int]]) -> dict[str, RoadProjector]:
  context_depth = 5 if runner.is_20hz else 2
  if gpu_context is None:
    from iqpilot.talos.iqmodeld.cpu_warp import NumpyRoadProjector
    heap = bool(getattr(runner, "accepts_dmabuf_frames", False))
    return {name: NumpyRoadProjector(context_depth, *size, heap=heap) for name, size in frame_sizes.items()}
  return {name: RoadProjector(gpu_context, context_depth, *size) for name, size in frame_sizes.items()}


def pose_divisor(value: Any) -> int:
  try:
    divisor = int(value)
  except (TypeError, ValueError):
    divisor = 0
  if divisor < 1:
    cloudlog.warning(f"pose source divisor override {value!r} is not a positive integer, using 1")
    return 1
  return divisor


def build_pose_source(gpu_context: WarpContext | None) -> PoseSource | None:
  bundle = get_active_bundle()
  name = pose_source_name(bundle)
  pose_bundle = find_pose_bundle(name, get_cached_model_bundles())
  if pose_bundle is None:
    return None
  from iqpilot.talos.iqmodeld.models.runners.model_runner import get_model_runner
  with forced_active_bundle(pose_bundle):
    runner = get_model_runner(pose_bundle, shadow=True)
  frames = projectors_for(gpu_context, runner, frame_sizes_for(runner))
  ledger = ReplayLedger(runner.input_shapes, runner.vision_input_names, getattr(runner, "input_dtypes", {}))
  divisor = pose_divisor({entry.key: entry.value for entry in bundle.overrides}.get(POSE_SOURCE_OVERRIDE + "_divisor", "1"))
  cloudlog.warning(f"pose source {name} every {divisor} frame(s); driving graph pose head is not published")
  return PoseSource(NeuralPoseRunner(runner, frames, ledger.inputs), divisor)


class FailedFinish(RuntimeError):
  pass


class NeuralEngineState:
  frames: dict[str, RoadProjector]
  preloaded_warp: dict[str, Any] | None = None

  def __init__(self, gpu_context: WarpContext | None, runner=None, frames: dict | None = None):
    self.lat_delay = cached_steer_delay()
    runner = _load_model_runner() if runner is None else runner
    bundle = getattr(runner, "bundle", None) or get_active_bundle()

    self.model_runner = runner
    self.constants = runner.constants
    self.generation = bundle.generation if bundle is not None else None

    knob_values = {entry.key: entry.value for entry in bundle.overrides} if bundle is not None else {}
    self.LAT_SMOOTH_SECONDS = float(knob_values.get("lat", ".0"))
    self.LONG_SMOOTH_SECONDS = float(knob_values.get("long", ".0"))
    self.MIN_LAT_CONTROL_SPEED = 0.3
    self.PLANPLUS_CONTROL = 1.0
    self.model_smoothing_max_extra_sec = 0.0

    frame_sizes = frame_sizes_for(runner)
    self.last_warped: dict[str, Any] = {}
    self.frame_sizes = frame_sizes
    self.frames = frames if frames is not None else projectors_for(gpu_context, runner, frame_sizes)
    self.fullframe = FULLFRAME_INPUT_SIZE in frame_sizes.values()

    self._ledger = ReplayLedger(runner.input_shapes, runner.vision_input_names, getattr(runner, "input_dtypes", {}))
    self.numpy_inputs = self._ledger.inputs
    self.temporal_buffers = self._ledger.archive
    self.temporal_idxs_map = self._ledger.selectors
    self.io = IQModelIO(runner)
    self.carry = dict(self.io.carry)
    self.stage_ms = IDLE_STAGES
    self.frame_imports = 0
    self.premap_frames()

  def premap_frames(self) -> None:
    premap = getattr(self.model_runner, "premap_frames", None)
    if not callable(premap):
      return
    try:
      made = premap(self.frames)
    except Exception:
      cloudlog.exception("iqmodeld: mapping the warp frames ahead of the first frame failed; they map on first use")
      return
    if made:
      cloudlog.info(f"iqmodeld: mapped {made} warp frame buffers ahead of the first frame")

  @property
  def mlsim(self) -> bool:
    return bool(self.generation is not None and self.generation >= 11)

  @property
  def desire_key(self) -> str:
    return self._ledger.pulse_name

  def _warp_frames(self, vision_bufs: dict[str, VisionBuf],
                   transform_map: dict[str, np.ndarray]) -> dict[str, Any]:
    names = self.model_runner.vision_input_names
    staged, failed = {}, None
    for stream_name in names:
      try:
        staged[stream_name] = self.frames[stream_name].stage(vision_bufs[stream_name], transform_map[stream_name].flatten())
      except RuntimeError as error:
        if not str(error).startswith("clFinish failed"):
          raise
        failed = error
    if failed is not None:
      raise FailedFinish(str(failed)) from failed
    warped = WarpedFrames(staged)
    # read right after staging: the warp-overlap thread stages the next frame while this one is still in the model
    warped.history_ready = all(getattr(self.frames[name], "history_ready", False) for name in names)
    return warped

  def _run_split_model(self) -> dict[str, np.ndarray] | None:
    if hasattr(self.model_runner, "run_vision"):
      vision_packet = self.model_runner.run_vision()
      self._ledger.note_hidden_state(vision_packet["hidden_state"])
      self.model_runner.refresh_policy_features(self.numpy_inputs["features_buffer"])
      return {**vision_packet, **self.model_runner.run_policy()}

    result = self.model_runner.run_model()
    if result is not None and "hidden_state" in result:
      self._ledger.note_hidden_state(result["hidden_state"])
    return result

  @property
  def has_memory_carry(self) -> bool:
    return bool(self.carry) or bool(getattr(self.model_runner, "carries_state", False))

  def _note_memory_feedback(self, outputs: dict[str, np.ndarray] | None) -> None:
    for input_name, output_name in self.carry.items():
      if outputs is None or output_name not in outputs:
        self.reset_memory()
        raise ValueError(f"Carry model returned no {output_name}")
      self._ledger.note_feedback(input_name, outputs[output_name])

  def reset_memory(self) -> None:
    reset_state = getattr(self.model_runner, "reset_state", None)
    if reset_state is not None:
      reset_state()
    for input_name in self.carry:
      self._ledger.reset_feedback(input_name)

  def _write_curvature_memory(self, outputs: dict[str, np.ndarray]) -> None:
    if "desired_curvature" not in outputs:
      return

    feedback_slot = None
    if "prev_desired_curvs" in self.numpy_inputs:
      feedback_slot = "prev_desired_curvs"
    elif "prev_desired_curv" in self.numpy_inputs:
      feedback_slot = "prev_desired_curv"

    if feedback_slot is not None:
      self._ledger.note_feedback(feedback_slot, outputs["desired_curvature"], zero_export=self.mlsim)

  def advance_inputs(self, fresh_inputs: dict[str, np.ndarray]) -> None:
    self._ledger.inject_pulse(fresh_inputs[self.desire_key])
    self._ledger.merge_inputs(fresh_inputs)

  def stage_pass(self, warped_frames: dict[str, Any], vision_bufs: dict[str, VisionBuf]) -> None:
    if hasattr(self.model_runner, "prepare_native_inputs"):
      self.model_runner.prepare_native_inputs(vision_bufs)
    self.model_runner.prepare_inputs(warped_frames, self.numpy_inputs, self.frames)

  def absorb(self, outputs: dict[str, np.ndarray], extra_frames: int) -> None:
    if "hidden_state" in outputs:
      for _ in range(extra_frames):
        self._ledger.note_hidden_state(outputs["hidden_state"])
    self._write_curvature_memory(outputs)
    self._note_memory_feedback(outputs)

  def adopt_tunables(self, other: "NeuralEngineState") -> None:
    self.lat_delay = other.lat_delay
    self.PLANPLUS_CONTROL = other.PLANPLUS_CONTROL
    self.model_smoothing_max_extra_sec = other.model_smoothing_max_extra_sec

  @property
  def overlap_capable(self) -> bool:
    return bool(self.frames) and all(hasattr(frame, "set_heap_slots") for frame in self.frames.values())

  def set_overlap(self, on: bool) -> None:
    for frame in self.frames.values():
      frame.set_heap_slots(OVERLAP_HEAP_SLOTS if on else 1)
    self.premap_frames()

  def run(self, vision_bufs: dict[str, VisionBuf], transform_map: dict[str, np.ndarray],
          fresh_inputs: dict[str, np.ndarray]) -> dict[str, np.ndarray] | None:
    started = time.perf_counter()
    self.advance_inputs(fresh_inputs)
    warped_frames, self.preloaded_warp = self.preloaded_warp, None
    if warped_frames is None:
      warped_frames = self._warp_frames(vision_bufs, transform_map)
    self.last_warped = warped_frames
    warped = time.perf_counter()
    imports = getattr(self.model_runner, "frame_imports", 0)
    if hasattr(self.model_runner, "prepare_native_inputs"):
      self.model_runner.prepare_native_inputs(vision_bufs)
    self.model_runner.prepare_inputs(warped_frames, self.numpy_inputs, self.frames)
    self.frame_imports = getattr(self.model_runner, "frame_imports", 0) - imports

    prepared = time.perf_counter()
    outputs = self._run_split_model()
    gpu_time_ms = getattr(self.model_runner, "gpu_time_ms", None)
    self.stage_ms = ((warped - started) * 1e3, (prepared - warped) * 1e3, (time.perf_counter() - prepared) * 1e3,
                     float(gpu_time_ms()) if callable(gpu_time_ms) else -1.0,
                     float(getattr(self.model_runner, "last_slice_count", 0)), float(getattr(self.model_runner, "last_tick", -1.0)),
                     *getattr(self.model_runner, "last_exec_ms", (-1.0, -1.0, -1.0, -1.0, -1.0, -1.0)))
    if outputs is None:
      return None
    self._write_curvature_memory(outputs)
    self._note_memory_feedback(outputs)
    return outputs

  def get_action_from_model(self, outputs: dict[str, np.ndarray], previous_action: log.ModelDataV2.Action,
                            lat_action_t: float, long_action_t: float, vehicle_speed: float,
                            lat_smooth_seconds: float | None = None, *,
                            lat_active: bool = True, current_curvature: float = 0.0) -> log.ModelDataV2.Action:
    if not lat_active:
      previous_action.desiredCurvature = current_curvature
    if lat_smooth_seconds is None:
      lat_smooth_seconds = self.LAT_SMOOTH_SECONDS

    if "action" in outputs:
      curvature_cmd = outputs["action"][0, 0] / (max(1.0, vehicle_speed)) ** 2
      accel_cmd = outputs["action"][0, 1]
      should_stop = bool(vehicle_speed < 0.3 and accel_cmd < 0.1)

      accel_cmd = smooth_value(accel_cmd, previous_action.desiredAcceleration, self.LONG_SMOOTH_SECONDS)
      if vehicle_speed > self.MIN_LAT_CONTROL_SPEED:
        curvature_cmd = smooth_value(curvature_cmd, previous_action.desiredCurvature, lat_smooth_seconds)
      else:
        curvature_cmd = previous_action.desiredCurvature

      return log.ModelDataV2.Action(
        desiredCurvature=float(curvature_cmd),
        desiredAcceleration=float(accel_cmd),
        shouldStop=should_stop,
        lateralActionSource="nativeAction",
      )

    plan_rows = _merged_plan(self, outputs, vehicle_speed)
    accel_cmd, should_stop = get_accel_from_plan(
      plan_rows[:, Plan.VELOCITY][:, 0],
      plan_rows[:, Plan.ACCELERATION][:, 0],
      self.constants.T_IDXS,
      action_t=long_action_t,
    )
    accel_cmd = smooth_value(accel_cmd, previous_action.desiredAcceleration, self.LONG_SMOOTH_SECONDS)

    curvature_cmd = pick_curvature(outputs, plan_rows, vehicle_speed, lat_action_t, self.mlsim)
    if self.generation is not None and self.generation >= 10:
      if vehicle_speed > self.MIN_LAT_CONTROL_SPEED:
        curvature_cmd = smooth_value(curvature_cmd, previous_action.desiredCurvature, lat_smooth_seconds)
      else:
        curvature_cmd = previous_action.desiredCurvature

    return log.ModelDataV2.Action(
      desiredCurvature=float(curvature_cmd),
      desiredAcceleration=float(accel_cmd),
      shouldStop=bool(should_stop),
      lateralActionSource="nativeCurvature" if not self.mlsim and outputs.get("desired_curvature") is not None else "plan",
    )


def _loaded_model_stale(loaded_bundle, big_at_start: bool) -> bool:
  from iqpilot.talos.iqmodeld.egpu_helpers import egpu_selected
  params = Params()
  big = params.get_bool("IQEmacEnabled") or egpu_selected(params)
  return params.get(_ACTIVE_BUNDLE_KEY) != loaded_bundle or big != big_at_start


def _wait_for_drive(stale=None) -> None:
  # offroad the loaded model sleeps on deviceState (2 Hz); polling camerad for streams was 10 wakeups a second while parked
  if Params().get_bool("IsOnroad"):
    return
  device_state = SubMaster(["deviceState"])
  ticks = 0
  while not device_state["deviceState"].started:
    device_state.update(1000)
    ticks += 1
    if stale is not None and ticks % 2 == 0 and stale():
      cloudlog.warning("iqmodeld: the active model changed while waiting for a drive, restarting to load it")
      sys.exit(0)


PAIR_WINDOW_NS = 25_000_000
SYNC_TOLERANCE_NS = 10_000_000
MAX_RESYNC_READS = 4


class FramePairer:
  def __init__(self, primary, secondary, dual_camera: bool):
    self._primary = primary
    self._secondary = secondary
    self._dual_camera = dual_camera

  @staticmethod
  def _recv(client, name: str):
    buf = client.recv()
    if buf is None:
      if not client.is_connected():
        raise ConnectionError(f"{name} camera disconnected; inference buffers are no longer valid")
      return None, None
    return buf, CaptureStamp.from_vipc(client)

  def pull(self) -> tuple[VisionBuf, VisionBuf, CaptureStamp, CaptureStamp] | None:
    main_buf, main_stamp = self._recv(self._primary, "Primary")
    if main_buf is None:
      return None
    if not self._dual_camera:
      return main_buf, main_buf, main_stamp, main_stamp

    while True:
      wide_buf, wide_stamp = self._recv(self._secondary, "Wide")
      if wide_buf is None:
        return None
      if main_stamp.timestamp_sof < wide_stamp.timestamp_sof + PAIR_WINDOW_NS:
        break

    for _ in range(MAX_RESYNC_READS):
      if main_stamp.timestamp_sof + PAIR_WINDOW_NS <= wide_stamp.timestamp_sof:
        main_buf, main_stamp = self._recv(self._primary, "Primary")
        if main_buf is None:
          return None
      elif wide_stamp.timestamp_sof + PAIR_WINDOW_NS <= main_stamp.timestamp_sof:
        wide_buf, wide_stamp = self._recv(self._secondary, "Wide")
        if wide_buf is None:
          return None
      else:
        break

    if abs(main_stamp.timestamp_sof - wide_stamp.timestamp_sof) > SYNC_TOLERANCE_NS:
      cloudlog.error(
        f"frames out of sync! main: {main_stamp.frame_id} ({main_stamp.timestamp_sof / 1e9:.5f}),"
        f" extra: {wide_stamp.frame_id} ({wide_stamp.timestamp_sof / 1e9:.5f})"
      )
    return main_buf, wide_buf, main_stamp, wide_stamp


class CameraIngress:
  def __init__(self, gpu_context: WarpContext, stale=None):
    _wait_for_drive(stale)
    boot_phase("iqmodeld: drive seen")
    self.layout = self._discover_layout()
    boot_phase("iqmodeld: streams found")
    self._primary = VisionIpcClient("camerad", self.layout.primary_stream, True, gpu_context)
    self._secondary = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_WIDE_ROAD, False, gpu_context)

    for client in (self._primary, self._secondary) if self.layout.dual_camera else (self._primary,):
      while not client.connect(False):
        time.sleep(0.05)

    cloudlog.warning(
      f"connected main cam with buffer size: {self._primary.buffer_len} ({self._primary.width} x {self._primary.height})"
    )
    if self.layout.dual_camera:
      cloudlog.warning(
        f"connected extra cam with buffer size: {self._secondary.buffer_len} ({self._secondary.width} x {self._secondary.height})"
      )
    self._pairer = FramePairer(self._primary, self._secondary, self.layout.dual_camera)

  @staticmethod
  def _discover_layout() -> StreamLayout:
    while True:
      available = VisionIpcClient.available_streams("camerad", block=False)
      if available:
        dual_camera = (
          VisionStreamType.VISION_STREAM_WIDE_ROAD in available
          and VisionStreamType.VISION_STREAM_ROAD in available
        )
        main_is_wide = VisionStreamType.VISION_STREAM_ROAD not in available
        primary_stream = VisionStreamType.VISION_STREAM_WIDE_ROAD if main_is_wide else VisionStreamType.VISION_STREAM_ROAD
        cloudlog.warning(
          f"vision stream set up, main_wide_camera: {main_is_wide}, use_extra_client: {dual_camera}"
        )
        return StreamLayout(dual_camera=dual_camera, main_is_wide=main_is_wide, primary_stream=primary_stream)
      time.sleep(0.05)

  def pull(self) -> tuple[VisionBuf, VisionBuf, CaptureStamp, CaptureStamp] | None:
    return self._pairer.pull()


class FrameDropMeter:
  def __init__(self, model_freq: float):
    self._smoother = FirstOrderFilter(0.0, 10.0, 1.0 / model_freq)
    self._warm_frames = 0
    self._last_frame_id = 0

  def sample(self, frame_id: int) -> tuple[int, float, bool]:
    dropped = max(0, frame_id - self._last_frame_id - 1)
    smooth = self._smoother.update(min(dropped, 10))
    if self._warm_frames < 10:
      self._smoother.x = 0.0
      smooth = 0.0
    self._warm_frames += 1
    return dropped, smooth / (1 + smooth), dropped > 0

  def commit(self, frame_id: int) -> None:
    self._last_frame_id = frame_id


MODEL_SWITCH_STATUS_KEY = "IQModelSwitchStatus"
MODEL_SWITCH_LEDGER_PATH = "/dev/shm/iqmodeld_key_releases.json"
PULL_WAIT_IDLE_S = 0.002


def _same_bundle(left, right) -> bool:
  if left is None or right is None:
    return False
  return (getattr(left, "ref", None), getattr(left, "internalName", None)) == (
    getattr(right, "ref", None), getattr(right, "internalName", None))


class _FramePayload:
  def __init__(self, daemon: "InferenceDaemon", main_buf, extra_buf, main_warp, extra_warp, speed, lat_h, long_h, eof_ns, active_warped):
    self._daemon = daemon
    self._bufs = (main_buf, extra_buf)
    self._warps = (main_warp, extra_warp)
    self._args = (speed, lat_h, long_h, eof_ns)
    self.active_warped = active_warped

  def fresh_inputs_for(self, runtime) -> dict[str, np.ndarray]:
    return self._daemon._compose_inputs(*self._args, runtime=runtime)

  def vision_bufs_for(self, runtime) -> dict[str, VisionBuf]:
    main, extra = self._bufs
    return {name: extra if "big" in name else main for name in runtime.model_runner.vision_input_names}

  def warped_for(self, runtime) -> dict[str, Any]:
    main, extra = self._warps
    warp_map = {name: extra if "big" in name else main for name in runtime.model_runner.vision_input_names}
    return runtime._warp_frames(self.vision_bufs_for(runtime), warp_map)


# unpickling and warming the model leaves freed heap resident; release it after the JIT is warm
_HEAP_RELEASE_TICK = 20
OVERLAP_HEAP_SLOTS = 3
FAILED_FINISH_LIMIT = 10
COOLDOWN_AFTER_FAILED_FINISH = 20
OVERLAP_CORES = (4, 5)
OVERLAP_PARAM = "IQModelWarpOverlap"
OVERLAP_TAKE_TIMEOUT_S = 0.5


class InferenceDaemon:
  def __init__(self, demo: bool = False, channel_path: str | None = None):
    boot_phase("iqmodeld: imports done")
    cloudlog.warning("iqmodeld init")
    cloudlog.bind(daemon=PROCESS_NAME)
    setproctitle(PROCESS_NAME)

    Params().put_bool("IqModelLoaded", False)
    cloudlog.warning("loading model runtime")
    loaded_bundle = Params().get(_ACTIVE_BUNDLE_KEY)
    if _early_prefetch is None:
      runner = prepare_runner()
    else:
      _early_prefetch.result()
      load_on_cores(LOAD_CORES)
      runner = _load_model_runner()
    boot_phase("iqmodeld: runner loaded")
    # Void's image has no OpenCL driver: the meowgrad runners warp on the CPU there instead
    cpu_warp = on_mainline_kernel() and not opencl_available()
    self._gpu = None if cpu_warp else WarpContext()
    self._runtime = NeuralEngineState(self._gpu, runner)
    self._loaded_bundle = loaded_bundle
    Params().put_bool("IqModelLoaded", True)
    self._gpu_turn = GpuTurn()
    self._pose_source = build_pose_source(self._gpu)
    self._pose_failures = 0
    self._pose_streak = 0
    self._pose_pending: PendingOdometry | None = None
    self._io = self._runtime.io
    with forced_active_bundle(getattr(runner, "bundle", None) or get_active_bundle()):
      self._meta_layout = declared_meta_layout(select_meta_layout(), self._runtime.model_runner)
    cloudlog.warning("models loaded, iqmodeld starting")
    boot_phase("iqmodeld: models loaded")
    # pinned only after the load: the unseal forks workers that would otherwise all share the isolated core
    _pin_to_model_core()

    self._channel = None
    if channel_path is not None:
      from iqpilot.talos.iqmodeld.model_channel import ModelChannel
      self._channel = ModelChannel(channel_path, create=True)

    pub_services = [] if self._channel is not None else [
      "modelV2", "drivingModelData", "cameraOdometry", "iqDriveModelData"]
    self._pub = PubMaster(pub_services)
    self._sub = SubMaster(list(dict.fromkeys([
      "deviceState", "carState", "roadCameraState", "extrinsicsCalibration",
      "driverMonitoringState", "carControl", "controlsState", "lateralDelay", "iqNavState", "radarState",
      LANE_CHANGE_GATE_SERVICE, *self._io.services,
    ])))
    self._message_memory = DrivePacketMemory()
    self._params = Params()
    self._frame_meter = FrameDropMeter(self._runtime.constants.MODEL_FREQ)
    self._warps = CalibrationAtlas(self._runtime.fullframe)
    self._perf = PerfTraceEmitter("iqmodeld")
    self._perf_ring = PerfTraceRing()
    self._stage_times = StageTimes()

    self._cameras = CameraIngress(self._gpu, stale=lambda: self._model_stale(channel_path is not None))
    boot_phase("iqmodeld: cameras connected")

    self._car_params_provisional = False
    self._car_params = self._load_car_params(demo)
    boot_phase("iqmodeld: car params")
    self._long_action_delay = self._car_params.longitudinalActuatorDelay + self._runtime.LONG_SMOOTH_SECONDS
    self._previous_action = log.ModelDataV2.Action()
    self._plan_guard = PlanCurvatureGuard()
    self._desire_logic = ActionEngine()
    self._lat_smooth_extra_sec = 0.0
    self._switch = self._build_switch() if self._channel is None else None
    self._switch_persist = None
    self._frame_index = 0
    self._overlap: WarpPrefetcher | None = None
    self._overlap_cooldown = 0
    self._failed_finishes = 0
    self._overlap_wanted = self._params.get_bool(OVERLAP_PARAM)
    self._warp_pair = (self._warps.main_warp, self._warps.extra_warp)

  def _build_switch(self) -> SeamlessSwitch:
    from iqpilot.talos.iqmodeld.models.helpers import bundle_files_ready
    from iqpilot.talos.iqmodeld.models.runners.model_runner import CUSTOM_MODEL_PATH, _qcom_models
    from iqpilot.talos.iqmodeld.shadow_engine import load_shadow

    def model_paths(bundle) -> list[str]:
      return [os.path.join(CUSTOM_MODEL_PATH, m.artifact.fileName) for m in _qcom_models(bundle)]

    def loader(bundle):
      return load_shadow(bundle, self._runtime, self._gpu, select_meta_layout, forced_active_bundle,
                         list(self._sub.services))

    def status(message: str) -> None:
      cloudlog.warning(f"iqmodeld model switch: {message}")
      self._params.put(MODEL_SWITCH_STATUS_KEY, message)

    policy = SwitchPolicy()
    ledger = ReleaseLedger(MODEL_SWITCH_LEDGER_PATH, policy=policy)
    active = getattr(self._runtime.model_runner, "bundle", None)
    if active is not None:
      ledger.record(model_paths(active), policy.releases_per_file)
    return SeamlessSwitch(loader, model_paths, bundle_files_ready, status, ledger=ledger, policy=policy)

  def _switch_target(self):
    from iqpilot.talos.iqmodeld.models.helpers import _load_cached_manifest_bundles
    active = get_active_bundle(self._params)
    if active is not None and not _same_bundle(active, getattr(self._runtime.model_runner, "bundle", None)):
      return active, False
    index = self._params.get("ModelManager_DownloadIndex", return_default=True)
    if index is None or int(index) < 0:
      return None, False
    from iqpilot.talos.iqmodeld.models.runners.model_runner import bundle_is_retired
    for bundle in _load_cached_manifest_bundles(self._params):
      if int(bundle.index) == int(index) and not _same_bundle(bundle, getattr(self._runtime.model_runner, "bundle", None)):
        return (None, False) if bundle_is_retired(bundle) else (bundle, True)
    return None, False

  def _poll_switch_request(self) -> None:
    if self._switch is None or self._switch.busy:
      return
    target, needs_persist = self._switch_target()
    if target is None:
      self._switch.forget()
      return
    key = (getattr(target, "ref", None), getattr(target, "internalName", None))
    if self._switch.request(target, key):
      self._switch_persist = target if needs_persist else None

  def _finish_switch_persistence(self) -> None:
    from iqpilot.talos.iqmodeld.models.helpers import persist_active_bundle
    target, self._switch_persist = self._switch_persist, None
    if target is not None:
      persist_active_bundle(self._params, target)
    self._params.remove("ModelManager_DownloadIndex")
    self._params.remove("ModelManager_PendingIndex")
    self._loaded_bundle = self._params.get(_ACTIVE_BUNDLE_KEY)

  def _swap_runtime(self) -> None:
    from iqpilot.talos.iqmodeld.models.runners.model_runner import close_runner
    previous = (self._runtime, self._io, self._meta_layout)
    shadow = self._switch.commit_swap(lambda: close_runner(previous[0].model_runner), previous)
    shadow.runtime.adopt_tunables(self._runtime)
    self._install_runtime(shadow.runtime, shadow.runtime.io, shadow.meta_layout)

  def _install_runtime(self, runtime, io, meta_layout) -> None:
    self._runtime, self._io, self._meta_layout = runtime, io, meta_layout
    self._long_action_delay = self._car_params.longitudinalActuatorDelay + runtime.LONG_SMOOTH_SECONDS

  def _infer(self, main_buf, extra_buf, main_warp, extra_warp, vehicle_speed, lat_horizon, long_horizon, eof_ns, frame_id):
    vision_bufs = {
      name: extra_buf if "big" in name else main_buf for name in self._runtime.model_runner.vision_input_names
    }
    warp_map = {
      name: extra_warp if "big" in name else main_warp for name in self._runtime.model_runner.vision_input_names
    }
    fresh_inputs = self._compose_inputs(vehicle_speed, lat_horizon, long_horizon, eof_ns)
    if self._runtime.has_memory_carry and self._io.memory_reset(self._sub, frame_id, eof_ns):
      self._runtime.reset_memory()
    outputs = self._runtime.run(vision_bufs, warp_map, fresh_inputs)
    if self._switch is not None and self._switch.phase is Phase.CONFIRMING and not shadow_output_sane(outputs or {}):
      raise RuntimeError("switched model produced unusable outputs")
    return outputs

  def _advance_switch(self, switch, outputs, main_buf, extra_buf, main_warp, extra_warp, vehicle_speed, lat_horizon,
                      long_horizon, eof_ns, frame_started, waited_for_camera, dropped_frames) -> None:
    if switch.phase is Phase.CONFIRMING:
      if switch.frame_confirmed():
        self._finish_switch_persistence()
      return
    switch.blend.observe(outputs)
    period = switch._policy.frame_period_s
    slack = period - (time.monotonic() - frame_started)
    payload = _FramePayload(self, main_buf, extra_buf, main_warp, extra_warp, vehicle_speed, lat_horizon,
                            long_horizon, eof_ns, self._runtime.last_warped)
    switch.on_frame(FrameContext(
      self._frame_index, max(slack, 0.0), vehicle_speed, not waited_for_camera or dropped_frames > 0,
      outputs, self._desire_logic.lane_change_state != log.LaneChangeState.off, payload))

  def _load_car_params(self, demo: bool):
    current = None if demo else self._params.get("CarParams")
    cached = None if demo or current is not None else self._params.get("CarParamsCache")
    if cached is not None:
      self._car_params_provisional = True
      car_params = messaging.log_from_bytes(cached, car.CarParams)
      cloudlog.info("iqmodeld: card has not fingerprinted yet; starting on the last drive's CarParams")
    elif demo or (current is None and self._params.get_bool("DevBenchIgnitionActive")):
      if not demo:
        cloudlog.warning("iqmodeld: bench ignition with no CarParams; running with the demo car")
      from iqdbc.car.car_helpers import get_demo_car_params
      car_params = get_demo_car_params()
    else:
      car_params = messaging.log_from_bytes(current if current is not None else self._params.get("CarParams", block=True), car.CarParams)
    cloudlog.info("iqmodeld got CarParams: %s", car_params.brand)
    return car_params

  def _adopt_fingerprinted_car_params(self) -> None:
    if not self._car_params_provisional or (current := self._params.get("CarParams")) is None:
      return
    self._car_params_provisional = False
    self._car_params = messaging.log_from_bytes(current, car.CarParams)
    self._long_action_delay = self._car_params.longitudinalActuatorDelay + self._runtime.LONG_SMOOTH_SECONDS
    self._runtime.lat_delay = lateral_action_delay(self._params, self._car_params, self._sub["lateralDelay"].lateralDelay)
    cloudlog.info("iqmodeld got the fingerprinted CarParams: %s", self._car_params.brand)

  def _refresh_tunables(self, tick: int) -> None:
    if tick % 60 != 0:
      return
    from iqpilot.talos.iqmodeld.egpu_helpers import egpu_selected
    big_enabled = self._params.get_bool("IQEmacEnabled") or egpu_selected(self._params)
    if big_enabled != (self._channel is not None):
      # publish mode is fixed at startup: staying up would fight the selector for modelV2
      cloudlog.warning("iqmodeld: big backend toggled, restarting to switch publish mode")
      self._release_runner()
      sys.exit(0)
    self._runtime.lat_delay = lateral_action_delay(self._params, self._car_params, self._sub["lateralDelay"].lateralDelay)
    self._runtime.PLANPLUS_CONTROL = self._params.get("PlanplusControl", return_default=True)
    self._runtime.model_smoothing_max_extra_sec = _model_lat_smooth_max_sec(self._params)
    self._warps.set_offset(self._params.get("CameraOffset", return_default=True))
    self._overlap_wanted = self._params.get_bool(OVERLAP_PARAM)
    if getattr(self, "_switch", None) is not None:
      self._poll_switch_request()

  def _input_scratch(self, runtime) -> dict[str, np.ndarray]:
    cache = self.__dict__.setdefault("_scratch_by_runtime", {})
    scratch = cache.get(id(runtime))
    if scratch is None:
      if len(cache) > 4:
        cache.clear()
      scratch = {
        "desire": np.zeros(runtime.constants.DESIRE_LEN, dtype=np.float32),
        "traffic": np.zeros(2, dtype=np.float32),
        "lateral_control_params": np.zeros(2, dtype=np.float32),
        "action_t": np.zeros(2, dtype=np.float32),
      }
      cache[id(runtime)] = scratch
    return scratch

  def _traffic_side(self, runtime=None) -> np.ndarray:
    traffic = self._input_scratch(runtime or self._runtime)["traffic"]
    traffic.fill(0)
    traffic[int(self._sub["driverMonitoringState"].isRHD)] = 1
    return traffic

  def _desire_pulse(self, runtime=None) -> np.ndarray:
    runtime = runtime or self._runtime
    pulse = self._input_scratch(runtime)["desire"]
    pulse.fill(0)
    desire_idx = self._desire_logic.desire
    if 0 <= desire_idx < runtime.constants.DESIRE_LEN:
      pulse[desire_idx] = 1
    return pulse

  def _compose_inputs(self, vehicle_speed: float, lat_horizon: float, long_horizon: float,
                      frame_timestamp_eof_ns: int = 0, runtime=None) -> dict[str, np.ndarray]:
    io = self._io if runtime is None else runtime.io
    runtime = runtime or self._runtime
    vehicle_speed = io.model_speed(self._sub, frame_timestamp_eof_ns, vehicle_speed)
    inputs: dict[str, np.ndarray] = {
      runtime.desire_key: self._desire_pulse(runtime),
      "traffic_convention": self._traffic_side(runtime),
    }
    scratch = self._input_scratch(runtime)
    if "lateral_control_params" in runtime.numpy_inputs:
      lateral = scratch["lateral_control_params"]
      lateral[0] = vehicle_speed
      lateral[1] = lat_horizon
      inputs["lateral_control_params"] = lateral
    if "action_t" in runtime.numpy_inputs:
      action_t = scratch["action_t"]
      action_t[0] = lat_horizon
      action_t[1] = long_horizon
      inputs["action_t"] = action_t
    inputs.update(io.compose(runtime.numpy_inputs, self._sub, self._params, frame_timestamp_eof_ns, vehicle_speed))
    return inputs

  def _publish(self, outputs: dict[str, np.ndarray], main_stamp: CaptureStamp, extra_stamp: CaptureStamp,
               road_frame_id: int, frame_drop_ratio: float, dropped_frames: int,
               execution_time: float, live_calib_seen: bool,
               lat_horizon: float, long_horizon: float, vehicle_speed: float,
               pose_frame: PoseFrame | None = None) -> None:
    model_msg = messaging.new_message("modelV2")
    driving_msg = messaging.new_message("drivingModelData")
    iq_msg = messaging.new_message("iqDriveModelData")

    self._lat_smooth_extra_sec = dynamic_lat_smooth_extra_seconds(
      _plan_y_std_1s(outputs), self._runtime.model_smoothing_max_extra_sec
    )
    lat_smooth_total_sec = min(self._runtime.LAT_SMOOTH_SECONDS + self._lat_smooth_extra_sec, MODEL_SMOOTHING_MAX_TOTAL_SEC)
    guard_was_active = self._plan_guard.active
    action_outputs = self._plan_guard.apply(outputs, vehicle_speed, lat_horizon, self._sub["controlsState"].curvature,
                                            self._sub["carControl"].latActive, self._sub["carState"].gearShifter == "reverse")
    if self._plan_guard.active != guard_was_active:
      cloudlog.warning("iqmodeld: action contradicts its own plan in a slow turn, steering the plan curvature"
                       if self._plan_guard.active else "iqmodeld: plan curvature guard released")
    action = self._runtime.get_action_from_model(
      action_outputs, self._previous_action, lat_horizon, long_horizon, vehicle_speed, lat_smooth_total_sec,
      lat_active=self._sub["carControl"].latActive, current_curvature=self._sub["controlsState"].curvature,
    )
    self._previous_action = action

    drive_valid = live_calib_seen and self._io.model_inputs_trusted
    populate_drive_messages(
      driving_msg,
      model_msg,
      outputs,
      action,
      self._message_memory,
      main_stamp.frame_id,
      extra_stamp.frame_id,
      road_frame_id,
      frame_drop_ratio,
      main_stamp.timestamp_eof,
      execution_time,
      drive_valid,
      self._meta_layout,
    )

    update_lane_change_messages(self._desire_logic, self._sub, model_msg.modelV2, driving_msg.drivingModelData, iq_msg.iqDriveModelData)
    self._io.publish(model_msg.modelV2, iq_msg.iqDriveModelData, outputs, main_stamp.frame_id, main_stamp.timestamp_eof)
    iq_msg.valid = driving_msg.valid

    if pose_frame is None:
      odometry = self._odometry_message(outputs, dropped_frames, main_stamp, live_calib_seen)
      if self._channel is not None:
        self._write_channel(main_stamp, execution_time, live_calib_seen, model_msg, driving_msg, odometry, iq_msg)
        return
      self._pub.send("modelV2", model_msg)
      self._pub.send("drivingModelData", driving_msg)
      self._pub.send("cameraOdometry", odometry)
      self._pub.send("iqDriveModelData", iq_msg)
      return

    if self._channel is not None:
      pose_outputs, pose_dropped = odometry_inputs(self._pose_now(main_stamp, pose_frame), dropped_frames)
      odometry = self._odometry_message(pose_outputs, pose_dropped, main_stamp, live_calib_seen)
      self._write_channel(main_stamp, execution_time, live_calib_seen, model_msg, driving_msg, odometry, iq_msg)
      return
    self._pub.send("modelV2", model_msg)
    self._pub.send("drivingModelData", driving_msg)
    self._pub.send("iqDriveModelData", iq_msg)
    self._submit_pose(main_stamp, pose_frame, dropped_frames, live_calib_seen, True)

  def _odometry_message(self, outputs: dict[str, np.ndarray], dropped_frames: int, main_stamp: CaptureStamp,
                        live_calib_seen: bool):
    pose_msg = messaging.new_message("cameraOdometry")
    populate_odometry_message(
      pose_msg,
      outputs,
      main_stamp.frame_id,
      dropped_frames,
      main_stamp.timestamp_eof,
      live_calib_seen,
    )
    return pose_msg

  def _write_channel(self, main_stamp: CaptureStamp, execution_time: float, live_calib_seen: bool,
                     model_msg, driving_msg, pose_msg, iq_msg) -> None:
    self._channel.write(main_stamp.frame_id, {
      "source": "small",
      "frame_id": main_stamp.frame_id,
      "timestamp_sof": int(main_stamp.timestamp_sof),
      "live_calib_seen": bool(live_calib_seen),
      "model_execution_time": float(execution_time),
      "msgs": {
        "modelV2": model_msg.to_bytes(),
        "drivingModelData": driving_msg.to_bytes(),
        "cameraOdometry": pose_msg.to_bytes(),
        "iqDriveModelData": iq_msg.to_bytes(),
      },
    })

  def _pose_failed(self, frame_id: int) -> PoseSample | None:
    self._pose_failures += 1
    self._pose_streak += 1
    if self._pose_failures == 1 or self._pose_failures % POSE_FAILURE_LOG_EVERY == 0:
      cloudlog.exception(f"pose source failed on frame {frame_id}, {self._pose_failures} failures")
      crashcap.capture_exception()
    return self._pose_source.failed()

  def _pose_now(self, main_stamp: CaptureStamp, pose_frame: PoseFrame) -> PoseSample:
    source = self._pose_source
    names = source.vision_input_names
    try:
      source.submit(main_stamp.frame_id, pose_frame.buffers(names), pose_frame.warps(names))
      sample = source.collect()[1]
      self._pose_streak = 0
      return sample
    except Exception:
      return self._pose_failed(main_stamp.frame_id) or failed_sample()

  def _submit_pose(self, main_stamp: CaptureStamp, pose_frame: PoseFrame, dropped_frames: int, live_calib_seen: bool,
                   publish: bool) -> None:
    source = self._pose_source
    names = source.vision_input_names
    resolved, sample = False, None
    try:
      source.submit(main_stamp.frame_id, pose_frame.buffers(names), pose_frame.warps(names))
    except Exception:
      resolved, sample = True, self._pose_failed(main_stamp.frame_id)
    stamp = CaptureStamp(main_stamp.frame_id, main_stamp.timestamp_sof, main_stamp.timestamp_eof)
    self._pose_pending = PendingOdometry(stamp, dropped_frames, live_calib_seen, publish, time.monotonic(), resolved, sample)

  def _collect_pose(self, timeout: float | None = 0.0) -> None:
    pending, self._pose_pending = self._pose_pending, None
    if pending is None:
      return
    sample = pending.sample
    if not pending.resolved:
      try:
        frame_id, sample = self._pose_source.collect(timeout)
        if frame_id != pending.main_stamp.frame_id:
          raise PoseSourceError(f"pose result is for frame {frame_id}, expected {pending.main_stamp.frame_id}")
        if timeout is not None and time.monotonic() - pending.submitted_at > POSE_STALE_S:
          raise PoseSourceError(f"pose result for frame {frame_id} is older than {POSE_STALE_S} s")
        self._pose_streak = 0
      except Exception:
        sample = self._pose_failed(pending.main_stamp.frame_id)
    if sample is None or not pending.publish:
      return
    outputs, dropped = odometry_inputs(sample, pending.dropped_frames)
    self._pub.send("cameraOdometry", self._odometry_message(outputs, dropped, pending.main_stamp, pending.live_calib_seen))

  def _release_runner(self) -> None:
    from iqpilot.talos.iqmodeld.models.runners.model_runner import close_runner
    pose_source = getattr(self, "_pose_source", None)
    if getattr(self, "_pose_pending", None) is not None:
      self._collect_pose(None)
    runners = [getattr(getattr(self, "_runtime", None), "model_runner", None), getattr(pose_source, "model_runner", None)]
    for runner in runners:
      if runner is None:
        continue
      try:
        close_runner(runner)
      except Exception:
        cloudlog.exception("iqmodeld: closing the model runner before exit failed")

  def _model_stale(self, big_at_start: bool) -> bool:
    stale = _loaded_model_stale(self._loaded_bundle, big_at_start)
    if stale:
      self._release_runner()
    return stale

  def _leave_when_offroad(self, offroad_since: float | None) -> float | None:
    if not (self._sub.seen["deviceState"] and not self._sub["deviceState"].started):
      return None
    offroad_since = offroad_since or time.monotonic()
    if time.monotonic() - offroad_since > OFFROAD_FRAMES_EXIT_S:
      # camerad outlives a drive for driver view and sentry; the model must not keep running on its frames
      cloudlog.warning("iqmodeld: offroad, going back to waiting loaded for the next drive")
      self._release_runner()
      sys.exit(0)
    return offroad_since

  def _overlap_allowed(self) -> bool:
    switch = self._switch
    return bool(self._overlap_wanted and self._overlap_cooldown <= 0 and self._warps.ready and self._gpu is None and self._channel is None and self._runtime.overlap_capable
                and not (switch is not None and switch.busy))

  def _sync_overlap(self) -> None:
    allowed = self._overlap_allowed()
    if allowed and self._overlap is None:
      from iqpilot.talos.iqmodeld.warp_prefetch import WarpPrefetcher
      self._runtime.set_overlap(True)
      self._overlap = WarpPrefetcher(self._cameras.pull, self._stage_pair, cores=[c for c in OVERLAP_CORES if cpu_online(c)])
      self._overlap.start()
      cloudlog.warning("iqmodeld: warp overlap on, the next frame is warped while the model runs")
    elif not allowed and self._overlap is not None:
      self._overlap.close()
      self._overlap = None
      self._runtime.set_overlap(False)
      cloudlog.warning("iqmodeld: warp overlap off")

  def _stage_pair(self, pair):
    main_buf, extra_buf = pair[0], pair[1]
    used = self._warp_pair
    main_warp, extra_warp = used
    names = self._runtime.model_runner.vision_input_names
    warped = self._runtime._warp_frames({name: extra_buf if "big" in name else main_buf for name in names},
                                        {name: extra_warp if "big" in name else main_warp for name in names})
    return warped, used

  def _next_frame(self):
    self._overlap_cooldown = max(0, self._overlap_cooldown - 1)
    self._sync_overlap()
    if self._overlap is None:
      return self._cameras.pull(), None, None
    try:
      staged = self._overlap.take(timeout=OVERLAP_TAKE_TIMEOUT_S)
    except queue.Empty:
      return None, None, None
    if staged is None:
      return None, None, None
    warped, used = staged.warped
    return staged.pair, warped, used

  def _collect_stale_pose(self) -> None:
    pending = self._pose_pending
    if pending is not None and time.monotonic() - pending.submitted_at > POSE_STALE_S:
      self._collect_pose()

  def _drop_if_warp_moved(self, used, main_warp, extra_warp) -> bool:
    if used is None:
      return False
    from iqpilot.talos.iqmodeld.warp_prefetch import COOLDOWN_FRAMES, MATRIX_TOLERANCE_PX, warp_drift_px
    size = next(iter(self._runtime.frame_sizes.values()))
    drift = warp_drift_px((main_warp, extra_warp), used, size)
    if drift <= MATRIX_TOLERANCE_PX:
      return False
    cloudlog.warning(f"iqmodeld: the warp matrix moved {drift:.2f} px since the frame was warped ahead, dropping it and warping serially for {COOLDOWN_FRAMES} frames")
    self._overlap_cooldown = COOLDOWN_FRAMES
    self._sync_overlap()
    return True

  def _skip_failed_finish(self, error: FailedFinish) -> None:
    self._failed_finishes += 1
    if self._failed_finishes >= FAILED_FINISH_LIMIT:
      raise error
    cloudlog.error(f"iqmodeld: {error}, frame not published, {self._failed_finishes} in a row")

  def serve(self) -> None:
    tick = 0
    starved_polls = 0
    offroad_since = None
    while True:
      pull_started = time.monotonic()
      try:
        frame_pair, warped_ahead, warped_with = self._next_frame()
      except FailedFinish as error:
        self._skip_failed_finish(error)
        self._overlap_cooldown = COOLDOWN_AFTER_FAILED_FINISH
        self._sync_overlap()
        continue
      except ConnectionError:
        cloudlog.warning("iqmodeld: cameras went away, restarting to wait loaded for the next drive")
        self._release_runner()
        sys.exit(0)
      if frame_pair is None:
        self._collect_stale_pose()
        starved_polls += 1
        if starved_polls >= _FRAME_STARVED_BACKOFF_POLLS:
          time.sleep(_FRAME_STARVED_BACKOFF_SECONDS)
        if starved_polls % _FRAME_STARVED_LOG_EVERY == 0:
          cloudlog.error(f"visionipc delivered no frames for {starved_polls} polls; model is not running")
        # a dead camerad still reads as connected, so a drive's end can also look like frames that never come
        if starved_polls % 20 == 0:
          self._sub.update(0)
          offroad_since = self._leave_when_offroad(offroad_since)
        continue

      if starved_polls:
        cloudlog.warning(f"visionipc recovered after {starved_polls} frameless polls")
        starved_polls = 0

      main_buf, extra_buf, main_stamp, extra_stamp = frame_pair
      frame_started = time.monotonic()
      waited_for_camera = frame_started - pull_started >= PULL_WAIT_IDLE_S
      if os.sched_getaffinity(0) != {MODEL_CORE}:
        _pin_to_model_core()
      self._sub.update(0)
      offroad_since = self._leave_when_offroad(offroad_since)
      self._adopt_fingerprinted_car_params()
      self._refresh_tunables(tick)
      self._frame_index += 1
      switch = self._switch
      if switch is not None and switch.phase is Phase.READY and switch.swap_ready(FrameContext(
          self._frame_index, 0.0, 0.0, True, {}, self._desire_logic.lane_change_state != log.LaneChangeState.off)):
        self._swap_runtime()

      vehicle_speed = max(self._sub["carState"].vEgo, 0.0)
      lat_horizon = self._runtime.lat_delay + self._runtime.LAT_SMOOTH_SECONDS + self._lat_smooth_extra_sec + DT_MDL
      long_horizon = self._long_action_delay + DT_MDL

      main_warp, extra_warp, live_calib_seen = self._warps.refresh(
        self._sub, self._cameras.layout.main_is_wide, self._cameras.layout.dual_camera
      )
      if self._drop_if_warp_moved(warped_with, main_warp, extra_warp):
        self._collect_stale_pose()
        continue
      self._warp_pair = (main_warp, extra_warp)
      dropped_frames, frame_drop_ratio, prepare_only = self._frame_meter.sample(main_stamp.frame_id)

      self._runtime.preloaded_warp = warped_ahead
      started_at = time.perf_counter()
      try:
        try:
          outputs = self._infer(main_buf, extra_buf, main_warp, extra_warp, vehicle_speed, lat_horizon, long_horizon,
                                main_stamp.timestamp_eof, main_stamp.frame_id)
        except Exception:
          if switch is None or switch.phase is not Phase.CONFIRMING:
            raise
          cloudlog.exception("iqmodeld: the switched model failed on its first frames, returning to the previous model")
          self._install_runtime(*switch.swap_failed())
          outputs = self._infer(main_buf, extra_buf, main_warp, extra_warp, vehicle_speed, lat_horizon, long_horizon,
                                main_stamp.timestamp_eof, main_stamp.frame_id)
      except FailedFinish as error:
        self._skip_failed_finish(error)
        self._collect_stale_pose()
        continue
      self._failed_finishes = 0
      if switch is not None and switch.blend.active and outputs is not None:
        outputs = switch.blend.shape(outputs)
      self._gpu_turn.mark(main_stamp.timestamp_sof)
      execution_time = time.perf_counter() - started_at
      self._collect_pose()
      execution_us = int(execution_time * 1_000_000)
      stage_summary = self._stage_times.add(getattr(self._runtime, "stage_ms", IDLE_STAGES), execution_time * 1e3)
      if stage_summary is not None:
        cloudlog.warning(f"iqmodeld stage ms p50/p95/max over {STAGE_LOG_FRAMES} frames: {stage_summary}")

      sample = PerfSample(
        frame_id=main_stamp.frame_id,
        model_eval_us=execution_us,
        model_dropped_frames=dropped_frames,
        model_backlog=max(0, dropped_frames),
      )
      self._perf_ring.push(sample)
      if dropped_frames > 0 or execution_us >= IQMODEL_EVAL_WARN_US:
        severity = "warning"
        if dropped_frames > 0 or execution_us >= IQMODEL_EVAL_ERROR_US:
          severity = "error"
        self._perf.emit(
          "iqmodeld_dropped_frames" if dropped_frames > 0 else "iqmodeld_slow_eval",
          severity=severity,
          frame_id=main_stamp.frame_id,
          total_time_us=execution_us,
          dropped_frames=dropped_frames,
          backlog=max(0, dropped_frames),
          samples=self._perf_ring.snapshot(),
          detail=(
            f"model_eval_us={execution_us} dropped_frames={dropped_frames} prepare_only={int(prepare_only)} "
            f"road_frame_id={self._sub['roadCameraState'].frameId} frame_index={self._frame_index} "
            f"frame_imports={getattr(self._runtime, 'frame_imports', 0)} stages="
            + ",".join(f"{name}={value:.1f}" for name, value in zip(STAGE_NAMES, getattr(self._runtime, "stage_ms", IDLE_STAGES), strict=False))
            + ("" if self._pose_source is None else f" pose_failures={self._pose_failures} pose_streak={self._pose_streak}")
          ),
          min_interval_s=0.25,
        )

      pose_frame = None if self._pose_source is None else PoseFrame(main_buf, extra_buf, main_warp, extra_warp)
      if outputs is not None:
        self._publish(
          outputs,
          main_stamp,
          extra_stamp,
          self._sub["roadCameraState"].frameId,
          frame_drop_ratio,
          dropped_frames,
          execution_time,
          live_calib_seen,
          lat_horizon,
          long_horizon,
          vehicle_speed,
          pose_frame,
        )
        after_publish = getattr(self._runtime.model_runner, "aux_after_publish", None)
        if after_publish is not None:
          after_publish()
      elif pose_frame is not None:
        self._submit_pose(main_stamp, pose_frame, dropped_frames, live_calib_seen, False)

      self._frame_meter.commit(main_stamp.frame_id)
      if switch is not None and switch.busy and outputs is not None:
        self._advance_switch(switch, outputs, main_buf, extra_buf, main_warp, extra_warp, vehicle_speed, lat_horizon,
                             long_horizon, main_stamp.timestamp_eof, frame_started, waited_for_camera, dropped_frames)
      tick += 1
      if tick == _HEAP_RELEASE_TICK:
        release_heap()


def main(demo: bool = False, channel_path: str | None = "auto"):
  if channel_path == "auto":
    channel_path = None
    params = Params()
    from iqpilot.talos.iqmodeld.egpu_helpers import egpu_selected
    if params.get_bool("IQEmacEnabled") or egpu_selected(params):
      from iqpilot.talos.iqmodeld.model_channel import SMALL_CHANNEL
      channel_path = SMALL_CHANNEL
  try:
    InferenceDaemon(demo=demo, channel_path=channel_path).serve()
  except BaseException as error:
    record_exit(EARLY_MODEL_PID, exit_status(error))
    raise


__all__ = [
  "PROCESS_NAME",
  "CaptureStamp",
  "ReplayLedger",
  "NeuralEngineState",
  "CameraIngress",
  "FramePairer",
  "CalibrationAtlas",
  "FrameDropMeter",
  "InferenceDaemon",
  "main",
]


if __name__ == "__main__":
  try:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="Run iqmodeld in demo mode.")
    args = parser.parse_args()
    main(demo=args.demo)
  except KeyboardInterrupt:
    cloudlog.warning(f"child {PROCESS_NAME} got SIGINT")
  except Exception:
    crashcap.capture_exception()
    raise
