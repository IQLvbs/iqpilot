# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import json
from dataclasses import dataclass

from iqpilot.system.updated.slot_revert import CHECKING, ONROAD, UPDATING


@dataclass(frozen=True)
class SlotView:
  active: str
  active_version: str
  other: str
  other_version: str
  blocker: str
  refusal: str = ""


def parse_slot_info(raw) -> SlotView | None:
  if isinstance(raw, bytes):
    raw = raw.decode("utf-8", "replace")
  try:
    info = json.loads(raw) if isinstance(raw, str) else raw
  except ValueError:
    return None
  if not isinstance(info, dict) or not info.get("active"):
    return None
  refusal = info.get("refusal")
  return SlotView(str(info.get("active", "")), str(info.get("active_version", "")),
                  str(info.get("other", "")), str(info.get("other_version", "")), str(info.get("blocker", "")),
                  refusal if isinstance(refusal, str) else "")


def active_slot_text(view: SlotView | None) -> str:
  if view is None:
    return "Unknown"
  return f"{view.active} ({view.active_version})" if view.active_version else view.active


def other_slot_text(view: SlotView | None) -> str:
  if view is None:
    return ""
  return f"{view.other} ({view.other_version})" if view.other_version else view.other


def revert_state(view: SlotView | None, offroad: bool, updater_state: str) -> tuple[bool, str]:
  if not offroad:
    return False, ONROAD
  if (updater_state or "idle") != "idle":
    return False, UPDATING
  if view is None:
    return False, CHECKING
  if view.blocker:
    return False, view.blocker
  return True, view.refusal or view.other_version
