"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

TS_ROOT = Path(os.environ.get("IQ_TAILSCALE_ROOT", "/data/tailscale"))
TS_STATUS = Path(os.environ.get("IQ_TAILSCALE_STATUS", "/dev/shm/iq_tailscale.json"))
STATUS_STALE_S = 30.0

TS_VERSION = "1.104.7"
TS_ARCH = "arm64"
TS_SHA256 = "d6bed2720310b328b861f943d7b4016c5358a9bad60575eb51e8143b79068484"
TS_URL = f"https://pkgs.tailscale.com/stable/tailscale_{TS_VERSION}_{TS_ARCH}.tgz"
TS_BINARIES = ("tailscale", "tailscaled")

PARAM_ENABLED = "IQTailscaleEnabled"
PARAM_SSH = "IQTailscaleSSHOwner"
PARAM_ACTION = "IQTailscaleAction"

LOGIN_URL_RE = re.compile(r"https://[^\s\"']+")

wall_clock = time.time  # noqa: TID251


class Action(StrEnum):
  LOGIN = "login"
  LOGOUT = "logout"
  UNINSTALL = "uninstall"


class TailState(StrEnum):
  NOT_INSTALLED = "not_installed"
  INSTALLING = "installing"
  OFF = "off"
  STARTING = "starting"
  NEEDS_LOGIN = "needs_login"
  NEEDS_APPROVAL = "needs_approval"
  CONNECTED = "connected"
  ERROR = "error"


@dataclass(frozen=True)
class TailStatus:
  state: TailState
  auth_url: str = ""
  tailnet: str = ""
  hostname: str = ""
  dns_name: str = ""
  ips: tuple[str, ...] = ()
  ssh: bool = False
  version: str = ""
  error: str = ""
  updated: float = field(default_factory=lambda: wall_clock())

  @property
  def ipv4(self) -> str:
    return next((ip for ip in self.ips if ":" not in ip), self.ips[0] if self.ips else "")


@dataclass(frozen=True)
class BackendStatus:
  backend_state: str
  auth_url: str = ""
  tailnet: str = ""
  hostname: str = ""
  dns_name: str = ""
  ips: tuple[str, ...] = ()


def bin_dir(root: Path = TS_ROOT) -> Path:
  return root / "bin"


def state_dir(root: Path = TS_ROOT) -> Path:
  return root / "state"


def socket_path(root: Path = TS_ROOT) -> Path:
  return root / "tailscaled.sock"


def installed_version(root: Path = TS_ROOT) -> str:
  try:
    return (root / "VERSION").read_text().strip()
  except OSError:
    return ""


def installed(root: Path = TS_ROOT) -> bool:
  return installed_version(root) == TS_VERSION and all((bin_dir(root) / b).is_file() for b in TS_BINARIES)


def tarball_member(binary: str, version: str = TS_VERSION, arch: str = TS_ARCH) -> str:
  return f"tailscale_{version}_{arch}/{binary}"


def parse_login_url(text: str) -> str:
  for match in LOGIN_URL_RE.finditer(text or ""):
    url = match.group(0).rstrip(".,)")
    if "/a/" in url or "login" in url:
      return url
  return ""


def parse_backend_status(text: str) -> BackendStatus | None:
  try:
    data = json.loads(text)
  except (TypeError, ValueError):
    return None
  if not isinstance(data, dict) or not isinstance(data.get("BackendState"), str):
    return None
  me = data.get("Self") or {}
  tailnet = data.get("CurrentTailnet") or {}
  return BackendStatus(
    backend_state=data["BackendState"],
    auth_url=str(data.get("AuthURL") or ""),
    tailnet=str(tailnet.get("Name") or ""),
    hostname=str(me.get("HostName") or ""),
    dns_name=str(me.get("DNSName") or "").rstrip("."),
    ips=tuple(str(ip) for ip in (me.get("TailscaleIPs") or ())),
  )


