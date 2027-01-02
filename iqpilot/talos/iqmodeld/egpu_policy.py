"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

from iqpilot.talos.iqmodeld.temporal_state import MODEL_INPUT_SPEC, TemporalInputState, spec_from_meta
import math

import numpy as np

POLICY_FORMAT = 2
STATEFUL_POLICY_FORMAT = 4
STATEFUL_IMAGE_INPUT = "new_img"
STATEFUL_OUTPUT = "outputs"
STATEFUL_BASE_FEEDS = ("desire", "traffic_convention", "action_t")
STATEFUL_FEED_DEFAULTS = {"fidx": 3.0, "behavior_cond": 1.0}
BEHAVIOR_COND_INPUT = "behavior_cond"
MODEL_FIDX_REFRESH_FRAMES = 20


def packed_layout(input_spec: dict) -> tuple[dict[str, tuple[int, ...]], list[int]]:
  dp = input_spec["desire_pulse"][0]
  fb = input_spec["features_buffer"][0]
  shapes = {
    "desire": (dp[2],),
    "traffic_convention": tuple(input_spec["traffic_convention"][0]),
    "action_t": tuple(input_spec["action_t"][0]),
    "prev_feat": (fb[0], math.prod(fb[2:])),
  }
  return shapes, [math.prod(s) for s in shapes.values()]


def queue_shapes(input_spec: dict, frame_skip: int) -> dict[str, tuple[tuple[int, ...], str]]:
  img = input_spec["img"][0]
  fb = input_spec["features_buffer"][0]
  dp = input_spec["desire_pulse"][0]
  n_frames = img[1] // 6
  img_buf = (frame_skip * (n_frames - 1) + 1, 6, img[2], img[3])
  return {
    "img_q": (img_buf, "uint8"),
    "big_img_q": (img_buf, "uint8"),
    "feat_q": ((frame_skip * fb[1], fb[0], math.prod(fb[2:])), "float32"),
    "desire_q": ((frame_skip * dp[1], dp[0], dp[2]), "float32"),
  }


class PolicyRunner:
  pass


def state_pairs(input_spec: dict, declared: dict | None = None) -> dict[str, str]:
  if declared:
    return {name: declared[name] for name in input_spec if name in declared}
  return {name: f"next_{name}" for name in input_spec if name.startswith("state_")}


def is_stateful_spec(input_spec: dict) -> bool:
  return STATEFUL_IMAGE_INPUT in input_spec and bool(state_pairs(input_spec))


def stateful_packed_layout(input_spec: dict, pairs: dict[str, str]) -> tuple[dict[str, tuple[int, ...]], list[int]]:
  shapes = {name: tuple(shape) for name, (shape, _) in input_spec.items() if name != STATEFUL_IMAGE_INPUT and name not in pairs}
  return shapes, [math.prod(s) for s in shapes.values()]


class _ParamFeed:
  PARAM = ""

  def __init__(self, params):
    self._params = params
    self._frames = 0
    self._value = self._read()

  def _read(self) -> np.ndarray:
    return np.array([self._params.get(self.PARAM, return_default=True)], dtype=np.float32)

  def next(self) -> np.ndarray:
    self._frames += 1
    if self._frames % MODEL_FIDX_REFRESH_FRAMES == 0:
      self._value = self._read()
    return self._value


class ModelFidxFeed(_ParamFeed):
  PARAM = "ModelFidx"


class ModelBehaviorFeed(_ParamFeed):
  PARAM = "ModelBehaviorCond"


class _StatefulFeed:
  def _pulse(self, desire_pulse: np.ndarray) -> np.ndarray:
    cur = np.asarray(desire_pulse, dtype=np.float32).reshape(-1)
    pulse = np.where(cur - self._prev_desire > 0.99, cur, 0)
    pulse[0] = 0
    self._prev_desire[:] = cur
    return pulse

  def _fill(self, views: dict, desire_pulse, traffic_convention, action_t, extras: dict | None = None) -> None:
    if "desire" in views:
      views["desire"][:] = self._pulse(desire_pulse).reshape(views["desire"].shape)
    views["traffic_convention"][:] = np.asarray(traffic_convention, dtype=np.float32).reshape(views["traffic_convention"].shape)
    views["action_t"][:] = np.asarray(action_t, dtype=np.float32).reshape(views["action_t"].shape)
    for name in self._extra_names:
      value = extras.get(name) if extras else None
      default = STATEFUL_FEED_DEFAULTS.get(name, 0)
      views[name][:] = default if value is None else np.asarray(value, dtype=np.float32).reshape(views[name].shape)


class StatefulPolicyRunner(_StatefulFeed, PolicyRunner):
  pass


class EgpuPipelineError(RuntimeError):
  pass


class EgpuOutputInvalid(EgpuPipelineError):
  pass


class EgpuPipeline:

  def __init__(self, meta: dict, infer_fn):
    if meta.get("split"):
      raise EgpuPipelineError(f"model {meta['key']} is a split model; eGPU v1 runs fused models only")
    self.meta = meta
    self.infer_fn = infer_fn
    self.stateful = isinstance(infer_fn, StatefulPolicyRunner)
    self.state = None if self.stateful else TemporalInputState(meta["frame_skip"], spec_from_meta(meta) or MODEL_INPUT_SPEC)
    self.hidden_slice = meta["output_slices"]["hidden_state"]
    self.output_len = int(meta["output_len"])

  def run(self, warped: np.ndarray, desire_vec: np.ndarray, traffic_convention: np.ndarray,
          action_t: np.ndarray, extras: dict | None = None) -> np.ndarray:
    if self.stateful:
      out = np.asarray(self.infer_fn.run(warped, desire_vec, traffic_convention, action_t, extras), dtype=np.float32).reshape(-1)
    elif isinstance(self.infer_fn, PolicyRunner):
      out = np.asarray(self.infer_fn.run(warped, desire_vec, traffic_convention, action_t), dtype=np.float32).reshape(-1)
    else:
      inputs = self.state.push_and_materialize(warped, desire_vec, traffic_convention, action_t)
      out = np.asarray(self.infer_fn(inputs), dtype=np.float32).reshape(-1)
    self._check(out)
    if not isinstance(self.infer_fn, PolicyRunner):
      self.state.note_hidden_state(out, self.hidden_slice)
    return out

  @property
  def warm_frames(self) -> int:
    return self.infer_fn.warm_frames if self.stateful else 1 << 30

  def reset_state(self) -> None:
    if self.stateful:
      self.infer_fn.reset()

  def _check(self, out: np.ndarray) -> None:
    if out.shape[0] != self.output_len:
      raise EgpuPipelineError(f"eGPU output length {out.shape[0]} != {self.output_len}")
    if not np.isfinite(out).all():
      raise EgpuOutputInvalid("eGPU output contains non-finite values")


def make_big_channel_payload(frame_id: int, live_calib_seen: bool, execution_time: float,
                             egpu_exec_ms: float, msgs: dict[str, bytes]) -> dict:
  return {
    "source": "egpu_big",
    "frame_id": int(frame_id),
    "live_calib_seen": bool(live_calib_seen),
    "model_execution_time": float(execution_time),
    "egpu_exec_ms": float(egpu_exec_ms),
    "msgs": msgs,
  }
