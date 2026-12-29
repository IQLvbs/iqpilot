"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import os
import hashlib
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
from iqpilot.cereal import custom
from iqpilot.common.utils import mem_available_mb
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.hardware.hw import Paths as _hw_paths
from iqpilot.talos.iqmodeld.models.helpers import (
  bundle_runs_on_this_gpu, default_model_bundle, ensure_default_model_files, get_active_bundle as _fetch_bundle,
  is_default_bundle, require_bundle_runtime,
)
from iqpilot.talos.iqmodeld.models.meow_meta import adopt as adopt_meta, model_record

if TYPE_CHECKING:
  from iqpilot.talos.iqmodeld.native.iqmodel_pyx import GpuMemorySlot, RoadProjector
else:
  def _resolve_native_types() -> tuple[Any, Any]:
    try:
      from iqpilot.talos.iqmodeld.native.iqmodel_pyx import GpuMemorySlot as iq_clmem
      from iqpilot.talos.iqmodeld.native.iqmodel_pyx import RoadProjector as iq_frame
      return iq_clmem, iq_frame
    except (ModuleNotFoundError, ImportError):
      return Any, Any

  GpuMemorySlot, RoadProjector = _resolve_native_types()

NumpyDict = dict[str, np.ndarray]
ShapeDict = dict[str, tuple[int, ...]]
SliceDict = dict[str, slice]
CLMemDict = dict[str, GpuMemorySlot]
FrameDict = dict[str, RoadProjector]

ModelType = custom.IQModelManager.Model.Type
Model = custom.IQModelManager.Model

SEND_RAW_PRED = os.getenv("SEND_RAW_PRED")
CUSTOM_MODEL_PATH = _hw_paths.model_root()

_META_FIELDS = ("input_shapes", "output_slices")


_META_MAX_BYTES = 1 << 20

MODEL_LOAD_MEMORY_WAIT_S = 90.0
MODEL_LOAD_MEMORY_FALLBACK_S = 15.0
MODEL_LOAD_MEMORY_RECOVERY_MB = 64


def wait_for_model_load_memory(need_mb: int, timeout_s: float = MODEL_LOAD_MEMORY_WAIT_S) -> None:
  if mem_available_mb() >= need_mb:
    return
  import gc
  gc.collect()
  start = time.monotonic()
  deadline = start + timeout_s
  avail = mem_available_mb()
  start_avail = avail
  while avail < need_mb and time.monotonic() < deadline:
    cloudlog.warning(f"model load deferring: {avail}MB available < {need_mb}MB needed; waiting for memory to settle")
    time.sleep(min(5.0, max(0.0, deadline - time.monotonic())))
    gc.collect()
    avail = mem_available_mb()
    if time.monotonic() - start >= MODEL_LOAD_MEMORY_FALLBACK_S and avail < start_avail + MODEL_LOAD_MEMORY_RECOVERY_MB:
      break
  if avail < need_mb:
    raise RuntimeError(f"insufficient memory to load model: {avail}MB available < {need_mb}MB needed")


def verify_model_artifact(artifact, max_bytes: int | None = None) -> str:
  path = os.path.join(CUSTOM_MODEL_PATH, artifact.fileName)
  if max_bytes is not None and os.path.getsize(path) > max_bytes:
    raise ValueError(f"metadata artifact {artifact.fileName} is artifact-sized; refusing to unpickle")
  expected = getattr(getattr(artifact, "downloadUri", None), "sha256", "") or ""
  if expected:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
      for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    if digest.hexdigest() != expected:
      os.unlink(path)
      raise RuntimeError(f"model artifact SHA mismatch: {artifact.fileName}; deleted stale cached file")
  return path


