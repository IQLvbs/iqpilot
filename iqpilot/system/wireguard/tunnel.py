"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import errno
import json
import os
import stat
import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

WG_ROOT = Path(os.environ.get("IQ_WIREGUARD_ROOT", "/data/wg"))
WG_STATUS = Path(os.environ.get("IQ_WIREGUARD_STATUS", "/dev/shm/iq_wireguard.json"))
KERNEL_SERVICE = Path("/etc/sv/iqwgd/run")
HANDSHAKE_STALE_S = 180.0
STATUS_STALE_S = 30.0
PARAM_ENABLED = "IQWireGuardEnabled"
PARAM_CONFIG = "IQWireGuardConfig"
MAX_FILE_BYTES = 16384
CONFIG_FIELDS = {
  "address": "WG_ADDRESS",
  "peerPublicKey": "WG_PEER_PUBKEY",
  "endpoint": "WG_ENDPOINT",
  "allowedIps": "WG_ALLOWED_IPS",
  "keepalive": "WG_KEEPALIVE",
}

wall_clock = time.time  # noqa: TID251


class TunnelState(StrEnum):
  NOT_INSTALLED = "not_installed"
  OFF = "off"
  UNCONFIGURED = "unconfigured"
  WAITING = "waiting"
  CONNECTING = "connecting"
  CONNECTED = "connected"
  STALE = "stale"
  ERROR = "error"


@dataclass(frozen=True)
class TunnelStatus:
  state: TunnelState
  address: str = ""
  endpoint: str = ""
  handshake: float = 0.0
  public_key: str = ""
  error: str = ""
  updated: float = field(default_factory=lambda: wall_clock())

  def handshake_age(self, now: float | None = None) -> float | None:
    if self.handshake <= 0:
      return None
    return max(0.0, (wall_clock() if now is None else now) - self.handshake)


def read_small(path: Path, limit: int = MAX_FILE_BYTES) -> str:
  fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
  try:
    mode = os.fstat(fd).st_mode
    if stat.S_ISDIR(mode):
      raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
    if not stat.S_ISREG(mode):
      raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), str(path))
    data = b""
    while len(data) <= limit:
      chunk = os.read(fd, limit + 1 - len(data))
      if not chunk:
        break
      data += chunk
  finally:
    os.close(fd)
  if len(data) > limit:
    raise OSError(errno.EFBIG, os.strerror(errno.EFBIG), str(path))
  return data.decode().replace("\r\n", "\n").replace("\r", "\n")


def clear_path(path: Path) -> None:
  try:
    path.unlink()
  except FileNotFoundError:
    pass
  except (IsADirectoryError, PermissionError):
    try:
      path.rmdir()
    except OSError:
      pass


def write_new(path: Path, text: str, mode: int) -> None:
  clear_path(path)
  fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
  with os.fdopen(fd, "w") as f:
    f.write(text)


def parse_env(text: str) -> dict[str, str]:
  values: dict[str, str] = {}
  for raw in text.splitlines():
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
      continue
    key, _, value = line.partition("=")
    value = value.split(" #", 1)[0].strip().strip("'\"")
    values[key.strip().removeprefix("export ").strip()] = value
  return values


def _default_params():
  from iqpilot.common.params import Params
  return Params()


def config_values(root: Path = WG_ROOT, params=None) -> dict[str, str]:
  try:
    raw = (params or _default_params()).get(PARAM_CONFIG)
  except Exception:
    raw = None
  if isinstance(raw, dict) and raw:
    values = {}
    for field, key in CONFIG_FIELDS.items():
      value = raw.get(field)
      if isinstance(value, list):
        value = ",".join(str(v) for v in value)
      if value not in (None, ""):
        values[key] = str(value)
    return values
  try:
    return parse_env(read_small(root / "wg.env"))
  except OSError:
    return {}


def installed(root: Path = WG_ROOT) -> bool:
  return KERNEL_SERVICE.is_file()


def enabled(params=None) -> bool:
  try:
    return bool((params or _default_params()).get(PARAM_ENABLED, return_default=True))
  except Exception:
    return True


def set_enabled(on: bool, params=None) -> bool:
  try:
    (params or _default_params()).put_bool(PARAM_ENABLED, bool(on))
  except Exception:
    return False
  return True


def public_key(root: Path = WG_ROOT) -> str:
  try:
    return read_small(root / "publickey").strip()
  except OSError:
    return ""


def write_status(status: TunnelStatus, path: Path = WG_STATUS) -> None:
  tmp = path.with_name(path.name + ".tmp")
  write_new(tmp, json.dumps(asdict(status)), 0o666)
  os.replace(tmp, path)


def read_status(root: Path = WG_ROOT, now: float | None = None, path: Path = WG_STATUS, params=None) -> TunnelStatus:
  if not installed(root):
    return TunnelStatus(TunnelState.NOT_INSTALLED)
  if not enabled(params):
    return TunnelStatus(TunnelState.OFF, public_key=public_key(root))
  try:
    data = json.loads(read_small(path))
    status = TunnelStatus(**{**data, "state": TunnelState(data["state"])})
  except (OSError, ValueError, KeyError, TypeError):
    return TunnelStatus(TunnelState.CONNECTING, public_key=public_key(root))
  if ((wall_clock() if now is None else now) - status.updated) > STATUS_STALE_S:
    return TunnelStatus(TunnelState.ERROR, status.address, status.endpoint, status.handshake, status.public_key,
                        "wireguardd is not running")
  return status


def _age(seconds: float) -> str:
  if seconds < 60:
    return f"{seconds:.0f}s ago"
  if seconds < 3600:
    return f"{seconds / 60:.0f}m ago"
  return f"{seconds / 3600:.0f}h ago"


def describe(status: TunnelStatus, now: float | None = None) -> str:
  address = status.address.split("/", 1)[0]
  age = status.handshake_age(now)
  if status.state == TunnelState.CONNECTED:
    return " \u2022 ".join(p for p in ("connected", address, _age(age) if age is not None else "") if p)
  if status.state == TunnelState.STALE:
    return f"reconnecting \u2022 last {_age(age)}" if age is not None else "reconnecting"
  return {
    TunnelState.NOT_INSTALLED: "not installed",
    TunnelState.OFF: "off",
    TunnelState.UNCONFIGURED: status.error or "needs a hub",
    TunnelState.WAITING: "waiting for network",
    TunnelState.CONNECTING: "connecting",
    TunnelState.ERROR: status.error or "error",
  }[status.state]


def details(status: TunnelStatus) -> str:
  lines = []
  if status.endpoint:
    lines.append(f"Hub {status.endpoint}")
  if status.address:
    lines.append(f"Address {status.address}")
  if status.public_key:
    lines.append(f"Device key {status.public_key}")
  if status.error and status.state != TunnelState.ERROR:
    lines.append(status.error)
  return "\n".join(lines)


def describe_compact(status: TunnelStatus) -> str:
  if status.state == TunnelState.CONNECTED and status.address:
    return status.address.split("/", 1)[0]
  if status.state == TunnelState.STALE:
    return "reconnecting"
  return describe(status)
