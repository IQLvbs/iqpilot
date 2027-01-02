import json
import platform
from pathlib import Path

from iqpilot.common.params import Params

_GPS_SERVICES = ("gpsLocationExternal", "gpsLocation")
_POSITION_PARAM_KEYS = ("LastGPSPosition", "LastGPSPositionIQLoc")


def _decode_param(value) -> str:
  if isinstance(value, bytes):
    return value.decode("utf-8", errors="ignore").strip()
  if isinstance(value, str):
    return value.strip()
  return ""


def render_route(render_state) -> dict | None:
  if render_state is None:
    return None
  return {
    "active": bool(getattr(render_state, "routeActive", False)),
    "routeId": str(getattr(render_state, "routeId", "")),
    "durationSeconds": float(getattr(render_state, "durationSeconds", 0.0)),
    "distanceMeters": float(getattr(render_state, "distanceMeters", 0.0)),
    "destinationLatitude": float(getattr(render_state, "destinationLatitude", 0.0)),
    "destinationLongitude": float(getattr(render_state, "destinationLongitude", 0.0)),
  }


def active_navigation_route(params: Params, render_state=None) -> dict | None:
  destination = params.get("NavigationDestination")
  route = render_route(render_state)
  if not isinstance(destination, dict) or not isinstance(route, dict):
    return None
  if not params.get_bool("NavigationActive") or not route.get("active"):
    return None
  if (route.get("destinationLatitude") != destination.get("latitude")
      or route.get("destinationLongitude") != destination.get("longitude")):
    return None
  return route


def resolve_mapbox_token(params: Params | None = None) -> str:
  params = params or Params()
  token = _decode_param(params.get("MapboxToken"))
  if token and token == _decode_param(params.get("MapboxTokenDefaultApplied")):
    return ""
  return token


def _valid_lat_lon(lat: float, lon: float) -> bool:
  return abs(lat) <= 90.0 and abs(lon) <= 180.0 and (abs(lat) > 1e-4 or abs(lon) > 1e-4)


def _float_field(data: dict, *names: str) -> float:
  for name in names:
    if name in data:
      return float(data.get(name) or 0.0)
  return 0.0


def _position_from_json(raw) -> tuple[float, float, float, bool]:
  try:
    data = raw if isinstance(raw, dict) else json.loads(_decode_param(raw))
    if not isinstance(data, dict):
      return 0.0, 0.0, 0.0, False
    lat = _float_field(data, "latitude", "lat")
    lon = _float_field(data, "longitude", "lon", "lng")
    if _valid_lat_lon(lat, lon):
      return lat, lon, _float_field(data, "bearing", "bearingDeg"), True
  except (TypeError, ValueError, json.JSONDecodeError):
    pass
  return 0.0, 0.0, 0.0, False


def _position_from_msg(msg, lat_name: str = "latitude", lon_name: str = "longitude",
                       bearing_name: str = "bearingDeg") -> tuple[float, float, float, bool]:
  try:
    lat = float(getattr(msg, lat_name, 0.0))
    lon = float(getattr(msg, lon_name, 0.0))
    if _valid_lat_lon(lat, lon):
      return lat, lon, float(getattr(msg, bearing_name, 0.0)), True
  except Exception:
    pass
  return 0.0, 0.0, 0.0, False


def _position_from_params(params: Params) -> tuple[float, float, float, bool]:
  for key in _POSITION_PARAM_KEYS:
    lat, lon, bearing, valid = _position_from_json(params.get(key))
    if valid:
      return lat, lon, bearing, True
  return 0.0, 0.0, 0.0, False


def current_or_last_gps_position(params: Params | None = None) -> tuple[float, float, float, bool]:
  import sys
  ui_state = getattr(sys.modules.get("iqpilot.talos.ui.ui_state"), "ui_state", None)

  if ui_state is not None:
    for service in _GPS_SERVICES:
      try:
        lat, lon, bearing, valid = _position_from_msg(ui_state.sm[service])
        if valid:
          return lat, lon, bearing, True
      except Exception:
        pass

    try:
      lat, lon, bearing, valid = _position_from_msg(
        ui_state.sm["iqNavRenderState"],
        lat_name="currentLatitude",
        lon_name="currentLongitude",
        bearing_name="bearingDeg",
      )
      if valid:
        return lat, lon, bearing, True
    except Exception:
      pass

  explicit_params = params is not None
  params = params or (ui_state.params if ui_state is not None else Params())
  lat, lon, bearing, valid = _position_from_params(params)
  if valid:
    return lat, lon, bearing, True

  if not explicit_params and platform.system() != "Darwin" and Path("/dev/shm/params/d").exists():
    try:
      lat, lon, bearing, valid = _position_from_params(Params("/dev/shm/params"))
      if valid:
        return lat, lon, bearing, True
    except Exception:
      pass

  return 0.0, 0.0, 0.0, False