def check_model_load_memory(bundle, timeout_s: float = MODEL_LOAD_MEMORY_WAIT_S, wait: bool = True) -> None:
  paths = [os.path.join(CUSTOM_MODEL_PATH, m.artifact.fileName) for m in _qcom_models(bundle)]
  size = sum(os.path.getsize(path) for path in paths if os.path.isfile(path))
  if not size:
    return
  need_mb = int(size / (1024 * 1024) * 2.5) + 256
  if wait:
    wait_for_model_load_memory(need_mb, timeout_s=timeout_s)
    return
  avail = mem_available_mb()
  if avail < need_mb:
    raise RuntimeError(f"insufficient memory to load model: {avail}MB available < {need_mb}MB needed")


def close_runner(runner) -> None:
  closed = set()
  for value in list(vars(runner).values()) + [getattr(runner, "model", None)]:
    close = getattr(value, "close", None)
    if callable(close) and id(value) not in closed:
      closed.add(id(value))
      close()


def load_pickle(path: str) -> Any:
  from iqpilot.talos.iqmodeld.models.iqc import load_pickle as sealed_pickle
  return sealed_pickle(path)


def load_big_model_pickle(path: str) -> Any:
  wait_for_model_load_memory(int(os.path.getsize(path) / (1024 * 1024) * 2.5) + 256)
  return load_pickle(path)


def _pickled_record(metadata_filename):
  path = os.path.join(CUSTOM_MODEL_PATH, metadata_filename)
  if os.path.getsize(path) > _META_MAX_BYTES:
    raise ValueError(f"metadata pkl {metadata_filename} is artifact-sized, refusing to unpickle it")
  return load_pickle(path)


def load_model_record(artifact_filename, metadata_filename=""):
  if artifact_filename and artifact_filename.endswith(".meow"):
    try:
      record = model_record(os.path.join(CUSTOM_MODEL_PATH, artifact_filename))
    except Exception:
      cloudlog.exception(f"unreadable meta in {artifact_filename}")
      record = None
    if record is not None:
      return record
  if metadata_filename:
    return _pickled_record(metadata_filename)
  return {}


def load_artifact_metadata(artifact_filename, metadata_filename=""):
  try:
    blob = load_model_record(artifact_filename, metadata_filename)
    return tuple(blob.get(field, {}) for field in _META_FIELDS)
  except Exception:
    cloudlog.exception(f"unreadable model metadata for {artifact_filename}, continuing without it")
    return tuple({} for _ in _META_FIELDS)


def load_artifact_contract(artifact_filename, metadata_filename=""):
  try:
    blob = load_model_record(artifact_filename, metadata_filename)
    return {key: blob[key] for key in ("input_names", "output_heads", "output_len") if blob.get(key) is not None}
  except Exception:
    cloudlog.exception(f"unreadable model metadata for {artifact_filename}, continuing without its iq contract")
    return {}


def load_model_record_safe(artifact_filename, metadata_filename=""):
  try:
    return load_model_record(artifact_filename, metadata_filename)
  except Exception:
    cloudlog.exception(f"unreadable model metadata for {artifact_filename}, continuing without it")
    return {}


def metadata_file_name(model) -> str:
  return getattr(getattr(model, "metadata", None), "fileName", "") or ""


@dataclass
class ArtifactSpec:
  model: Any
  metadata: Any = None
  input_shapes: ShapeDict = field(default_factory=dict)
  output_slices: SliceDict = field(default_factory=dict)
  record: dict = field(default_factory=dict)

  def __post_init__(self):
    self.metadata = self.model.metadata
    if metadata_file_name(self.model):
      verify_model_artifact(self.metadata, _META_MAX_BYTES)
    self.record = load_model_record_safe(self.model.artifact.fileName, metadata_file_name(self.model))
    self.input_shapes, self.output_slices = (self.record.get(field, {}) for field in _META_FIELDS)


ModelData = ArtifactSpec


def _refuse_runtime_declarations(records: list[dict]) -> None:
  contracts = [record for record in records if record.get("iq_contract")]
  if not contracts:
    return
  from iqpilot.talos.iqmodeld.models.iqmodel_contract import DECLARATIONS
  declared = sorted({key for record in contracts for key in DECLARATIONS if record.get(key) is not None})
  if declared:
    raise ValueError(f"iqmodeld: only the flat-navsplit runner implements {declared}; refusing to run the graph without them")


