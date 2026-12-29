# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
import functools
import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from iqpilot.system.ui.soft import canvas

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CEREAL = ROOT / "cereal"


def _car_schema_dir() -> Path:
  sibling = ROOT.parent.parent / "iqdbc" / "iqdbc" / "car"
  if (sibling / "car.capnp").is_file():
    return sibling
  try:
    import iqdbc
  except ImportError:
    return sibling
  installed = Path(iqdbc.__file__).resolve().parent / "car"
  return installed if (installed / "car.capnp").is_file() else sibling


CAR = _car_schema_dir()
SCHEMAS = (CEREAL / "log.capnp", CEREAL / "legacy.capnp", CEREAL / "custom.capnp", CAR / "car.capnp")
SOURCES = (HERE / "inputs.cc", HERE / "inputs.h", *SCHEMAS)

XYZ, TEXT, ROUTE, LIST, PANDAS = 64, 512, 4096, 64, 4
I32, U32, F32, F64, U64, U8 = ctypes.c_int32, ctypes.c_uint32, ctypes.c_float, ctypes.c_double, ctypes.c_uint64, ctypes.c_uint8


def _s(*fields):
  return type("S", (ctypes.Structure,), {"_fields_": list(fields)})


Text = _s(("n", I32), ("truncated", I32), ("bytes", U8 * TEXT))
Xyz = _s(("n", I32), ("pad", I32), ("x", F32 * XYZ), ("y", F32 * XYZ), ("z", F32 * XYZ))
CarState = _s(*[(n, F32) for n in ("v_ego", "v_ego_cluster", "a_ego", "v_cruise_cluster", "yaw_rate", "steering_angle_deg")],
              *[(n, I32) for n in ("left_blinker", "right_blinker", "cruise_fault_lateral", "steering_pressed", "gear_shifter", "standstill")])
ControlsState = _s(("curvature", F32), ("desired_curvature", F32), ("v_cruise_deprecated", F32), ("steering_angle_desired_deg", F32),
                   ("lateral_which", I32), ("lateral_kind", I32))
TalosState = _s(*[(n, I32) for n in ("enabled", "engageable", "experimental", "state", "alert_size", "alert_status")],
                    ("alert_text1", Text), ("alert_text2", Text), ("alert_type", Text))
IqState = _s(("aol_state", I32), ("aol_enabled", I32), ("aol_active", I32), ("aol_available", I32))
CarControl = _s(("lat_active", I32), ("long_active", I32), ("steering_angle_deg", F32), ("torque_output", F32))
CarParams = _s(("longitudinal_control", I32), ("pad", I32))
DeviceState = _s(("started", I32), ("device_type", I32), ("network_type", I32), ("network_strength", I32), ("thermal_status", I32), ("egpu_dock_present", I32),
                 ("network_metered", I32), ("last_athena_ping", U64))
PandaStates = _s(("n", I32), ("pad", I32), ("panda_type", I32 * PANDAS), ("ignition_line", I32 * PANDAS), ("ignition_can", I32 * PANDAS))
CameraState = _s(("exposure_val_percent", F32), ("sensor", I32))
Model = _s(("frame_id", U32), *[(n, I32) for n in ("n_lanes", "n_edges", "n_lane_probs", "n_edge_stds", "n_accel_x", "stop_valid")],
           ("stop_distance", F32), ("stop_probability", F32), ("position", Xyz), ("lanes", Xyz * 4), ("edges", Xyz * 2),
           ("lane_probs", F32 * XYZ), ("edge_stds", F32 * XYZ), ("accel_x", F32 * XYZ))
RadarState = _s(("status", I32 * 2), ("d_rel", F32 * 2), ("y_rel", F32 * 2), ("v_rel", F32 * 2))
Track = _s(("label", I32), *[(n, F32) for n in ("x1", "y1", "x2", "y2", "prob")])
VehicleTracks = _s(("frame_id", U32), *[(n, I32) for n in ("frame_width", "frame_height", "wide", "n", "pad")], ("tracks", Track * LIST))
Object = _s(("label", I32), *[(n, F32) for n in ("x", "y", "z", "width", "height", "length", "prob")])
Environment = _s(("model_valid", I32), ("n", I32), ("objects", Object * LIST))
Calibration = _s(*[(n, I32) for n in ("cal_status", "n_rpy", "n_wide", "n_height")], ("rpy", F32 * XYZ), ("wide", F32 * XYZ),
                 ("height", F32 * XYZ))