def device_hostname(dongle_id: str | None) -> str:
  slug = re.sub(r"[^a-z0-9-]", "", (dongle_id or "").lower())[:16]
  return f"iqpilot-{slug}" if slug else "iqpilot"


def _default_params():
  from iqpilot.common.params import Params
  return Params()


def _get_bool(key: str, params=None) -> bool:
  try:
    return bool((params or _default_params()).get_bool(key))
  except Exception:
    return False


def _put_bool(key: str, on: bool, params=None) -> bool:
  try:
    (params or _default_params()).put_bool(key, bool(on))
  except Exception:
    return False
  return True


def enabled(params=None) -> bool:
  return _get_bool(PARAM_ENABLED, params)


def set_enabled(on: bool, params=None) -> bool:
  return _put_bool(PARAM_ENABLED, on, params)


def ssh_enabled(params=None) -> bool:
  return _get_bool(PARAM_SSH, params)


def set_ssh_enabled(on: bool, params=None) -> bool:
  return _put_bool(PARAM_SSH, on, params)


def request(action: Action, params=None) -> bool:
  try:
    (params or _default_params()).put(PARAM_ACTION, str(action))
  except Exception:
    return False
  return True


def pending_action(params=None) -> Action | None:
  try:
    raw = (params or _default_params()).get(PARAM_ACTION)
  except Exception:
    return None
  if isinstance(raw, bytes):
    raw = raw.decode(errors="ignore")
  try:
    return Action(raw) if raw else None
  except ValueError:
    return None


def take_action(params=None) -> Action | None:
  params = params or _default_params()
  action = pending_action(params)
  if action is not None:
    try:
      params.remove(PARAM_ACTION)
    except Exception:
      pass
  return action


def wanted(params=None) -> bool:
  return enabled(params) or pending_action(params) is not None


def write_status(status: TailStatus, path: Path = TS_STATUS) -> None:
  tmp = path.with_name(path.name + ".tmp")
  tmp.write_text(json.dumps(asdict(status)))
  os.replace(tmp, path)


def read_status(root: Path = TS_ROOT, now: float | None = None, path: Path = TS_STATUS, params=None) -> TailStatus:
  if not enabled(params):
    return TailStatus(TailState.OFF if installed(root) else TailState.NOT_INSTALLED)
  try:
    data = json.loads(path.read_text())
    known = {k: v for k, v in data.items() if k in TailStatus.__dataclass_fields__}
    status = TailStatus(**{**known, "state": TailState(data["state"]), "ips": tuple(data.get("ips") or ())})
  except (OSError, ValueError, KeyError, TypeError, AttributeError):
    return TailStatus(TailState.STARTING if installed(root) else TailState.INSTALLING)
  if ((wall_clock() if now is None else now) - status.updated) > STATUS_STALE_S:
    return TailStatus(TailState.ERROR, error="tailnetd is not running")
  return status


def describe(status: TailStatus) -> str:
  if status.state == TailState.CONNECTED:
    return " • ".join(p for p in ("connected", status.ipv4) if p)
  return {
    TailState.NOT_INSTALLED: "not installed",
    TailState.INSTALLING: "downloading",
    TailState.OFF: "off",
    TailState.STARTING: "starting",
    TailState.NEEDS_LOGIN: "sign in required",
    TailState.NEEDS_APPROVAL: "waiting for admin approval",
    TailState.ERROR: status.error or "error",
  }[status.state]


def describe_compact(status: TailStatus) -> str:
  if status.state == TailState.CONNECTED and status.ipv4:
    return status.ipv4
  return describe(status)


def details(status: TailStatus) -> str:
  lines = []
  if status.tailnet:
    lines.append(f"Tailnet {status.tailnet}")
  if status.dns_name or status.hostname:
    lines.append(f"Hostname {status.dns_name or status.hostname}")
  if status.ips:
    lines.append(f"Address {', '.join(status.ips)}")
  if status.version:
    lines.append(f"Tailscale {status.version}")
  return "\n".join(lines)
