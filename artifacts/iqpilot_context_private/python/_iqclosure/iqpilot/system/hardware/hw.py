import os
import platform
from pathlib import Path

from iqpilot.system.hardware import PC

DEFAULT_DOWNLOAD_CACHE_ROOT = "/tmp/comma_download_cache"
IQ_HOME_DIR = ".iqpilot"

class Paths:
  _persist_root_cache: str | None = None

  @staticmethod
  def _is_writable_persist_root(path: str) -> bool:
    try:
      os.makedirs(path, exist_ok=True)
      stock_dir = os.path.join(path, "comma")
      os.makedirs(stock_dir, exist_ok=True)

      probe_path = os.path.join(stock_dir, ".rw_probe")
      with open(probe_path, "w") as f:
        f.write("1")
      os.remove(probe_path)
      return True
    except OSError:
      return False

  @staticmethod
  def iq_home() -> str:
    return os.path.join(str(Path.home()), IQ_HOME_DIR + os.environ.get("OPENPILOT_PREFIX", ""))

  @staticmethod
  def params() -> str:
    if os.environ.get("PARAMS_ROOT"):
      return os.environ["PARAMS_ROOT"]
    return os.path.join(Paths.iq_home(), "params") if PC else "/data/params"

  @staticmethod
  def log_root() -> str:
    if os.environ.get('LOG_ROOT', False):
      return os.environ['LOG_ROOT']
    elif PC:
      return str(Path(Paths.iq_home()) / "media" / "0" / "realdata")
    else:
      return '/data/media/0/realdata/'

  @staticmethod
  def swaglog_root() -> str:
    if PC:
      return os.path.join(Paths.iq_home(), "log")
    else:
      return "/data/log/"

  @staticmethod
  def swaglog_ipc() -> str:
    return "ipc:///tmp/logmessage" + os.environ.get("OPENPILOT_PREFIX", "")

  @staticmethod
  def download_cache_root() -> str:
    cache = os.environ.get('IQ_CACHE') or os.environ.get('COMMA_CACHE')
    if cache:
      return cache + "/"
    return DEFAULT_DOWNLOAD_CACHE_ROOT + os.environ.get("OPENPILOT_PREFIX", "") + "/"

  @staticmethod
  def persist_root() -> str:
    if PC:
      return os.path.join(Paths.iq_home(), "persist")

    if Paths._persist_root_cache is not None:
      return Paths._persist_root_cache

    for candidate in ("/persist", "/data/persist"):
      if Paths._is_writable_persist_root(candidate):
        Paths._persist_root_cache = candidate
        return candidate

    Paths._persist_root_cache = "/persist"
    return Paths._persist_root_cache

  @staticmethod
  def stats_root() -> str:
    if PC:
      return str(Path(Paths.iq_home()) / "stats")
    else:
      return "/data/stats/"

  @staticmethod
  def config_root() -> str:
    if PC:
      return Paths.iq_home()
    else:
      return "/tmp/" + IQ_HOME_DIR

  @staticmethod
  def shm_path() -> str:
    if PC and platform.system() == "Darwin":
      return "/tmp"
    return "/dev/shm"

  @staticmethod
  def model_root() -> str:
    if PC:
      return str(Path(Paths.iq_home()) / "media" / "0" / "models")
    else:
      return "/data/media/0/models"

  @staticmethod
  def shipped_model_store() -> str:
    return os.environ.get("IQ_MODEL_STORE_ROOT") or str(Path(Paths.model_root()) / ".shipped_store")

  @staticmethod
  def crash_log_root() -> str:
    if PC:
      return str(Path(Paths.iq_home()) / "community" / "crashes")
    else:
      return "/data/community/crashes"

  @staticmethod
  def mapd_root() -> str:
    if PC:
      return str(Path(Paths.iq_home()) / "media" / "0" / "osm")
    else:
      return "/data/media/0/osm"

  @staticmethod
  def screen_recordings_root() -> str:
    if PC:
      return str(Path(Paths.iq_home()) / "media" / "0" / "screen_recordings")
    else:
      return "/data/media/0/screen_recordings"


NVME_DEVICE = "/dev/nvme0n1"
MEDIA_MOUNT = "/data/media"
MOUNTS_FILE = "/proc/mounts"


def nvme_media_mounted(mounts_file: str = MOUNTS_FILE, mount_point: str = MEDIA_MOUNT) -> bool:
  try:
    with open(mounts_file) as f:
      rows = [line.split() for line in f]
  except OSError:
    return False
  return any(len(row) >= 2 and row[1] == mount_point and row[0].startswith("/dev/nvme") for row in rows)


def storage_missing(device_type: str, device: str = NVME_DEVICE, mounts_file: str = MOUNTS_FILE,
                    mount_point: str = MEDIA_MOUNT) -> bool:
  if device_type != "tici":
    return False
  return os.path.exists(device) and not nvme_media_mounted(mounts_file, mount_point)
