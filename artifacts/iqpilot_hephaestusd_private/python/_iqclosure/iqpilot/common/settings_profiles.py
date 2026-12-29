"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from iqpilot.common.params import Params, ParamKeyFlag, ParamKeyType

FORMAT_VERSION = 1
MAX_PROFILES = 32
MAX_NAME_LENGTH = 32
MAX_BYTES = 1024 * 1024

EXCLUDED_FLAGS = (ParamKeyFlag.DONT_LOG | ParamKeyFlag.CLEAR_ON_MANAGER_START | ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION |
                  ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION | ParamKeyFlag.CLEAR_ON_IGNITION_ON | ParamKeyFlag.DEVELOPMENT_ONLY)
INCLUDED_TYPES = (ParamKeyType.BOOL, ParamKeyType.INT, ParamKeyType.FLOAT, ParamKeyType.STRING, ParamKeyType.JSON)
EXCLUDED_NAME = re.compile(
  r"Token|Password|Secret|Key|Auth|Dongle|Serial|Calibration|Live(Param|Torque|Delay)|CarParams|Vin$|Updater|Reboot|Shutdown|"
  r"Ssh|Github|Mapbox|Wifi|Apn|Esim|Iccid|Imei|License|Terms|Training|Version|Git(Branch|Commit|Remote)|Pair|GenuineHw|Konn3kt|"
  r"Tailscale|Bluetooth|Model(Manager|Bundle)|Download|Onroad|Offroad|Ignition|LastGPS|Sentry|Uploader|Athena|Backup|Profile(Id|Name)",
  re.IGNORECASE)
EXPLICIT_INCLUDE = frozenset({"IQDriveProfile"})
ID_PATTERN = re.compile(r"[a-f0-9]{32}")


class ProfileError(ValueError):
  pass


def _text(key) -> str:
  return key.decode() if isinstance(key, bytes) else key


def in_scope(params, key: str) -> bool:
  if key not in EXPLICIT_INCLUDE and EXCLUDED_NAME.search(key):
    return False
  try:
    flags = params.get_flags(key)
    if not flags & ParamKeyFlag.PERSISTENT or flags & EXCLUDED_FLAGS:
      return False
    return params.get_type(key) in INCLUDED_TYPES and params.get_default_value(key) is not None
  except Exception:
    return False


def scope_keys(params) -> list[str]:
  return sorted(key for key in map(_text, params.all_keys()) if in_scope(params, key))


def is_offroad(params) -> bool:
  return params.get_bool("IsOnroad") is False


def current_value(params, key: str):
  value = params.get(key, return_default=not params.uses_default_on_read(key))
  return params.get_default_value(key) if value is None else value


def capture(params, keys: list[str] | None = None, validate: Callable | None = None) -> dict:
  settings = {}
  for key in keys if keys is not None else scope_keys(params):
    try:
      value = current_value(params, key)
      if _valid(params, key, value, validate):
        settings[key] = value
    except Exception:
      continue
  return settings


def _valid(params, key, value, validate) -> bool:
  try:
    if not params.validate_value(key, value):
      return False
  except Exception:
    return False
  return validate is None or bool(validate(key, value))


def plan(params, settings, validate: Callable | None = None) -> tuple[dict, list[dict]]:
  if not isinstance(settings, dict):
    raise ProfileError("Settings payload must be an object")
  allowed = set(scope_keys(params))
  changes, skipped = {}, []
  for key, value in sorted(settings.items()):
    if key not in allowed:
      skipped.append({"key": key, "reason": "unknown_or_excluded"})
    elif not _valid(params, key, value, validate):
      skipped.append({"key": key, "reason": "invalid_value"})
    else:
      changes[key] = value
  return changes, skipped


