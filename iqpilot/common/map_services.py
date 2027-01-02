# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import threading
import time

MAPBOX_API_HOST = "https://api.mapbox.com"
TOMTOM_API_HOST = "https://api.tomtom.com"
KONN3KT_CREDENTIAL = "konn3kt"
DEVICE_TOKEN_TTL_S = 50 * 60

_token_lock = threading.Lock()
_device_token: dict = {"dongle": "", "token": "", "until": 0.0}


def _text(value) -> str:
  if isinstance(value, bytes):
    value = value.decode("utf-8", errors="ignore")
  return value.strip() if isinstance(value, str) else ""


def _param(params, key: str) -> str:
  try:
    return _text(params.get(key))
  except Exception:
    return ""


def _params(params):
  if params is not None:
    return params
  from iqpilot.common.params import Params
  return Params()


def _dongle(params) -> str:
  dongle = _param(params, "DongleId")
  return "" if dongle in ("", "UnregisteredDevice") else dongle


def user_mapbox_token(params) -> str:
  token = _param(params, "MapboxToken")
  return "" if token and token == _param(params, "MapboxTokenDefaultApplied") else token


def user_tomtom_token(params) -> str:
  return _param(params, "TomTomToken")


def clear_default_mapbox_token(params) -> None:
  applied = _param(params, "MapboxTokenDefaultApplied")
  if not applied:
    return
  if _param(params, "MapboxToken") == applied:
    params.remove("MapboxToken")
  params.remove("MapboxTokenDefaultApplied")


def mapbox_credential(params=None) -> str:
  params = _params(params)
  return user_mapbox_token(params) or (KONN3KT_CREDENTIAL if _dongle(params) else "")


def tomtom_credential(params=None) -> str:
  params = _params(params)
  return user_tomtom_token(params) or (KONN3KT_CREDENTIAL if _dongle(params) else "")


def device_headers(params=None) -> tuple[str, dict[str, str]]:
  dongle = _dongle(_params(params))
  if not dongle:
    return "", {}
  with _token_lock:
    now = time.monotonic()
    if _device_token["dongle"] != dongle or not _device_token["token"] or now >= _device_token["until"]:
      try:
        from iqpilot.common.api import Api
        token = Api(dongle).get_token(expiry_hours=1)
      except Exception:
        return dongle, {}
      if not token:
        return dongle, {}
      _device_token.update(dongle=dongle, token=token, until=now + DEVICE_TOKEN_TTL_S)
    return dongle, {"Authorization": f"JWT {_device_token['token']}"}


def _konn3kt_host() -> str:
  from iqpilot.common.api import konn3kt_api_host
  return konn3kt_api_host()


def mapbox_request(credential: str, path: str, query: dict | None = None, params=None) -> tuple[str, dict, dict] | None:
  query = {key: value for key, value in (query or {}).items() if key != "access_token"}
  if not credential:
    return None
  if credential != KONN3KT_CREDENTIAL:
    return MAPBOX_API_HOST + path, {**query, "access_token": credential}, {}
  _, headers = device_headers(params)
  if not headers:
    return None
  return _konn3kt_host() + "/maps" + path, query, headers


def tomtom_request(credential: str, path: str, query: dict | None = None, params=None) -> tuple[str, dict, dict] | None:
  query = {key: value for key, value in (query or {}).items() if key != "key"}
  if not credential:
    return None
  if credential != KONN3KT_CREDENTIAL:
    return TOMTOM_API_HOST + path, {**query, "key": credential}, {}
  dongle, headers = device_headers(params)
  if not headers:
    return None
  return f"{_konn3kt_host()}/v1/devices/{dongle}/maps/tomtom{path}", query, headers
