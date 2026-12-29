"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import datetime
import json
import math

BOOL, INT, FLOAT, TIME, JSON = 1, 2, 3, 4, 5
NANOSECOND_KEYS = ("ModelManager_LastSyncTime",)
UNREADABLE_IS_OFF = frozenset((
  "AolEnabled",
  "AolMainCruiseAllowed",
  "AolUnifiedEngagementMode",
  "IQLiveSteerDelay",
  "IQSmoothStops",
  "IQTelemetryEnabled",
  "IQWireGuardEnabled",
  "NavExitLaneChange",
  "NavOnlineTargets",
  "NavigateOnIQPilot",
  "OnroadUploads",
  "OpenpilotEnabledToggle",
  "SLCFallbackPreviousSpeedLimit",
  "SLCOnlineFiller",
  "TrueSpeedLearning",
  "pqhca5or7Toggle",
))


_reported = set()


def reads_as_off(key, raw):
  name = key.decode() if isinstance(key, bytes) else key
  return name in UNREADABLE_IS_OFF and not (raw == b"" and name == "IQWireGuardEnabled")


def unreadable_value(key, raw, fallback):
  return b"0" if reads_as_off(key, raw) else fallback


def report_unreadable(warn, key, raw):
  name = key.decode() if isinstance(key, bytes) else key
  if name not in _reported:
    _reported.add(name)
    warn(f"unreadable value for param {name}, {'reading it as off' if reads_as_off(key, raw) else 'using its default'}")
def decode(kind, raw, key):
  if kind == BOOL:
    if raw not in (b"0", b"1"):
      raise ValueError("not a boolean")
    return raw == b"1"
  if kind in (INT, FLOAT):
    number = int(raw) if kind == INT else float(raw)
    name = key.decode() if isinstance(key, bytes) else key
    if kind == INT and name not in NANOSECOND_KEYS and not -2 ** 31 <= number < 2 ** 31:
      raise ValueError("number too large")
    if kind == FLOAT and not math.isfinite(number):
      raise ValueError("number not finite")
    return number
  if kind == TIME:
    return datetime.datetime.fromisoformat(raw.decode("utf-8"))
  if kind == JSON:
    try:
      return json.loads(raw)
    except RecursionError:
      raise ValueError("nested too deeply") from None
  return raw.decode("utf-8") if kind == 0 else raw