def apply_settings(params, settings, *, validate: Callable | None = None, setter: Callable | None = None, action: str = "apply") -> dict:
  if not is_offroad(params):
    raise ProfileError("Park and turn off the ignition before applying settings")
  changes, skipped = plan(params, settings, validate)
  previous = {key: current_value(params, key) for key in changes}
  write = setter or (lambda key, value: params.put(key, value))
  changed = {key: value for key, value in changes.items() if previous[key] != value}
  written, refused, failure = [], [], None
  for key, value in changed.items():
    try:
      write(key, value)
      written.append(key)
    except Exception as error:
      if str(error) == "unavailable":
        refused.append(key)
        skipped.append({"key": key, "reason": "unavailable"})
        continue
      failure = {"key": key, "reason": str(error)}
      break
  if failure is None:
    for key in written:
      if current_value(params, key) != changed[key]:
        failure = {"key": key, "reason": "changed_by_side_effect"}
        break
  rolled_back = []
  if failure is not None:
    for key in reversed(written):
      try:
        write(key, previous[key])
        rolled_back.append(key)
      except Exception:
        continue
  result = {"success": 1 if failure is None else 0, "action": action,
            "applied": [] if failure else sorted(set(changed) - set(refused)), "unchanged": sorted(set(changes) - set(changed)),
            "skipped": skipped, "failed": [failure] if failure else [], "rolledBack": rolled_back}
  if failure is None and written:
    params.put_bool("OnroadCycleRequested", True)
    result["restartRequested"] = True
  else:
    result["restartRequested"] = False
  return result


def _now() -> str:
  return datetime.now(UTC).isoformat()


def normalize_name(name) -> str:
  if not isinstance(name, str):
    raise ProfileError("Profile name must be text")
  cleaned = " ".join(name.split())
  if not cleaned or len(cleaned) > MAX_NAME_LENGTH or any(ord(char) < 32 for char in cleaned):
    raise ProfileError(f"Profile name must be 1 to {MAX_NAME_LENGTH} characters")
  return cleaned


def validate_profile(profile) -> dict:
  if not isinstance(profile, dict):
    raise ProfileError("Invalid profile")
  profile_id, settings = profile.get("id"), profile.get("settings")
  if not isinstance(profile_id, str) or ID_PATTERN.fullmatch(profile_id) is None or not isinstance(settings, dict):
    raise ProfileError("Invalid profile")
  for stamp in ("createdAt", "updatedAt"):
    if not isinstance(profile.get(stamp), str):
      raise ProfileError("Invalid profile")
    datetime.fromisoformat(profile[stamp])
  if any(not isinstance(key, str) for key in settings):
    raise ProfileError("Invalid profile")
  return {"id": profile_id, "name": normalize_name(profile.get("name")), "createdAt": profile["createdAt"],
          "updatedAt": profile["updatedAt"], "settings": settings}


def default_path() -> str:
  from iqpilot.system.hardware.hw import Paths
  return os.path.join(Paths.params(), "settings_profiles.json")