class RunnerRoot:

  parser_method_dict: dict
  _model_data: "ArtifactSpec | None"

  def _slice_outputs(self, model_outputs):
    raise NotImplementedError


class ModelRunner(RunnerRoot):

  reads_runtime_declarations = False

  def __init__(self, bundle=None):
    active = bundle if bundle is not None else _fetch_bundle()
    if not active:
      raise ValueError("runner started without an active model bundle")
    self.bundle = active
    self.using_default_fallback = False
    self.fallback_reason = ""

    self.models = {spec.type.raw: ArtifactSpec(spec) for spec in _qcom_models(active)}
    if not self.reads_runtime_declarations:
      _refuse_runtime_declarations([spec.record for spec in self.models.values()])
    self.is_20hz_3d = False
    self.is_20hz = active.is20hz
    self.inputs = {}
    self.parser_method_dict = {}
    self._model_data = None
    self._parser = self._constants = None

  def _active_spec(self):
    spec = self._model_data
    if spec is None:
      raise ValueError("Model data is not available. Ensure the model is loaded correctly.")
    return spec

  _SPEC_VIEW = frozenset(("input_shapes", "output_slices"))

  def __getattr__(self, name):
    if name == "constants":
      return self._constants
    if name == "vision_input_names":
      return list(self._active_spec().input_shapes)
    if name in ModelRunner._SPEC_VIEW:
      return getattr(self._active_spec(), name)
    raise AttributeError(name)

  def prepare_inputs(self, imgs_cl, numpy_inputs, frames):
    raise NotImplementedError

  def _run_model(self):
    raise NotImplementedError

  def run_model(self):
    return self._run_model()

  def _slice_outputs(self, model_outputs):
    sliced = {}
    for tag, span in self._active_spec().output_slices.items():
      sliced[tag] = model_outputs[np.newaxis, span]
    if SEND_RAW_PRED:
      sliced["raw_pred"] = model_outputs.copy()
    return sliced



def _qcom_models(bundle) -> list:
  return [m for m in bundle.models if m.type.raw != ModelType.usbeMac]


def _is_stock_supercombo_layout(model) -> bool:
  metadata_name = metadata_file_name(model)
  if model.type.raw != ModelType.supercombo:
    return False
  from iqpilot.talos.iqmodeld.models.split_model_constants import SplitModelConstants as C
  if metadata_name and getattr(getattr(model.metadata, "downloadUri", None), "sha256", ""):
    verify_model_artifact(model.metadata, _META_MAX_BYTES)
  shapes, slices = load_artifact_metadata(model.artifact.fileName, metadata_name)
  features, hidden, plan = shapes.get("features_buffer"), slices.get("hidden_state"), slices.get("plan")
  if not (features and hidden and plan and "desire_pulse" in shapes and len(features) == 3):
    return False
  return hidden.stop - hidden.start == features[2] and plan.stop - plan.start == 2 * C.IDX_N * C.PLAN_WIDTH


def _is_stateful_bundle(bundle) -> bool:
  models = _qcom_models(bundle)
  return len(models) == 1 and models[0].artifact.fileName.startswith("driving_stateful_")


def _optional_private_runner(bundle):
  models = _qcom_models(bundle)
  if sum("navsplit" in m.artifact.fileName for m in models) != 1:
    return None
  from iqpilot.talos.iqmodeld.models.runners.flat_navsplit_runner import build_runner
  return build_runner(bundle)


def bundle_is_retired(bundle) -> bool:
  from iqpilot.talos.iqmodeld.models import helpers as model_helpers
  check = getattr(model_helpers, "is_retired_artifact", None)
  if bundle is None:
    return False
  if check is None:
    cloudlog.error("iqmodeld: retired-model check unavailable; refusing the bundle")
    return True
  try:
    return bool(check(bundle, CUSTOM_MODEL_PATH))
  except Exception:
    cloudlog.exception("iqmodeld: retired-model check failed; refusing the bundle")
    return True