DeviceMotion = _s(("valid", I32), ("pad", I32), ("x", F32), ("y", F32), ("z", F32), ("pad2", F32))
NavRender = _s(*[(n, I32) for n in ("active", "next_type", "next_direction", "n_route", "n_simplified", "route_active")],
               ("route_version", U32), ("maneuver_base_index", U32), ("n_maneuvers", I32), ("pad", I32),
               *[(n, F64) for n in ("current_latitude", "current_longitude", "destination_latitude", "destination_longitude")],
               *[(n, F32) for n in ("bearing_deg", "next_distance", "zoom_hint", "distance_meters", "duration_seconds", "pad2")],
               ("route_id", Text), ("route", F64 * (2 * ROUTE)), ("simplified", F64 * (2 * ROUTE)))
NavState = _s(*[(n, I32) for n in ("active", "next_valid", "next_type", "next_direction")], ("next_description", Text), ("destination_valid", I32),
              ("pad", I32), ("destination_latitude", F64), ("destination_longitude", F64), ("next_distance", F32),
              ("pad2", F32))
LiveData = _s(("road_name", Text))
Scalars = _s(("allow_throttle", I32), ("lead_assist_active", I32), ("lead_assist_slot", I32),
             *[(n, F32) for n in ("power_draw_w", "lateral_delay", "roll", "angle_offset_deg", "angle_offset_average_deg")])
Events = _s(("n", I32), ("pad", I32), ("name", I32 * LIST), ("override_longitudinal", I32 * LIST))
DriverMonitoring = _s(*[(n, I32) for n in ("hands_on_wheel_mode", "is_active_mode", "is_rhd", "face_detected")], ("awareness_status", F32),
                      ("n_events", I32), ("event_name", I32 * LIST))
DriverData = _s(*[(n, I32) for n in ("n_orientation", "n_orientation_std", "n_position", "pad")], ("orientation", F32 * 3),
                ("orientation_std", F32 * 3), ("position", F32 * 2), ("left_eye_prob", F32), ("right_eye_prob", F32),
                ("sunglasses_prob", F32), ("face_prob", F32))
DriverState = _s(("left", DriverData), ("right", DriverData), ("wheel_on_right_prob", F32), ("pad", F32))
IqPlan = _s(*[(n, I32) for n in ("speed_limit_valid", "speed_limit_last_valid", "assist_state", "pad")],
            *[(n, F32) for n in ("speed_limit", "speed_limit_last", "speed_limit_offset", "speed_limit_final_last")])
IqCarState = _s(("eps_steering", I32), ("pad", I32))
Meta = _s(("mono_time", U64), ("valid", I32), ("pad", I32))
SERVICES = ("carState", "controlsState", "talosState", "iqState", "carControl", "carOutput", "carParams", "deviceState", "pandaStates",
            "wideRoadCameraState", "roadCameraState", "modelV2", "radarState", "iqDriveModelData", "iqVehicleTracks", "iqEnvironment",
            "extrinsicsCalibration", "deviceMotion", "iqNavRenderState", "iqNavState", "iqLiveData", "egpuDockState", "longitudinalPlan",
            "lateralDelay", "vehicleParameters", "onroadEvents", "driverMonitoringState", "iqPlan", "driverStateV2", "iqCarState")
Inputs = _s(("meta", Meta * len(SERVICES)), ("car_state", CarState), ("controls_state", ControlsState), ("talos_state", TalosState),
            ("iq_state", IqState), ("car_control", CarControl), ("car_params", CarParams), ("device_state", DeviceState),
            ("panda_states", PandaStates), ("wide_road_camera", CameraState), ("road_camera", CameraState), ("model", Model),
            ("radar_state", RadarState), ("backup_path", Xyz), ("vehicle_tracks", VehicleTracks), ("environment", Environment),
            ("calibration", Calibration), ("device_motion", DeviceMotion), ("nav_render", NavRender), ("nav_state", NavState),
            ("live_data", LiveData), ("scalars", Scalars), ("events", Events), ("driver_monitoring", DriverMonitoring), ("iq_plan", IqPlan), ("driver_state", DriverState),
            ("iq_car_state", IqCarState))