class ProfileStore:
  def __init__(self, path: str | None = None):
    self.path = path or default_path()
    self._lock = threading.RLock()

  def _load(self) -> list[dict]:
    try:
      with open(self.path, "rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
      return []
    if len(raw) > MAX_BYTES:
      raise ProfileError("Profile store is too large")
    try:
      document = json.loads(raw)
    except ValueError as error:
      raise ProfileError("Profile store is corrupt") from error
    if not isinstance(document, dict) or document.get("version") != FORMAT_VERSION or not isinstance(document.get("profiles"), list):
      raise ProfileError("Profile store is corrupt")
    return [validate_profile(profile) for profile in document["profiles"]]

  def _save(self, profiles: list[dict]) -> None:
    raw = json.dumps({"version": FORMAT_VERSION, "profiles": profiles}, allow_nan=False).encode()
    if len(raw) > MAX_BYTES:
      raise ProfileError("Profile store is too large")
    directory = os.path.dirname(self.path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".profiles-")
    try:
      with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
      os.replace(temporary, self.path)
    finally:
      if os.path.exists(temporary):
        os.unlink(temporary)

  def all(self) -> list[dict]:
    with self._lock:
      return sorted(self._load(), key=lambda profile: profile["name"].lower())

  def summaries(self) -> list[dict]:
    return [{"id": p["id"], "name": p["name"], "createdAt": p["createdAt"], "updatedAt": p["updatedAt"],
             "settingCount": len(p["settings"])} for p in self.all()]

  def get(self, profile_id: str) -> dict:
    for profile in self.all():
      if profile["id"] == profile_id:
        return profile
    raise ProfileError("Profile not found")

  def create(self, name, settings: dict) -> dict:
    name = normalize_name(name)
    with self._lock:
      profiles = self._load()
      if len(profiles) >= MAX_PROFILES:
        raise ProfileError("Profile limit reached; delete a profile first")
      if any(profile["name"].lower() == name.lower() for profile in profiles):
        raise ProfileError("A profile with that name already exists")
      stamp = _now()
      profile = {"id": uuid4().hex, "name": name, "createdAt": stamp, "updatedAt": stamp, "settings": dict(settings)}
      self._save(profiles + [profile])
      return profile

  def update(self, profile_id: str, *, settings: dict | None = None, name=None) -> dict:
    with self._lock:
      profiles = self._load()
      target = next((profile for profile in profiles if profile["id"] == profile_id), None)
      if target is None:
        raise ProfileError("Profile not found")
      if name is not None:
        name = normalize_name(name)
        if any(profile["name"].lower() == name.lower() and profile["id"] != profile_id for profile in profiles):
          raise ProfileError("A profile with that name already exists")
        target["name"] = name
      if settings is not None:
        target["settings"] = dict(settings)
      target["updatedAt"] = _now()
      self._save(profiles)
      return target

  def delete(self, profile_id: str) -> None:
    with self._lock:
      profiles = self._load()
      remaining = [profile for profile in profiles if profile["id"] != profile_id]
      if len(remaining) == len(profiles):
        raise ProfileError("Profile not found")
      self._save(remaining)

  def export(self) -> list[dict]:
    return self.all()

  def import_profiles(self, incoming) -> dict:
    if not isinstance(incoming, list):
      raise ProfileError("Invalid profiles payload")
    valid = [validate_profile(profile) for profile in incoming]
    with self._lock:
      profiles = self._load()
      by_id = {profile["id"]: profile for profile in profiles}
      for profile in valid:
        by_id[profile["id"]] = profile
      merged = list(by_id.values())
      names = [profile["name"].lower() for profile in merged]
      if len(merged) > MAX_PROFILES or len(set(names)) != len(names):
        raise ProfileError("Imported profiles conflict with existing profiles")
      self._save(merged)
      return {"imported": len(valid)}


class SettingsProfiles:
  def __init__(self, params=None, store: ProfileStore | None = None, validate: Callable | None = None, setter: Callable | None = None):
    self.params = params or Params()
    self.store = store or ProfileStore()
    self.validate = validate
    self.setter = setter

  def summaries(self) -> list[dict]:
    return self.store.summaries()

  def create_from_current(self, name) -> dict:
    profile = self.store.create(name, capture(self.params, validate=self.validate))
    return {"id": profile["id"], "name": profile["name"], "settingCount": len(profile["settings"])}

  def save_current(self, profile_id: str) -> dict:
    profile = self.store.update(profile_id, settings=capture(self.params, validate=self.validate))
    return {"id": profile["id"], "name": profile["name"], "settingCount": len(profile["settings"])}

  def rename(self, profile_id: str, name) -> dict:
    profile = self.store.update(profile_id, name=name)
    return {"id": profile["id"], "name": profile["name"]}

  def delete(self, profile_id: str) -> None:
    self.store.delete(profile_id)

  def apply(self, profile_id: str) -> dict:
    profile = self.store.get(profile_id)
    result = apply_settings(self.params, profile["settings"], validate=self.validate, setter=self.setter, action="applyProfile")
    result["profileId"] = profile_id
    return result
