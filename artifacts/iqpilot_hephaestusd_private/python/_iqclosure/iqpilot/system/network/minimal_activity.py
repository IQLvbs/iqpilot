"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any

ENABLED_PARAM = "MinimalNetworkActivity"
BYPASS_PARAM = "MinimalNetworkBypassSsids"
MAX_BYPASS_SSIDS = 16
MAX_SSID_BYTES = 32
CACHE_SECS = 2.0


def normalize_ssids(value: Any) -> list[str]:
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("utf-8", "replace")
  if isinstance(value, str):
    try:
      value = json.loads(value) if value.strip() else []
    except ValueError:
      value = [value]
  if not isinstance(value, (list, tuple)):
    return []
  result: list[str] = []
  for item in value:
    if not isinstance(item, str):
      continue
    ssid = item.strip()
    if not ssid or len(ssid.encode("utf-8")) > MAX_SSID_BYTES or ssid in result:
      continue
    result.append(ssid)
    if len(result) >= MAX_BYPASS_SSIDS:
      break
  return result


def read_settings(params) -> tuple[bool, list[str]]:
  try:
    enabled = bool(params.get_bool(ENABLED_PARAM))
  except Exception:
    enabled = False
  try:
    ssids = normalize_ssids(params.get(BYPASS_PARAM))
  except Exception:
    ssids = []
  return enabled, ssids


def write_settings(params, enabled: bool | None = None, bypass_ssids: Any = None) -> tuple[bool, list[str]]:
  if enabled is not None:
    params.put_bool(ENABLED_PARAM, bool(enabled))
  if bypass_ssids is not None:
    params.put(BYPASS_PARAM, normalize_ssids(bypass_ssids))
  return read_settings(params)


def toggle_bypass(params, ssid: str) -> list[str]:
  _enabled, ssids = read_settings(params)
  next_ssids = [s for s in ssids if s != ssid] if ssid in ssids else [*ssids, ssid]
  return write_settings(params, bypass_ssids=next_ssids)[1]


def connected_ssid() -> str:
  try:
    from iqpilot.system.network import client as iq_network
    wifi = (iq_network.state() or {}).get("wifi", {}) or {}
    return str(wifi.get("ssid") or "") if wifi.get("connected") else ""
  except Exception:
    return ""


def saved_ssids() -> list[str]:
  try:
    from iqpilot.system.network import client as iq_network
    networks = (iq_network.state() or {}).get("networks", []) or []
  except Exception:
    return []
  return normalize_ssids([str(n.get("ssid") or "") for n in networks if isinstance(n, dict) and n.get("saved")])


def _default_params():
  from iqpilot.common.params import Params
  return Params()


class MinimalNetworkPolicy:
  def __init__(self, params_factory: Callable[[], Any] = _default_params, ssid_source: Callable[[], str] = connected_ssid,
               clock: Callable[[], float] = lambda: time.monotonic(), cache_secs: float = CACHE_SECS):
    self._params_factory = params_factory
    self._params = None
    self._ssid_source = ssid_source
    self._clock = clock
    self._cache_secs = cache_secs
    self._lock = threading.Lock()
    self._state: dict[str, Any] = {}
    self._at = float("-inf")

  def state(self) -> dict[str, Any]:
    with self._lock:
      now = self._clock()
      if now - self._at >= self._cache_secs:
        self._state = self._compute()
        self._at = now
      return dict(self._state)

  def _compute(self) -> dict[str, Any]:
    try:
      if self._params is None:
        self._params = self._params_factory()
      enabled, ssids = read_settings(self._params)
    except Exception:
      enabled, ssids = False, []
    current = ""
    if enabled and ssids:
      try:
        current = str(self._ssid_source() or "")
      except Exception:
        current = ""
    bypassed = bool(current) and current in ssids
    return {"enabled": enabled, "bypassSsids": ssids, "currentSsid": current, "bypassed": bypassed, "active": enabled and not bypassed}

  def enabled(self) -> bool:
    return bool(self.state()["enabled"])

  def active(self) -> bool:
    return bool(self.state()["active"])


_default: MinimalNetworkPolicy | None = None
_default_lock = threading.Lock()


def default_policy() -> MinimalNetworkPolicy:
  global _default
  with _default_lock:
    if _default is None:
      _default = MinimalNetworkPolicy()
    return _default
