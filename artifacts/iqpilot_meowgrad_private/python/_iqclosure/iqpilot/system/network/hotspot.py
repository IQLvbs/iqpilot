# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import re
import unicodedata
from pathlib import Path

PARAMS = Path("/data/params/d")
HOTSPOT_SSID_PARAM = "HotspotSsid"
HOTSPOT_SSID_MAX_BYTES = 32


def param(name: str, default: str = "", params: Path | None = None) -> str:
  try:
    return ((params or PARAMS) / name).read_text().strip()
  except OSError:
    return default


def normalize_hotspot_ssid(value: object) -> str | None:
  if not isinstance(value, str):
    return None
  ssid = value.strip()
  if any(unicodedata.category(ch) in ("Cc", "Cs") for ch in ssid):
    return None
  if len(ssid.encode("utf-8")) > HOTSPOT_SSID_MAX_BYTES:
    return None
  return ssid


def configured_hotspot_ssid(params: Path | None = None) -> str:
  try:
    raw = ((params or PARAMS) / HOTSPOT_SSID_PARAM).read_bytes().decode("utf-8")
  except (OSError, UnicodeDecodeError):
    return ""
  return normalize_hotspot_ssid(raw) or ""


def default_hotspot_ssid(dongle: str) -> str:
  dongle = re.sub(r"[^0-9A-Za-z]", "", dongle)
  return f"weedle-{dongle[:4]}" if dongle else "weedle"
