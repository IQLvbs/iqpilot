import os
import platform
import stat
from pathlib import Path

from iqpilot.cereal import car, custom
from iqpilot.common.params import Params
from iqpilot.common.reasoning_binding import reasoning_bound
from iqpilot.common.superuser_claim import verified_indigo, verified_superuser
from iqpilot.common.time_helpers import system_time_valid
from iqpilot.common.utils import on_mainline_kernel
from iqpilot.common.basedir import BASEDIR
from iqpilot.system.hardware import HARDWARE, PC, TICI
from iqpilot.system.hardware.hw import Paths
from iqpilot.system.manager.early_ui import EARLY_MODEL_PID, early_camerad_pending
from iqpilot.system.manager.model_tap import MODEL_TAP_ENV, model_tap_wanted
from iqpilot.system.manager import native_linkage, native_runtime, onroad_handoff
from iqpilot.system.manager.ui_home import HOME_CWD, UiHome, home_argv, home_available
from iqpilot.system.manager.localizer import LOCALIZER_DIR, LOCALIZER_PROCESS
from iqpilot.system.hardware.usb import HostLinkWatch
from iqpilot.system.iqhestiad import NAME as HESTIAD
from iqpilot.system.audio_safety import mic_capture_safe, playback_safe, os_provides_soundd
from iqpilot.system.manager.process import PythonProcess, NativeProcess, BundleProcess, UI_MAX_CRASH_BACKOFF
from iqpilot.system.proprietary_runtime.bundle_modes import bundle_root
from iqpilot.system.tailscale import tailnet

from iqpilot.talos.iqmodeld.egpu_helpers import egpu_selected, resolve_backend, usbgpu_present
from iqpilot.talos.iqmodeld.models.helpers import get_active_model_runner
from iqpilot.talos.monitoring.policy import visual_dm_hardware

