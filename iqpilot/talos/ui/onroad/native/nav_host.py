# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
import os
import threading

from iqpilot.talos.ui.onroad.native import scene_native as sn

READ_BOOL = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_char_p)
WRITE_BOOL = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_char_p)
LAST_POSITION = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_double))
CHINA_SHIFT = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_double, ctypes.c_double, ctypes.POINTER(ctypes.c_double))
TRANSPORT = -1


class OnroadNav(ctypes.Structure):
  _fields_ = [("ctx", ctypes.c_void_p), ("read_bool", READ_BOOL), ("write_bool", WRITE_BOOL), ("last_position", LAST_POSITION),
              ("china_shift", CHINA_SHIFT), ("io", sn.NavTilesIo), ("tiles", sn.NavTilesConfig), ("big_ui", ctypes.c_int32),
              ("force_visible", ctypes.c_int32), ("sync_card", ctypes.c_int32), ("pad", ctypes.c_int32)]


_libc = ctypes.CDLL(None)
_libc.malloc.restype = ctypes.c_void_p
_libc.malloc.argtypes = [ctypes.c_size_t]


def _respond(out, status: int, body: bytes) -> int:
  buf = _libc.malloc(max(1, len(body)))
  if not buf:
    return TRANSPORT
  ctypes.memmove(buf, body, len(body))
  out.contents.status, out.contents.body, out.contents.len = int(status), buf, len(body)
  return 0


class PythonTileFetch:
  def __init__(self, params):
    self._params = params
    self._session = None
    self._lock = threading.Lock()

  def session(self):
    with self._lock:
      if self._session is None:
        import requests
        self._session = requests.Session()
      return self._session

  def __call__(self, kind: int, token: str, style: str, z: int, x: int, y: int, timeout: float) -> tuple[int, bytes] | None:
    from iqpilot.common.map_services import mapbox_request
    from iqpilot.ui.onroad.nav_map_panel import TILE_SCALE, TILE_SIZE, build_amap_tile_url
    from iqpilot.ui.onroad.nav_map_utils import mapbox_tile_path
    if kind == 1:
      url, query = build_amap_tile_url(z, x, y)
      headers = None
    else:
      request = mapbox_request(token, mapbox_tile_path(z, x, y, tile_size=TILE_SIZE, scale=TILE_SCALE, style=style), params=self._params)
      if request is None:
        return None
      url, query, headers = request
    response = self.session().get(url, params=query, headers=headers, timeout=timeout)
    return response.status_code, response.content


class NavHost:
  def __init__(self, params, big_ui: bool = True, force_visible: bool = False, fetch=None, now=None, token=None, position=None, china=None,
               tiles: dict | None = None, sync_card: bool = False):
    from iqpilot.talos.ui.lib.nav_helpers import current_or_last_gps_position, resolve_mapbox_token
    from iqpilot.ui.onroad import nav_map_panel as nmp
    from iqpilot.ui.onroad import offline_tiles
    self.params = params
    self._fetch = fetch or PythonTileFetch(params)
    self._token = token or (lambda: resolve_mapbox_token(params))
    self._position = position or (lambda: current_or_last_gps_position(params))
    self._china = china if china is not None else _china_shift
    self.errors = 0
    cfg = {"cache_root": str(nmp.TILE_CACHE_ROOT), "offline_mbtiles": os.environ.get("IQPILOT_OFFLINE_MBTILES", ""),
           "offline_tile_root": os.environ.get("IQPILOT_OFFLINE_TILE_ROOT", ""), "default_tile_root": str(offline_tiles.DEFAULT_OFFLINE_TILE_ROOT),
           "default_map_root": str(offline_tiles.DEFAULT_OFFLINE_MAP_ROOT), "cache_limit": nmp.PANEL_CACHE_LIMIT, "inline_jobs": 0,
           "mapbox_disabled": int(nmp.MAPBOX_PROVIDER_DISABLED), "cache_disabled": int(nmp.MAPBOX_CACHE_DISABLED), "workers": 3}
    cfg.update(tiles or {})
    self._strings = [cfg[k].encode() for k in ("cache_root", "offline_mbtiles", "offline_tile_root", "default_tile_root", "default_map_root")]
    self._callbacks = (READ_BOOL(self._read_bool), WRITE_BOOL(self._write_bool), LAST_POSITION(self._last_position),
                       CHINA_SHIFT(self._china_shift), sn.TILES_NOW(lambda ctx: now()) if now else sn.TILES_NOW(0),
                       sn.TILES_TOKEN(self._token_cb), sn.TILES_FETCH(self._fetch_cb))
    read_bool, write_bool, last_position, china_shift, now_cb, token_cb, fetch_cb = self._callbacks
    io = sn.NavTilesIo(None, now_cb, token_cb, fetch_cb, sn.TILES_DATUM_UPDATE(0), sn.NAV_DATUM(0))
    tiles_cfg = sn.NavTilesConfig(*self._strings, cfg["cache_limit"], cfg["inline_jobs"], cfg["mapbox_disabled"], cfg["cache_disabled"],
                                  cfg["workers"], 0)
    self.config = OnroadNav(None, read_bool, write_bool, last_position, china_shift, io, tiles_cfg, int(big_ui), int(force_visible),
                            int(sync_card), 0)

  def _guard(self, fn, fallback):
    try:
      return fn()
    except Exception:
      self.errors += 1
      return fallback

  def _read_bool(self, ctx, key):
    return self._guard(lambda: int(bool(self.params.get_bool(key.decode()))), 0)

  def _write_bool(self, ctx, key):
    self._guard(lambda: self.params.put_bool(key.decode(), True), None)

  def _last_position(self, ctx, out):
    lat, lon, bearing, valid = self._guard(self._position, (0.0, 0.0, 0.0, False))
    if not valid:
      return 0
    out[0], out[1], out[2] = lat, lon, bearing
    return 1

  def _china_shift(self, ctx, lat, lon, shifted):
    result = self._guard(lambda: self._china(lat, lon), None)
    if result is None:
      return 0
    shifted[0], shifted[1] = result
    return 1

  def _token_cb(self, ctx, out, cap):
    token = self._guard(self._token, "").encode()
    if len(token) >= cap:
      return -1
    ctypes.memmove(out, token + b"\0", len(token) + 1)
    return len(token)

  def _fetch_cb(self, ctx, kind, token, style, z, x, y, timeout, out):
    result = self._guard(lambda: self._fetch(kind, (token or b"").decode(), (style or b"").decode(), z, x, y, timeout), None)
    if result is None:
      return TRANSPORT
    return _respond(out, *result)


def _china_shift(lat: float, lon: float) -> tuple[float, float] | None:
  from iqpilot.ui.onroad import map_datum
  if not map_datum.in_china(lat, lon):
    return None
  shifted = map_datum._client.wgs84_to_gcj02(lat, lon)
  return shifted.latitude, shifted.longitude
