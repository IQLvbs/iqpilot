ACTIVE_BUNDLE = "ModelManager_ActiveBundle"
DOWNLOAD_INDEX = "ModelManager_DownloadIndex"
RUNNER_CACHE = "ModelRunnerTypeCache"


def download_requested(params) -> bool:
  try:
    return int(params.get(DOWNLOAD_INDEX)) >= 0
  except (TypeError, ValueError):
    return False


def big_model_options(params) -> list[tuple[str, str]]:
  try:
    from iqpilot.talos.iqmodeld.emac_model_meta import big_models
    return big_models(params)
  except Exception:
    return []


def refresh_big_catalog(params) -> None:
  params.put_bool("ModelManager_RefreshRequest", True)


def big_setup_progress(params) -> float | None:
  if params.get_bool("IQEmacEnabled"):
    raw = params.get("MacModelDownloadProgress")
    loading = not params.get_bool("MacModelReady")
  else:
    raw = params.get("UsbGpuSetupProgress")
    loading = params.get_bool("UsbGpuLoading") and not params.get_bool("UsbGpuCompiled")
  if not loading:
    return None
  try:
    return max(0.0, min(1.0, float(raw)))
  except (TypeError, ValueError):
    return None
