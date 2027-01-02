#!/usr/bin/env python3
"""
Copyright (c) IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import copy
import hashlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

from iqpilot.cereal import custom
from iqpilot.common.basedir import BASEDIR
from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog
from iqpilot.common.superuser_claim import is_indigo_row, verified_indigo, verified_superuser
from iqpilot._proprietary_loader import ProprietaryModuleMissing, load_private_module
from iqpilot.system.hardware.hw import Paths


def is_iqmodel_row(bundle) -> bool:
  return True


def is_starter_row(bundle, params=None, model_root=None) -> bool:
  return False


def superuser_row_allowed(bundle, params) -> bool:
  if is_iqmodel_row(bundle) and not (verified_superuser(params) or verified_indigo(params)) and not is_starter_row(bundle, params):
    return False
  if getattr(bundle, "environment", "") != "superuser" or verified_superuser(params):
    return True
  return is_indigo_row(bundle) and verified_indigo(params)


def require_bundle_runtime(bundle, model_root) -> None:
  raise ProprietaryModuleMissing("iqpilot_private.models.helpers is not installed")


try:
  load_private_module(__name__, "iqpilot_private.models.helpers")
except ProprietaryModuleMissing:
  try:
    from konn3kt_private.models.helpers import *  # noqa: F403
  except ImportError:
    pass


ModelBundle = custom.IQModelManager.ModelBundle
Runner = custom.IQModelManager.Runner
_MODEL_ROOT = Path(Paths.model_root())
_ACTIVE_BUNDLE_KEY = "ModelManager_ActiveBundle"
_SHIPPED_DEFAULT_FILE = "novaspark.meow"
_MODELS_CACHE_KEY = "ModelManager_ModelsCache"
_RUNNER_CACHE_KEY = "ModelRunnerTypeCache"
_DOWNLOAD_INDEX_KEY = "ModelManager_DownloadIndex"
_PENDING_INDEX_KEY = "ModelManager_PendingIndex"
_PENDING_MODEL_RESTORE_FILE = "/data/k3_pending_model_restore"
_TINYGRAD_RUNNER = int(Runner.tinygrad)
_SNPE_RUNNER = int(Runner.snpe)

_DEFAULT_MODEL_FILE = "novaspark.meow"
_LEGACY_DEFAULT_FILES = ("driving_supercombo_novaspark.meow", "driving_supercombo_novaspark_metadata.pkl")


def _store_default_dir() -> Path:
  from iqpilot.talos.iqmodeld import shipped_models
  return shipped_models.entry_path(shipped_models.load_manifest()["default"]).parent


_DEFAULT_MODEL_DIR = next((d for d in (_store_default_dir(),
                                       Path(__file__).resolve().parents[1] / "default_model",
                                       Path(BASEDIR) / "iqpilot" / "talos" / "iqmodeld" / "default_model")
                           if (d / _DEFAULT_MODEL_FILE).is_file()), _store_default_dir())
_DEFAULT_BUNDLE_REF = "default"
_digests: dict[tuple, str] = {}
_STATIC_DESCRIPTOR = {
  "displayName": "Default (NovaSpark)",
  "environment": "development",
  "generation": 12,
  "index": 93,
  "internalName": "NovaSpark",
  "is20hz": True,
  "minimumSelectorVersion": 19,
  "overrides": [{"key": "folder", "value": "World Models"}, {"key": "lat", "value": ".1"}, {"key": "long", "value": ".3"}],
  "ref": "default",
  "runner": "tinygrad",
  "status": "notDownloading",
  "modelType": "supercombo",
}


def get_default_model_bundle(_bundles):
  return None


def _coerce_runner_value(value) -> int | None:
  raw = getattr(value, "raw", value)
  try:
    return int(raw)
  except (TypeError, ValueError):
    return None


def _bundle_models(bundle) -> list:
  models = getattr(bundle, "models", None)
  return list(models) if models is not None else []


def _bundle_needs_runtime_upgrade(bundle) -> bool:
  if bundle is None:
    return False

  if _coerce_runner_value(getattr(bundle, "runner", None)) == _SNPE_RUNNER:
    return True

  for model in _bundle_models(bundle):
    file_name = getattr(getattr(model, "artifact", None), "fileName", "") or ""
    if file_name.endswith(".thneed"):
      return True

  return False


def _load_cached_manifest_bundles(params: Params):
  cached = params.get(_MODELS_CACHE_KEY) or {}
  bundles = []
  for raw_bundle in cached.get("bundles", []):
    try:
      if raw_bundle.get("kind") == "lfg":
        continue
      min_selector_version = int(raw_bundle.get("minimumSelectorVersion", raw_bundle.get("minimum_selector_version", 0)))
      compatibility_view = dict(raw_bundle)
      compatibility_view["minimumSelectorVersion"] = min_selector_version
      is_compatible = globals().get("is_bundle_version_compatible")
      if is_compatible is not None and not is_compatible(compatibility_view):
        continue

      if "short_name" in raw_bundle:
        from iqpilot.talos.iqmodeld.models.fetcher import ManifestDecoder
        bundles.append(ManifestDecoder._decode_bundle(raw_bundle))
      elif "internalName" in raw_bundle:
        bundles.append(ModelBundle(**raw_bundle))
    except Exception:
      continue
  return bundles


def _bundle_match_key(bundle) -> tuple[str | None, str | None, str | None]:
  return (
    getattr(bundle, "ref", None),
    getattr(bundle, "internalName", None),
    getattr(bundle, "displayName", None),
  )


def _find_runtime_upgrade(bundle, params: Params, available_bundles=None):
  if not _bundle_needs_runtime_upgrade(bundle):
    return bundle

  candidate_bundles = available_bundles if available_bundles is not None else _load_cached_manifest_bundles(params)
  ref, internal_name, display_name = _bundle_match_key(bundle)

  for candidate in candidate_bundles:
    if getattr(candidate, "ref", None) and getattr(candidate, "ref", None) == ref:
      return candidate

  for candidate in candidate_bundles:
    if getattr(candidate, "internalName", None) == internal_name:
      return candidate

  for candidate in candidate_bundles:
    if getattr(candidate, "displayName", None) == display_name:
      return candidate

  return None


def bundle_files_ready(bundle) -> bool:
  if bundle is None or not _bundle_models(bundle):
    return False

  for model in _bundle_models(bundle):
    artifact = getattr(model, "artifact", None)
    metadata = getattr(model, "metadata", None)
    for file_name in (getattr(metadata, "fileName", None), getattr(artifact, "fileName", None)):
      if file_name and not (_MODEL_ROOT / file_name).is_file():
        return False
  return True


def persist_active_bundle(params: Params, bundle) -> None:
  params.put(_ACTIVE_BUNDLE_KEY, bundle.to_dict())
  params.remove(_RUNNER_CACHE_KEY)


def _file_sha256(path: Path) -> str:
  st = path.stat()
  key = (str(path), st.st_size, st.st_mtime_ns)
  if key not in _digests:
    with path.open("rb") as stream:
      _digests[key] = hashlib.file_digest(stream, "sha256").hexdigest()
  return _digests[key]


_staged_digests: dict[tuple, str] = {}


def _identity(path: Path) -> tuple:
  st = path.stat()
  return (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _staged_sha256(path: Path) -> str:
  key = _identity(path)
  if key in _staged_digests:
    return _staged_digests[key]
  with path.open("rb") as stream:
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
  if _identity(path) == key:
    _staged_digests[key] = digest
  return digest


def _store_entry_digest(path: Path) -> str | None:
  try:
    from iqpilot.talos.iqmodeld import shipped_models
    entry = shipped_models.load_manifest()["default"]
    if path == shipped_models.entry_path(entry) and path.stat().st_size == int(entry["size"]):
      return str(entry["sha256"]).lower()
  except (OSError, KeyError, ValueError, TypeError):
    pass
  return None


def _shipped_digest(src: Path) -> str:
  return _store_entry_digest(src) or _file_sha256(src)


def _default_pairs(bundle_dict: dict) -> list[tuple[Path, Path]]:
  return [(_DEFAULT_MODEL_DIR / name, _MODEL_ROOT / name) for name in _default_bundle_filenames(bundle_dict)]


def _staged_matches(src: Path, dst: Path, expected: str) -> bool:
  if not dst.is_file():
    return False
  st = dst.stat()
  return st.st_size == src.stat().st_size and st.st_nlink == 1 and _staged_sha256(dst) == expected


def prime_default_model_digest() -> None:
  try:
    for src, dst in _default_pairs(_load_default_bundle_dict()):
      if src.is_file():
        _staged_matches(src, dst, _shipped_digest(src))
  except OSError:
    pass


def _descriptor_bundle_dict(descriptor: dict, digest: str) -> dict:
  bundle = {k: v for k, v in descriptor.items() if k != "modelType"}
  bundle["models"] = [{"type": descriptor.get("modelType", "supercombo"),
                       "artifact": {"fileName": _DEFAULT_MODEL_FILE, "downloadUri": {"sha256": digest}}}]
  return bundle


def _load_default_bundle_dict() -> dict:
  from iqpilot.talos.iqmodeld.models.meow_meta import read_descriptor_cache
  path = _DEFAULT_MODEL_DIR / _DEFAULT_MODEL_FILE
  st = path.stat()
  cached = read_descriptor_cache(str(_MODEL_ROOT))
  if cached and cached["size"] == st.st_size and cached["mtime_ns"] == st.st_mtime_ns:
    return _descriptor_bundle_dict(cached["descriptor"], cached["sha256"])
  digest = _shipped_digest(path)
  if cached and cached["sha256"] == digest:
    return _descriptor_bundle_dict(cached["descriptor"], digest)
  return _descriptor_bundle_dict(copy.deepcopy(_STATIC_DESCRIPTOR), digest)


def default_model_name() -> str:
  try:
    return _load_default_bundle_dict().get("displayName") or "Default"
  except Exception:
    return "Default"


def _default_bundle_filenames(bundle_dict: dict) -> list[str]:
  return [model["artifact"]["fileName"] for model in bundle_dict.get("models", [])
          if model.get("artifact") and model["artifact"].get("fileName")]


def is_default_bundle(bundle) -> bool:
  return bool(bundle is not None and getattr(bundle, "ref", None) == _DEFAULT_BUNDLE_REF)


def _purge_legacy_default_files(params: Params = None) -> None:
  try:
    stored = (Params() if params is None else params).get(_ACTIVE_BUNDLE_KEY)
  except Exception:
    return
  in_use = set()
  if isinstance(stored, dict):
    for model in stored.get("models", []):
      for artifact in (model.get("artifact"), model.get("metadata")):
        if artifact and artifact.get("fileName"):
          in_use.add(artifact["fileName"])
  for name in (*_LEGACY_DEFAULT_FILES, *(f + ".staging" for f in _LEGACY_DEFAULT_FILES)):
    if name in in_use:
      continue
    try:
      (_MODEL_ROOT / name).unlink()
      cloudlog.warning(f"default_model: removed superseded {name} from model root")
    except FileNotFoundError:
      pass
    except OSError as e:
      cloudlog.exception(f"default_model: cannot remove superseded {name}: {e}")


def ensure_default_model_files(bundle_dict: dict = None) -> None:
  bundle_dict = bundle_dict if bundle_dict is not None else _load_default_bundle_dict()
  try:
    _MODEL_ROOT.mkdir(parents=True, exist_ok=True)
  except OSError as e:
    cloudlog.exception(f"default_model: cannot create model root: {e}")
    return
  for src, dst in _default_pairs(bundle_dict):
    file_name = dst.name
    if not src.is_file():
      cloudlog.error(f"default_model: shipped asset missing {src}")
      continue
    try:
      expected = _shipped_digest(src)
      if _staged_matches(src, dst, expected):
        continue
      staged = dst.with_name(dst.name + ".staging")
      try:
        staged.unlink()
      except FileNotFoundError:
        pass
      shutil.copy2(src, staged)
      with staged.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
          staged.unlink()
          cloudlog.error(f"default_model: shipped {file_name} does not match its digest; keeping the staged copy")
          continue
      os.replace(staged, dst)
      cloudlog.warning(f"default_model: staged {file_name} into model root")
    except OSError as e:
      cloudlog.exception(f"default_model: failed staging {file_name}: {e}")


def _artifact_hashes(bundle) -> dict[str, str]:
  hashes = {}
  for model in _bundle_models(bundle):
    for artifact in (getattr(model, "metadata", None), getattr(model, "artifact", None)):
      name = getattr(artifact, "fileName", "") if artifact is not None else ""
      uri = getattr(artifact, "downloadUri", None) if artifact is not None else None
      if name:
        hashes[name] = (getattr(uri, "sha256", "") if uri is not None else "") or ""
  return hashes


def is_builtin_bundle(bundle) -> bool:
  if bundle is None:
    return False
  if is_default_bundle(bundle):
    return True
  try:
    shipped = {_DEFAULT_MODEL_FILE: _file_sha256(_DEFAULT_MODEL_DIR / _DEFAULT_MODEL_FILE)}
  except OSError:
    return False
  return {name: sha.lower() for name, sha in _artifact_hashes(bundle).items()} == shipped


def verify_default_model(params: Params = None) -> bool:
  params = Params() if params is None else params
  try:
    bundle_dict = _load_default_bundle_dict()
  except Exception:
    return False
  ensure_default_model_files(bundle_dict)
  for model in bundle_dict.get("models", []):
    artifact = model.get("artifact")
    if not artifact or not artifact.get("fileName"):
      continue
    path = _MODEL_ROOT / artifact["fileName"]
    expected = (artifact.get("downloadUri", {}).get("sha256", "") or "").lower()
    try:
      if not path.is_file() or path.stat().st_size == 0:
        return False
      if expected:
        with path.open("rb") as stream:
          if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            return False
    except OSError:
      return False
  stored = params.get(_ACTIVE_BUNDLE_KEY)
  if isinstance(stored, dict) and stored.get("ref") == _DEFAULT_BUNDLE_REF:
    _mark_default_files_cached(bundle_dict)
    params.put(_ACTIVE_BUNDLE_KEY, bundle_dict)
  _purge_legacy_default_files(params)
  return True


def select_default_model(params: Params = None) -> None:
  params = Params() if params is None else params
  params.remove(_DOWNLOAD_INDEX_KEY)
  params.remove(_PENDING_INDEX_KEY)
  try:
    bundle_dict = _load_default_bundle_dict()
  except OSError as e:
    cloudlog.exception(f"default_model: shipped model unreadable, keeping the stored bundle: {e}")
    return
  ensure_default_model_files(bundle_dict)
  _mark_default_files_cached(bundle_dict)
  params.put(_ACTIVE_BUNDLE_KEY, bundle_dict)
  _purge_legacy_default_files(params)
  params.remove(_RUNNER_CACHE_KEY)
  params.put(_RUNNER_CACHE_KEY, _TINYGRAD_RUNNER)
  try:
    if os.path.isfile(_PENDING_MODEL_RESTORE_FILE):
      os.remove(_PENDING_MODEL_RESTORE_FILE)
  except OSError:
    pass


def _mark_default_files_cached(bundle_dict: dict) -> None:
  ready = bool(bundle_dict.get("models"))
  for model in bundle_dict.get("models", []):
    artifact = model.get("artifact")
    if not artifact or not artifact.get("fileName"):
      continue
    path = _MODEL_ROOT / artifact["fileName"]
    if path.is_file() and path.stat().st_size > 0:
      artifact["downloadProgress"] = {"status": "cached", "progress": 100, "eta": 0}
    else:
      ready = False
  if ready:
    bundle_dict["status"] = "cached"


def bundle_runs_on_this_gpu(bundle) -> bool:
  if bundle is None:
    return True
  usb_emac = int(custom.IQModelManager.Model.Type.usbeMac)
  models = [m for m in _bundle_models(bundle) if _coerce_runner_value(getattr(m, "type", None)) != usb_emac]
  return all(str(getattr(getattr(m, "artifact", None), "fileName", "") or "").endswith(".meow") for m in models)


def default_model_bundle():
  bundle_dict = _load_default_bundle_dict()
  ensure_default_model_files(bundle_dict)
  _mark_default_files_cached(bundle_dict)
  return ModelBundle(**bundle_dict)


def initialize_active_model(params: Params) -> None:
  stored = params.get(_ACTIVE_BUNDLE_KEY)
  if stored and isinstance(stored, dict):
    try:
      runnable = bundle_runs_on_this_gpu(ModelBundle(**stored))
    except Exception:
      runnable = True
    if not runnable:
      cloudlog.error(f"default_model: {stored.get('internalName', '?')} has no meowgrad artifacts; selecting the default")
      select_default_model(params)
      stored = params.get(_ACTIVE_BUNDLE_KEY)
  if not stored:
    seed_default_bundle_if_unset(params)
  elif isinstance(stored, dict) and stored.get("ref") == _DEFAULT_BUNDLE_REF:
    bundle_dict = _load_default_bundle_dict()
    ensure_default_model_files(bundle_dict)
    _mark_default_files_cached(bundle_dict)
    params.put(_ACTIVE_BUNDLE_KEY, bundle_dict)
    _purge_legacy_default_files(params)
  params.remove(_RUNNER_CACHE_KEY)
  get_active_model_runner(params, force_check=True)


def seed_default_bundle_if_unset(params: Params = None) -> None:
  params = Params() if params is None else params
  if params.get(_ACTIVE_BUNDLE_KEY):
    return
  try:
    bundle_dict = _load_default_bundle_dict()
    ensure_default_model_files(bundle_dict)
    _mark_default_files_cached(bundle_dict)
    params.put(_ACTIVE_BUNDLE_KEY, bundle_dict)
    params.remove(_RUNNER_CACHE_KEY)
    cloudlog.warning(f"default_model: seeded {default_model_name()} as active bundle")
  except Exception as e:
    cloudlog.exception(f"default_model: failed to seed default bundle: {e}")


def get_runtime_bundle_upgrade(bundle, params: Params = None, available_bundles=None):
  params = Params() if params is None else params
  return _find_runtime_upgrade(bundle, params, available_bundles)


_forced_bundle = None


def load_default_model_session():
  bundle_dict = _load_default_bundle_dict()
  ensure_default_model_files(bundle_dict)
  return ModelBundle(**bundle_dict)


class forced_active_bundle:
  def __init__(self, bundle):
    self._bundle = bundle

  def __enter__(self):
    global _forced_bundle
    self._prev = _forced_bundle
    _forced_bundle = self._bundle
    return self._bundle

  def __exit__(self, *exc):
    global _forced_bundle
    _forced_bundle = self._prev
    return False


def get_active_bundle(params: Params = None):
  if _forced_bundle is not None:
    return _forced_bundle

  params = Params() if params is None else params

  try:
    active_bundle = params.get(_ACTIVE_BUNDLE_KEY) or {}
    if not active_bundle:
      return None
    if active_bundle.get("kind") == "lfg":
      return None
    is_compatible = globals().get("is_bundle_version_compatible")
    if is_compatible is not None and not is_compatible(active_bundle):
      return None
    bundle = ModelBundle(**active_bundle)
  except Exception:
    return None
  if not superuser_row_allowed(bundle, params):
    return None
  try:
    if _retired(bundle):
      return None
    replacement = _find_runtime_upgrade(bundle, params)
    if replacement is not None and replacement is not bundle and bundle_files_ready(replacement) and not _retired(replacement):
      persist_active_bundle(params, replacement)
      return replacement
  except Exception:
    return None

  return bundle


def _retired(bundle) -> bool:
  is_retired = globals().get("is_retired_artifact")
  if is_retired is None:
    return True
  return bool(is_retired(bundle, _MODEL_ROOT))


def get_active_model_runner(params: Params = None, force_check=False):
  params = Params() if params is None else params

  active_bundle = get_active_bundle(params)
  if not active_bundle:
    seed_default_bundle_if_unset(params)
    active_bundle = get_active_bundle(params)
    if not active_bundle:
      if params.get(_RUNNER_CACHE_KEY) != str(_TINYGRAD_RUNNER):
        params.put(_RUNNER_CACHE_KEY, _TINYGRAD_RUNNER)
      return _TINYGRAD_RUNNER

  cached_runner_type = params.get(_RUNNER_CACHE_KEY)
  runner_type = _coerce_runner_value(active_bundle.runner)
  if runner_type == _SNPE_RUNNER:
    replacement = _find_runtime_upgrade(active_bundle, params)
    if replacement is not None and replacement is not active_bundle and bundle_files_ready(replacement) and not _retired(replacement):
      persist_active_bundle(params, replacement)
      runner_type = _coerce_runner_value(replacement.runner)
    else:
      if replacement is not None and getattr(replacement, "index", None) is not None and params.get(_DOWNLOAD_INDEX_KEY) is None:
        params.put(_DOWNLOAD_INDEX_KEY, int(replacement.index))
        cloudlog.warning(f"Queued tinygrad migration for retired bundle {getattr(active_bundle, 'internalName', '<unknown>')}")
      runner_type = _TINYGRAD_RUNNER

  if cached_runner_type != runner_type:
    params.put(_RUNNER_CACHE_KEY, int(runner_type))

  return runner_type


def _default_stands_in(params: Params, stored) -> bool:
  try:
    record = json.loads(params.get("IQModeldLaunch") or "{}")
    return bool(record.get("fallback")) and json.loads(record["watch"][_ACTIVE_BUNDLE_KEY]) == stored
  except (ValueError, TypeError, KeyError, AttributeError):
    return False


def _bundle_files(bundle) -> set[str]:
  models = bundle.get("models") if isinstance(bundle, dict) else None
  return {m["artifact"]["fileName"] for m in models or [] if isinstance(m, dict) and isinstance(m.get("artifact"), dict) and m["artifact"].get("fileName")}


def _loaded_is_choice(stored, file: str) -> bool:
  if not stored:
    return file == _SHIPPED_DEFAULT_FILE
  if not isinstance(stored, dict):
    return False
  return file in _bundle_files(stored) or (stored.get("ref") == _DEFAULT_BUNDLE_REF and file == _SHIPPED_DEFAULT_FILE)


def _catalog_name(params: Params, file: str) -> str:
  cache = params.get(_MODELS_CACHE_KEY)
  for bundle in (cache.get("bundles") if isinstance(cache, dict) else None) or []:
    if file in _bundle_files(bundle):
      label = bundle.get("displayName") or bundle.get("internalName")
      if label:
        return label
  return default_model_name() if file == _SHIPPED_DEFAULT_FILE else file.split(".")[0]


def _driving_model_name(params: Params, stored, stands_in: bool) -> str:
  try:
    model = json.loads(params.get("IQModeldLaunchDrive") or "{}").get("model") or ""
  except (ValueError, TypeError, AttributeError):
    model = ""
  file = os.path.basename(model) if isinstance(model, str) else ""
  if file and not _loaded_is_choice(stored, file):
    return _catalog_name(params, file)
  alert = params.get("Offroad_ModelFallbackDefault")
  named = alert.get("driving") if isinstance(alert, dict) else None
  if isinstance(named, str) and named:
    return named
  return default_model_name() if stands_in else ""


def get_selected_model_name(params: Params = None) -> str:
  params = Params() if params is None else params
  try:
    stored = params.get(_ACTIVE_BUNDLE_KEY)
    stands_in = bool(stored) and _default_stands_in(params, stored)
    name = _chosen_model_name(params, stored)
    driving = _driving_model_name(params, stored, stands_in)
    return f"{name} (driving: {driving})" if driving and driving != name else name
  except Exception:
    return "Model unavailable"


def _chosen_model_name(params: Params, stored) -> str:
  try:
    if not stored:
      return default_model_name()
    if not isinstance(stored, dict) or not stored.get("ref"):
      return "Model unavailable"
    if stored["ref"] == _DEFAULT_BUNDLE_REF:
      return stored.get("displayName") or default_model_name()
    if not superuser_row_allowed(SimpleNamespace(**stored), params):
      return default_model_name()
    return stored.get("internalName") or stored.get("displayName") or "Model unavailable"
  except Exception:
    return "Model unavailable"


def get_cached_model_bundles(params: Params = None) -> list:
  params = Params() if params is None else params
  try:
    return [bundle for bundle in _load_cached_manifest_bundles(params) if superuser_row_allowed(bundle, params)]
  except Exception:
    return []