def _digest() -> str:
  h = hashlib.sha256()
  for p in SOURCES:
    h.update(p.read_bytes())
  return h.hexdigest()[:16]


PREFIXES = (Path("/opt/homebrew"), Path("/usr/local"), Path("/usr"))


def _package():
  try:
    import capnproto
  except ImportError:
    return None
  return Path(capnproto.BIN_DIR), Path(capnproto.INCLUDE_DIR), Path(capnproto.LIB_DIR)


def _capnpc() -> str | None:
  pkg = _package()
  if pkg is not None and (pkg[0] / "capnpc").exists():
    return str(pkg[0] / "capnpc")
  found = shutil.which("capnpc")
  if found:
    return found
  for prefix in PREFIXES:
    if (prefix / "bin" / "capnpc").exists():
      return str(prefix / "bin" / "capnpc")
  return None


def _capnp_flags() -> list[str]:
  pkg = _package()
  if pkg is not None:
    return [f"-I{pkg[1]}", f"-L{pkg[2]}", "-lcapnp", "-lkj"]
  pkg_config = shutil.which("pkg-config") or next((str(p / "bin" / "pkg-config") for p in PREFIXES if (p / "bin" / "pkg-config").exists()), None)
  if pkg_config and subprocess.run([pkg_config, "--exists", "capnp"]).returncode == 0:
    return shlex.split(subprocess.run([pkg_config, "--cflags", "--libs", "capnp"], check=True, capture_output=True, text=True).stdout)
  for prefix in PREFIXES:
    if (prefix / "include" / "capnp" / "serialize.h").exists():
      return [f"-I{prefix / 'include'}", f"-L{prefix / 'lib'}", "-lcapnp", "-lkj"]
  raise RuntimeError("the capnp headers and library are missing: install the capnproto package or capnp from the Brewfile")


def available() -> bool:
  try:
    return _capnpc() is not None and bool(_capnp_flags())
  except RuntimeError:
    return False


def _build() -> Path:
  if canvas.on_device():
    shipped = HERE / "libiqinputs.so"
    if not shipped.is_file():
      raise RuntimeError(f"{shipped} is missing and a device does not build it")
    return shipped
  cache = Path(tempfile.gettempdir()) / f"iqinputs-{_digest()}"
  lib = cache / "libiqinputs.so"
  if lib.exists():
    return lib
  work = Path(tempfile.mkdtemp(prefix="iqinputs-"))
  gen = generate(work)
  out = work / "libiqinputs.so"
  subprocess.run(["c++", "-std=c++17", "-O2", "-shared", "-fPIC", f"-I{work}", f"-I{gen}", "-o", str(out), str(HERE / "inputs.cc"),
                  *map(str, sorted(gen.glob("*.c++"))), *_capnp_flags()], check=True)
  cache.mkdir(parents=True, exist_ok=True)
  os.replace(out, lib)
  shutil.rmtree(work, ignore_errors=True)
  return lib


def generate(work: Path) -> Path:
  gen = work / "cereal" / "gen" / "cpp"
  gen.mkdir(parents=True)
  capnpc = _capnpc()
  if capnpc is None:
    raise RuntimeError("capnpc is missing: install the capnproto package or capnp from the Brewfile")
  subprocess.run([capnpc, f"--src-prefix={CEREAL}", f"--src-prefix={CAR}", f"--import-path={CAR}", f"--import-path={CEREAL}",
                  *map(str, SCHEMAS), f"-oc++:{gen}"], check=True,
                 env=dict(os.environ, PATH=os.pathsep.join((str(Path(capnpc).parent), os.environ.get("PATH", "")))))
  return gen


@functools.cache
def lib() -> ctypes.CDLL:
  lib = ctypes.CDLL(str(_build()))
  lib.iq_inputs_service.argtypes = [ctypes.c_char_p]
  lib.iq_inputs_decode.argtypes = [ctypes.POINTER(Inputs), ctypes.c_char_p, ctypes.c_size_t]
  assert lib.iq_sizeof_inputs() == ctypes.sizeof(Inputs)
  return lib
