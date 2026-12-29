import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from queue import Queue, Empty

from iqpilot.common.params import Params
from iqpilot.system.hardware import HARDWARE
from iqpilot.system.hardware.base import LPABase, LPAError, LPAProfileNotFoundError, Profile
from iqpilot.system.modem.line_status import has_pinned, is_pinned
from iqpilot.common.realtime import config_background_thread


class EsimOperationState(Enum):
  IDLE = "idle"
  SCANNING = "scanning"
  DOWNLOADING = "downloading"
  SWITCHING = "switching"
  RENAMING = "renaming"
  DELETING = "deleting"
  REBOOTING_MODEM = "rebooting modem"
  COMPLETED = "completed"
  FAILED = "failed"


@dataclass
class EsimUiState:
  state: EsimOperationState = EsimOperationState.IDLE
  message: str = ""
  profiles: list[Profile] | None = None
  busy: bool = False


class EsimManager:
  def __init__(self):
    self._params = Params()
    self._lock = threading.Lock()
    self._callbacks: list[Callable[[EsimUiState], None]] = []
    self._state = EsimUiState()
    self._support_cache: bool | None = None
    self._support_cache_ts = 0.0

    self._ops: Queue[Callable[[], None]] = Queue()
    self._worker = threading.Thread(target=self._worker_loop, daemon=True)
    self._worker.start()

  def is_supported(self, *, force_refresh: bool = False) -> bool:
    raw_flag = self._params.get("EnableEsimProvisioning")
    enabled = True if raw_flag is None else self._params.get_bool("EnableEsimProvisioning")
    if not enabled:
      return False
    if HARDWARE.get_device_type() not in ("tici", "tizi", "mici"):
      return False
    return self._has_euicc(force_refresh=force_refresh)

  def _has_euicc(self, force_refresh: bool = False) -> bool:
    now = time.monotonic()
    if not force_refresh and self._support_cache is not None and now - self._support_cache_ts < 5.0:
      return self._support_cache

    supported = self._query_euicc_support()
    self._support_cache = supported
    self._support_cache_ts = now
    return supported

  @staticmethod
  def _query_euicc_support() -> bool:
    from iqpilot.system.hardware.tici.hardware import modemd_state
    return bool(((modemd_state() or {}).get("sim") or {}).get("euicc"))

  def add_callback(self, cb: Callable[[EsimUiState], None]) -> None:
    with self._lock:
      self._callbacks.append(cb)
      state = self._copy_state_locked()
    cb(state)

  def remove_callback(self, cb: Callable[[EsimUiState], None]) -> None:
    with self._lock:
      self._callbacks = [c for c in self._callbacks if c != cb]

  def get_state(self) -> EsimUiState:
    with self._lock:
      return self._copy_state_locked()

  def refresh_profiles(self) -> None:
    if not self.is_supported(force_refresh=True):
      self._set_profiles([])
      self._set_state(EsimOperationState.IDLE, self._unavailable_message(), busy=False)
      return
    self._enqueue(self._refresh_profiles)

  def is_stock_profile(self, iccid: str) -> bool:
    try:
      return HARDWARE.get_sim_lpa().is_stock_profile(iccid)
    except Exception:
      return False

  def is_managed_profile(self, iccid: str) -> bool:
    return is_pinned(iccid)

  def switching_locked(self, target_iccid: str) -> bool:
    profiles = self._state.profiles or []
    has_managed = has_pinned() or any(is_pinned(p.iccid) for p in profiles)
    return has_managed and not is_pinned(target_iccid)

  def add_profile(self, activation_code: str, nickname: str | None = None) -> None:
    self._enqueue_profile_change(EsimOperationState.DOWNLOADING, "Downloading profile...", "Profile added",
                                 lambda lpa: lpa.download_profile(activation_code, nickname=nickname))

  def switch_profile(self, iccid: str) -> None:
    if self.switching_locked(iccid):
      raise LPAError("This profile stays active and cannot be switched away")
    self._enqueue_profile_change(EsimOperationState.SWITCHING, "Switching profile...", "Profile switched",
                                 lambda lpa: lpa.switch_profile(iccid))

  def rename_profile(self, iccid: str, nickname: str) -> None:
    self._enqueue_profile_change(EsimOperationState.RENAMING, "Renaming profile...", "Profile renamed",
                                 lambda lpa: lpa.nickname_profile(iccid, nickname), reconnect=False)

  def delete_profile(self, iccid: str) -> None:
    if self.is_managed_profile(iccid):
      raise LPAError("This profile cannot be deleted")
    self._enqueue_profile_change(EsimOperationState.DELETING, "Deleting profile...", "Profile deleted",
                                 lambda lpa: lpa.delete_profile(iccid))

  def bootstrap(self) -> None:
    self._enqueue_profile_change(EsimOperationState.DELETING, "Removing pSIM...", "pSIM removed",
                                 lambda lpa: lpa.bootstrap())

  def _enqueue_profile_change(self, state: EsimOperationState, message: str, completed: str,
                              operation: Callable[[LPABase], None], *, reconnect: bool = True) -> None:
    def run() -> None:
      self._set_state(state, message, busy=True)
      operation(HARDWARE.get_sim_lpa())
      if reconnect:
        self._set_state(EsimOperationState.REBOOTING_MODEM, "Reconnecting modem...", busy=True)
      self._refresh_profiles()
      self._set_state(EsimOperationState.COMPLETED, completed, busy=False)
    self._enqueue(run)

  def set_scanning_state(self, scanning: bool) -> None:
    if scanning:
      self._set_state(EsimOperationState.SCANNING, "Point camera at an eSIM QR code", busy=True)
    else:
      self._set_state(EsimOperationState.IDLE, "", busy=False)

  def _enqueue(self, fn: Callable[[], None]) -> None:
    if not self.is_supported(force_refresh=True):
      self._set_state(EsimOperationState.FAILED, self._unavailable_message(), busy=False)
      return
    self._ops.put(fn)

  def _unavailable_message(self) -> str:
    if HARDWARE.get_device_type() in ("tici", "tizi", "mici"):
      return "Insert the original SIM card that came with the device to use eSIM"
    return "eSIM provisioning is unavailable on this device"

  def _worker_loop(self) -> None:
    config_background_thread()
    while True:
      try:
        op = self._ops.get(timeout=0.2)
      except Empty:
        continue
      try:
        op()
      except Exception as e:
        self._set_state(EsimOperationState.FAILED, self._map_error(e), busy=False)
      finally:
        self._ops.task_done()

  def _refresh_profiles(self) -> None:
    if not self.is_supported(force_refresh=True):
      self._set_profiles([])
      return
    profiles = HARDWARE.get_sim_lpa().list_profiles()
    self._set_profiles(profiles)

  def _set_profiles(self, profiles: list[Profile]) -> None:
    with self._lock:
      self._state.profiles = profiles
      state = self._copy_state_locked()
      callbacks = list(self._callbacks)
    for cb in callbacks:
      cb(state)

  def _set_state(self, state: EsimOperationState, message: str, busy: bool) -> None:
    with self._lock:
      self._state.state = state
      self._state.message = message
      self._state.busy = busy
      snapshot = self._copy_state_locked()
      callbacks = list(self._callbacks)
    for cb in callbacks:
      cb(snapshot)

  def _copy_state_locked(self) -> EsimUiState:
    profiles = list(self._state.profiles) if self._state.profiles is not None else None
    return EsimUiState(
      state=self._state.state,
      message=self._state.message,
      profiles=profiles,
      busy=self._state.busy,
    )

  @staticmethod
  def _map_error(error: Exception) -> str:
    if isinstance(error, LPAProfileNotFoundError):
      return "Profile not found"
    if isinstance(error, LPAError):
      message = str(error)
      lower = message.lower()
      if "is euicc: no" in lower or "reports no euicc support" in lower:
        return "Insert the original SIM to enable eSIM provisioning on this device"
      if "certificate verify failed" in lower or "ssl" in lower or "tls" in lower:
        return "TLS validation failed while contacting SM-DP+"
      if "system time is not set" in lower:
        return "Device time is invalid; connect to network and retry"
      if "returned no modems" in lower or "object does not exist at path" in lower:
        return "Modem is restarting; wait a moment and refresh profiles"
      if "timed out" in lower or "timeout" in lower:
        return "Modem timed out while provisioning eSIM"
      if "delete the existing comma psim profile" in lower:
        return "Delete the pSIM profile before activating RedPocket"
      if "not bootstrapped" in lower:
        return "Delete the pSIM profile before using user eSIM profiles"
      if "cannot delete active profile" in lower:
        return "Cannot delete active profile"
      for operation, outcome in (("delete", "may already be deleted"), ("switch", "likely switched"), ("add", "may already be added"),
                                 ("enable", "may already be enabled"), ("disable", "may already be disabled")):
        if f"profile {operation} may have succeeded" in lower:
          return f"Profile {outcome}; refresh profiles"
        if f"profile {operation} did not finish cleanly" in lower:
          return f"Profile {operation} did not complete; refresh profiles and retry"
      if "bf2800" in lower or "listnotification" in lower:
        return "Modem notification cleanup failed; refresh profiles"
      return message
    return str(error)


_ESIM_MANAGER: EsimManager | None = None
_ESIM_MANAGER_LOCK = threading.Lock()


def get_esim_manager() -> EsimManager:
  global _ESIM_MANAGER
  with _ESIM_MANAGER_LOCK:
    if _ESIM_MANAGER is None:
      _ESIM_MANAGER = EsimManager()
    return _ESIM_MANAGER