def get_model_runner(bundle=None, shadow: bool = False) -> "ModelRunner":
  if bundle is None:
    bundle = _fetch_bundle()
  elif not shadow:
    raise ValueError("an explicit bundle is only for shadow runners")
  using_default_fallback = False
  if shadow:
    if bundle is None or not bundle_runs_on_this_gpu(bundle):
      raise ValueError("shadow bundle has no meowgrad artifacts")
    if bundle_is_retired(bundle):
      raise ValueError("shadow bundle is a retired model")
    require_bundle_runtime(bundle, CUSTOM_MODEL_PATH)
    check_model_load_memory(bundle, wait=False)
    return _runner_for(bundle, False)
  fallback_reason = ""
  if bundle is not None and not bundle_runs_on_this_gpu(bundle):
    fallback_reason = f"{getattr(bundle, 'displayName', None) or getattr(bundle, 'internalName', '?')} has no model files this device can run"
    cloudlog.error(f"iqmodeld: {getattr(bundle, 'internalName', '?')} has no meowgrad artifacts; running the default")
    bundle = None
    using_default_fallback = True
  if bundle is not None and bundle_is_retired(bundle):
    fallback_reason = f"{getattr(bundle, 'displayName', None) or getattr(bundle, 'internalName', '?')} is a retired model"
    cloudlog.error(f"iqmodeld: {getattr(bundle, 'internalName', '?')} is a retired model; running the default")
    bundle = None
    using_default_fallback = True
  if bundle is None or not _qcom_models(bundle):
    bundle = default_model_bundle()
  elif is_default_bundle(bundle):
    ensure_default_model_files()
  from meowgrad.runtime import EncryptedModelUnavailable
  try:
    require_bundle_runtime(bundle, CUSTOM_MODEL_PATH)
  except EncryptedModelUnavailable as exc:
    cloudlog.warning(f"iqmodeld: {exc}; running the default model")
    bundle = default_model_bundle()
    require_bundle_runtime(bundle, CUSTOM_MODEL_PATH)
    using_default_fallback = True
    fallback_reason = str(exc)
  check_model_load_memory(bundle)
  return _runner_for(bundle, using_default_fallback, fallback_reason)


def _open_once(model):
  from meowgrad import MeowModel
  opened = MeowModel(os.path.join(CUSTOM_MODEL_PATH, model.artifact.fileName))
  meta = getattr(opened, "meta", None)
  if isinstance(meta, dict):
    adopt_meta(os.path.join(CUSTOM_MODEL_PATH, model.artifact.fileName), meta)
  return opened


def _runner_for(bundle, using_default_fallback: bool, fallback_reason: str = "") -> "ModelRunner":
  private_runner = _optional_private_runner(bundle)
  if private_runner is not None:
    private_runner.using_default_fallback = using_default_fallback
    private_runner.fallback_reason = fallback_reason
    return private_runner
  models = _qcom_models(bundle)
  if len(models) == 1:
    from iqpilot.talos.iqmodeld.models.runners.meowgrad_runner import MeowStockSupercomboRunner, MeowRunner
    if _is_stateful_bundle(bundle):
      from iqpilot.talos.iqmodeld.models.runners.meowgrad_runner import MeowStatefulRunner
      runner = MeowStatefulRunner(bundle)
    else:
      opened = _open_once(models[0])
      if _is_stock_supercombo_layout(models[0]):
        runner = MeowStockSupercomboRunner(bundle, model=opened)
      else:
        runner = MeowRunner(models[0].type.raw, bundle, model=opened)
  else:
    from iqpilot.talos.iqmodeld.models.runners.meowgrad_runner import MeowSplitRunner
    runner = MeowSplitRunner(bundle)
  runner.using_default_fallback = using_default_fallback
  runner.fallback_reason = fallback_reason
  return runner