def driverview(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started or params.get_bool("IsDriverViewEnabled")

def driver_monitoring(started: bool, params: Params, CP: car.CarParams) -> bool:
  if not visual_dm_hardware():
    return False
  return driverview(started, params, CP)

def driver_monitoring_policy(started: bool, params: Params, CP: car.CarParams) -> bool:
  if not visual_dm_hardware():
    return started
  return driverview(started, params, CP)

def notcar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and CP.notCar

def iscar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not CP.notCar

def logging(started: bool, params: Params, CP: car.CarParams) -> bool:
  run = (not CP.notCar) or not params.get_bool("DisableLogging")
  return started and run and params.get_bool("DashcamEnabled")

def ublox_available() -> bool:
  if HARDWARE.get_device_type() == "tizi" or os.path.exists('/tmp/lite_hw'):
    return False

  quectel_override = Path(Paths.persist_root()) / "comma" / "use-quectel-gps"
  return os.path.exists('/dev/ttyHS0') and not quectel_override.exists()

def needs_gnss(started: bool) -> bool:
  return started or not system_time_valid()

def refresh_ublox_available(params: Params) -> bool:
  use_ublox = ublox_available()
  if use_ublox != params.get_bool("UbloxAvailable"):
    params.put_bool("UbloxAvailable", use_ublox)
  return use_ublox

def ublox(started: bool, params: Params, CP: car.CarParams) -> bool:
  return needs_gnss(started) and refresh_ublox_available(params)

def joystick(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("JoystickDebugMode")

def not_joystick(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not params.get_bool("JoystickDebugMode")

def long_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("LongitudinalManeuverMode")

def not_long_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not params.get_bool("LongitudinalManeuverMode")

def lat_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("LateralManeuverMode")

def qcomgps(started: bool, params: Params, CP: car.CarParams) -> bool:
  if ublox_available():
    return False
  return started or (not os.path.exists('/tmp/lite_hw') and needs_gnss(started))

def always_run(started: bool, params: Params, CP: car.CarParams) -> bool:
  return True


def only_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started

def navigation(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("NavigationEnabled") and (
    started or bool(params.get("NavigationDestination")) or bool(params.get("AthenaNavigationRoute"))
    or params.get_bool("NavigationPrewarm")
  )

def never_run(started: bool, params: Params, CP: car.CarParams) -> bool:
  return False

def iqmapd_needed(params: Params) -> bool:
  return (
    params.get_bool("IQRoadNameOverlay")
    or params.get_int("IQSpeedAssistMode") > 0
    or params.get_bool("ShowSpeedLimits")
    or params.get_bool("SpeedLimitController")
    or params.get_bool("EnableSpeedLimitControl")
    or params.get_bool("EnableSpeedLimitPredicative")
    or params.get_bool("MapCurveSpeedController")
    or params.get_bool("VisionCurveSpeedController")
  )

def iqmodeld_model_ready(started: bool, params: Params, CP: car.CarParams) -> bool:
  return (not runs_iqmodeld(started, params, CP)) or params.get_bool("IqModelLoaded")

def iqmapd_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("NavigationEnabled") and iqmapd_needed(params) and iqmodeld_model_ready(started, params, CP)

def iqvd_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return False

def lfg_models_ready() -> bool:
  try:
    from iqpilot.talos.iqlfgd.paths import models_ready
    return bool(models_ready())
  except Exception:
    return False

def lfg_source_ready() -> bool:
  try:
    from iqpilot.talos.iqlfgd.paths import source_ready
    return bool(source_ready())
  except Exception:
    return False

def lfg_row_ready(params: Params) -> bool:
  try:
    from iqpilot.talos.iqlfgd.paths import row_ready
    return bool(row_ready(params))
  except Exception:
    return False

LFG_VIEW_ON_MICI = True


def lfg_colorvis_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return (started and (LFG_VIEW_ON_MICI or HARDWARE.get_device_type() != "mici") and params.get_int("LFGColorVis") > 0 and (lfg_models_ready() or lfg_source_ready() or lfg_row_ready(params))
          and (verified_superuser(params) or verified_indigo(params)))

def iqreasond_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return (started and params.get_bool("IQShowReasoning") and reasoning_bound(params)
          and (verified_superuser(params) or verified_indigo(params)))

def superuser_offroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not started and verified_superuser(params)

def only_offroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not started

def tailscale_wanted(started: bool, params: Params, CP: car.CarParams) -> bool:
  return tailnet.wanted(params)

SENTRY_ONROAD_DONE = "/dev/shm/iq_sentry_onroad_done"

def sentry_onroad_done(path: str | None = None) -> bool:
  try:
    st = os.lstat(SENTRY_ONROAD_DONE if path is None else path)
  except OSError:
    return False
  return stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()

def sentry_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  if not params.get_bool("IQSentry"):
    return False
  return (not started or params.get_bool("IQSentryRecording")
          or (params.get_bool("IQSentryKeepStartups") and not sentry_onroad_done()))

def sentry_recording(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("IQSentryRecording")

def early_camerad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return early_camerad_pending()

def livestream(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("IsLiveStreaming")

def canlive(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("CanLiveStreaming")

def runs_iqmodeld(started, params, CP: car.CarParams) -> bool:
  return bool(get_active_model_runner(params, not started) == custom.IQModelManager.Runner.tinygrad)

def _egpu_present(params) -> bool:
  if params.get_bool("IQEgpuDisabled"):
    return False
  return usbgpu_present()


_mac_link = HostLinkWatch()

def emac_enabled(started, params, CP: car.CarParams) -> bool:
  if resolve_backend(params.get_bool("IQEmacEnabled"), egpu_selected(params), _egpu_present(params)) != "emac":
    return False
  return _mac_link.present()

def egpu_enabled(started, params, CP: car.CarParams) -> bool:
  return (resolve_backend(params.get_bool("IQEmacEnabled"), egpu_selected(params), _egpu_present(params)) == "egpu"
          and _egpu_present(params))

def egpu_prefetch_enabled(started, params, CP: car.CarParams) -> bool:
  if params.get_bool("IQEgpuDisabled"):
    return False
  present = _egpu_present(params)
  if not present and not params.get_bool("IQEgpuEnabled"):
    return False
  return resolve_backend(params.get_bool("IQEmacEnabled"), True, present) == "egpu"

def big_model_enabled(started, params, CP: car.CarParams) -> bool:
  return params.get_bool("IQEmacEnabled") or egpu_selected(params)

_IQCORE_ARMED_ENV = {"IQCORE_ARMED": "1"}

def model_process_env(params: Params | None = None) -> dict[str, str]:
  return {MODEL_TAP_ENV: "1" if model_tap_wanted(params) else "0"}

def not_low_power(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started or params.get("DevicePowerState") != "low_power"

IQMODELD_COLD_BOOT_SETTLE_S = 20.0

def iqmodeld_cold_boot_settled(started: bool, params: Params, CP: car.CarParams, early_pid: str = EARLY_MODEL_PID) -> bool:
  if started or os.path.exists(early_pid):
    return True
  try:
    with open("/proc/uptime") as f:
      return float(f.read().split()[0]) >= IQMODELD_COLD_BOOT_SETTLE_S
  except (OSError, ValueError):
    return True

def iquploaderd_ready(started: bool, params: Params, CP: car.CarParams) -> bool:
  if not params.get_bool("OnroadUploads"):
    return only_offroad(started, params, CP)

  return always_run(started, params, CP)


def native_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started

def os_soundd_absent(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not os_provides_soundd()

def or_(*fns):
  return lambda *args: any(fn(*args) for fn in fns)

def clock_invalid(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not system_time_valid()

def phonegps(started: bool, params: Params, CP: car.CarParams) -> bool:
  refresh_ublox_available(params)
  return only_onroad(started, params, CP) or clock_invalid(started, params, CP)

UI_HOME = UiHome(home_available())


def native_home_runs(started: bool, params: Params, CP: car.CarParams) -> bool:
  return UI_HOME.home_should_run()


def and_(*fns):
  return lambda *args: all(fn(*args) for fn in fns)

def not_(fn):
  return lambda *args: not fn(*args)

VERIFIED_LOADER_LIBRARY = Path("/usr/libexec/iqpilot/libiq_verified_loader.so")
IQHECATED_BINARY = Path(__file__).resolve().parents[2] / "talos/iqhecated/iqhecated"


def native_controlsd_available(library: Path = VERIFIED_LOADER_LIBRARY, binary: Path = IQHECATED_BINARY,
                               owner: int = 0) -> bool:
  try:
    info = library.lstat()
  except OSError:
    return False
  if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
    return False
  return binary.is_file() and os.access(binary, os.X_OK) and not native_linkage.Resolver().unresolved(binary)


NATIVE_CONTROLSD = native_controlsd_available()

HESTIAD_ONROAD_ONLY = ("proclogd", "journald")
HESTIAD_ARGV = [f"./{HESTIAD}"] + (["--skip", ",".join(HESTIAD_ONROAD_ONLY)] if platform.system() == "Darwin" else [])

class HostProcess(BundleProcess):
  def stop(self, retry: bool = True, block: bool = True, sig=None, timeout: float = 5) -> int | None:
    return NativeProcess.stop(self, retry=retry, block=block, sig=sig, timeout=timeout)


def sealed_host(name, module, entry, should_run, env=None):
  if PC:
    return PythonProcess(name, module, should_run, restart_if_crash=True, env=env)
  return HostProcess(name, "iqpilot_context_private", entry, should_run, restart_if_crash=True, env=env,
                     mode="native-exec")


procs = [
  NativeProcess("loggerd", "iqpilot/system/loggerd", ["./loggerd"], logging),
  NativeProcess("encoderd", "iqpilot/system/loggerd", ["./encoderd"], only_onroad),
  NativeProcess("stream_encoderd", "iqpilot/system/loggerd", ["./encoderd", "--stream"], or_(notcar, livestream, sentry_recording),
                restart_if_crash=True),
  NativeProcess(HESTIAD, "iqpilot/system/iqhestiad", HESTIAD_ARGV, always_run, restart_if_crash=True),

  NativeProcess("camerad", "iqpilot/system/camerad", ["./camerad"], or_(driverview, livestream, sentry_recording, early_camerad),
                restart_if_crash=True),
  NativeProcess("tailnetd", "iqpilot/system/tailscale/native", ["./tailnetd"], tailscale_wanted, enabled=TICI, restart_if_crash=True),
  BundleProcess("k3wgd", "iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.hephaestus.k3wgd_native", always_run,
                enabled=TICI and on_mainline_kernel() and not os.path.isfile("/etc/sv/k3wgd/run"), restart_if_crash=True, mode="native-exec"),
  BundleProcess("iqsentryd", "iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.hephaestus.iqsentryd_native", sentry_enabled,
                enabled=TICI, restart_if_crash=True, mode="native-exec"),

  NativeProcess("dmonitoringmodeld", "iqpilot/talos/dmonitoringmodeld", ["./dmonitoringmodeld"],
                driver_monitoring, enabled=not PC, restart_if_crash=True, env=_IQCORE_ARMED_ENV),

  NativeProcess(LOCALIZER_PROCESS, LOCALIZER_DIR, [f"./{LOCALIZER_PROCESS}"], only_onroad, restart_if_crash=True),
  NativeProcess(onroad_handoff.NAME, onroad_handoff.CWD, onroad_handoff.ARGV, and_(native_onroad, not_low_power), restart_if_crash=True,
                max_crash_backoff=UI_MAX_CRASH_BACKOFF),
  NativeProcess("uihome", HOME_CWD, home_argv(), and_(not_low_power, native_home_runs), restart_if_crash=True),
  NativeProcess("soundd", "iqpilot/talos/ui", ["./soundd"],
                and_(os_soundd_absent, or_(and_(or_(driverview, livestream), playback_safe), and_(or_(iscar, livestream), mic_capture_safe))),
                restart_if_crash=True),
  NativeProcess("iqhecated", "iqpilot/talos/iqhecated", ["./iqhecated"], only_onroad),
  PythonProcess("joystickd", "iqpilot.tools.joystick.joystickd", or_(joystick, notcar)),
  NativeProcess("dmonitoringd", "iqpilot/talos/monitoring", ["./dmonitoringd"], driver_monitoring_policy, enabled=not PC),
  NativeProcess("qcomgpsd", "iqpilot/system/qcomgpsd", ["./qcomgpsd"], qcomgps, enabled=TICI),
  NativeProcess("phonegpsd", "iqpilot/system/phonegps", ["./phonegpsd"], phonegps, enabled=TICI, restart_if_crash=True),
  NativeProcess("pandad", "iqpilot/talos/pandad", ["./pandad_supervisor"], always_run),
  NativeProcess("ubloxd", "iqpilot/system/ubloxd/native", ["./ubloxd"], ublox, enabled=TICI),
  NativeProcess("pigeond", "iqpilot/system/ubloxd/native", ["./pigeond"], ublox, enabled=TICI),
  NativeProcess("plannerd", "iqpilot/talos/controls/native", ["./plannerd"], not_long_maneuver),
  PythonProcess("maneuversd", "iqpilot.tools.maneuvers.longitudinal_maneuversd", long_maneuver),
  PythonProcess("lateral_maneuversd", "iqpilot.tools.maneuvers.lateral_maneuversd", lat_maneuver),
  NativeProcess("radard", "iqpilot/talos/controls/native", ["./radard"], only_onroad),
  NativeProcess("hardwared", "iqpilot/system/hardware", ["./hardwared"], always_run, restart_if_crash=True),
  PythonProcess("updated", "iqpilot.system.updated.updated", and_(only_offroad, not_low_power), enabled=not PC),
  BundleProcess("iqoffroadd", "iqpilot_context_private", "iqpilot_private.context.iqoffroadd_native", superuser_offroad,
                mode="native-exec"),
  BundleProcess("iquploaderd", "iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.uploaderd.iquploaderd_native",
                and_(iquploaderd_ready, not_low_power), restart_if_crash=True, mode="native-exec"),
  BundleProcess("iqtelemetryd", "iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.telemetry.iqtelemetryd_native",
                and_(always_run, not_low_power), enabled=TICI, restart_if_crash=True, mode="native-exec"),

  NativeProcess("bridge", "iqpilot/cereal/messaging", ["./bridge"], notcar),
  NativeProcess("webrtcd", "iqpilot/system/iqrtcd", ["./iqrtcd"], or_(iscar, livestream), restart_if_crash=True),
  NativeProcess("canlived", "iqpilot/konn3kt/canlive", ["./canlived"], canlive),
]

procs += [
  BundleProcess("models_manager", "iqpilot_model_selector_private", "iqpilot_private.models.models_manager_native", and_(only_offroad, not_low_power),
                restart_if_crash=True, mode="native-exec"),
  BundleProcess("iqmodeld", "iqpilot_emac_private", "iqmodeld",
                and_(not_low_power, runs_iqmodeld, iqmodeld_cold_boot_settled), restart_if_crash=True, mode="native-exec",
                env_at_start=model_process_env),
  NativeProcess("modeld_selector", "iqpilot/talos/iqmodeld/selector", ["./modeld_selector"],
                and_(only_onroad, and_(runs_iqmodeld, big_model_enabled)), restart_if_crash=True),
  BundleProcess("maciqmodeld", "iqpilot_emac_private", "iqpilot_private.emac.maciqmodeld_native",
                and_(only_onroad, and_(runs_iqmodeld, emac_enabled)), restart_if_crash=True, env=_IQCORE_ARMED_ENV, mode="native-exec"),
  sealed_host("iqegpumodeld", "iqpilot.talos.iqmodeld.iqegpumodeld", "iqpilot_private.context.iqegpumodeld_host",
              and_(only_onroad, and_(runs_iqmodeld, egpu_enabled)), env=_IQCORE_ARMED_ENV),
  NativeProcess("egpu_prefetch", "iqpilot/talos/iqmodeld/prefetch", ["./egpu_prefetch"],
                and_(only_offroad, and_(runs_iqmodeld, egpu_prefetch_enabled)), restart_if_crash=True),

  BundleProcess("backup_manager_k3", "iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.backups.backup_manager_native",
                and_(only_offroad, not_low_power), mode="native-exec"),
  BundleProcess("navd", "iqpilot_navd_private", "iqpilot_private.navd.navd_native", navigation, restart_if_crash=True, mode="native-exec"),
  BundleProcess("iqmapd", "iqpilot_navd_private", "iqpilot_private.navd.iqmapd_native", iqmapd_onroad, restart_if_crash=True,
                mode="native-exec"),

  BundleProcess("iqlfgd", "iqpilot_context_private", "iqpilot_private.context.iqlfgd_native", lfg_colorvis_onroad, restart_if_crash=True,
                mode="native-exec"),
  sealed_host("iqreasond", "iqpilot.talos.iqreasond.iqreasond", "iqpilot_private.context.iqreasond_host", iqreasond_onroad),

  BundleProcess("iqvd", "iqpilot_iqvd_private", "iqpilot_private.iqvd.iqvd_native", iqvd_onroad, restart_if_crash=True,
                mode="native-exec"),

  NativeProcess("mapd_manager", "iqpilot/system/mapd", ["./mapd_manager"], and_(only_offroad, not_low_power)),

  NativeProcess("iqlocd", "iqpilot/talos/iqlocd", ["./iqlocd"], only_onroad, restart_if_crash=True),
]



def native_binary(p) -> Path | None:
  if type(p) is not NativeProcess or not getattr(p, "enabled", True):
    return None
  binary = Path(BASEDIR) / p.cwd / p.cmdline[0]
  return binary if binary.is_file() else None


def linkage_fallbacks(processes, resolver: native_linkage.Resolver | None = None) -> dict[str, str]:
  resolver = resolver or native_linkage.Resolver()
  reasons = {}
  for p in processes:
    binary = native_binary(p)
    if binary is not None:
      problem = native_runtime.linkage_problem(binary, resolver)
      if problem:
        reasons[p.name] = problem
  return reasons


def native_fallbacks(processes, native_hecated: bool, library: Path = VERIFIED_LOADER_LIBRARY,
                     runner: Path = native_runtime.BUNDLE_RUNNER, identity: Path = native_runtime.IDENTITY_DIR,
                     resolver: native_linkage.Resolver | None = None) -> dict[str, str]:
  names = {p.name for p in processes} - {"iqhecated"}
  reasons = native_runtime.requirement_fallbacks(names, native_runtime.loader_problem(library), native_runtime.runner_problem(runner))
  for p in processes:
    if p.name not in reasons and getattr(p, "native_entry", None) is not None:
      problem = native_runtime.bundle_entry_problem(p.bundle, p.native_entry, bundle_root(p.bundle))
      if problem:
        reasons[p.name] = f"{problem}, so {p.name} cannot start"
  reasons |= native_runtime.sv_daemon_fallbacks(bundle_root, runner)
  sealed = native_runtime.identity_problem(identity)
  if sealed:
    reasons[native_runtime.SEALED_STATE] = sealed
  hecated = native_runtime.fallback_reasons(native_hecated, library, "iqhecated", "so iqhecated drives without nav assist")
  return hecated | reasons | linkage_fallbacks(processes, resolver)


def disable_fallen_back(processes, fallbacks: dict[str, str]) -> None:
  for p in processes:
    if p.name not in fallbacks or native_runtime.NATIVE_PROCESSES.get(p.name) != native_runtime.NATIVE_EXEC:
      continue
    p.enabled = False


NATIVE_FALLBACKS = native_fallbacks(procs, NATIVE_CONTROLSD) if TICI else {}
disable_fallen_back(procs, NATIVE_FALLBACKS)

managed_processes = {p.name: p for p in procs}

replay_processes = {p.name: p for p in (
  NativeProcess("card", "iqpilot/talos/car/native", ["./card"], only_onroad),
  NativeProcess("talosd", "iqpilot/talos/talosd/native", ["./talosd"], only_onroad),
)}
