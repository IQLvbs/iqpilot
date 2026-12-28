"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from iqpilot.common.swaglog import cloudlog

ENFORCE_PARAM = "HardwareAttestationEnforced"
ENFORCE_ENV = "IQ_HWGATE"

GENUINE_DEVICE_TYPES = ("tici", "tizi", "mici")

PANDA_USB_VENDOR_IDS = (0xbbaa, 0x3801, 0xbaba)

EMULATION_VENDOR_MARKERS = ("qemu", "bochs", "seabios", "virtualbox", "vmware", "kvm", "virtual machine", "innotek")

# Known-VM /sys/hypervisor/type values. A genuine board under Qualcomm Gunyah/QHEE
# can register that node with a non-VM type, so match the type string, not existence.
EMULATION_HYPERVISOR_TYPES = ("xen", "kvm", "vmware", "hyperv", "microsoft", "bhyve", "uml", "qemu", "parallels", "vbox", "virtualbox")

DMI_FIELDS = ("sys_vendor", "product_name", "product_version", "board_vendor", "board_name", "bios_vendor")

DEFAULT_RETRY_WINDOW = 45.0
DEFAULT_RETRY_INTERVAL = 2.0

_SERIAL_RE = re.compile(r"^[0-9a-zA-Z]{6,}$")


class GenuineHardwareError(Exception):
  pass


@dataclass
class PandaAttestation:
  present: bool = False
  signature_ok: bool = False
  detail: str = ""


@dataclass
class HardwareSignals:
  model: str = ""
  compatible: str = ""
  serial: str = ""
  agnos: bool = False
  tici: bool = False
  persist_key: bool = False
  dmi: dict[str, str] = field(default_factory=dict)
  cpu_hypervisor: bool = False
  sys_hypervisor_type: str = ""


@dataclass
class AttestationResult:
  passed: bool
  failures: list[str] = field(default_factory=list)
  emulation_markers: list[str] = field(default_factory=list)

  @property
  def definitely_emulated(self) -> bool:
    return len(self.emulation_markers) > 0


def _read_text(root: Path, relpath: str) -> str:
  try:
    return (root / relpath).read_text(errors="ignore")
  except Exception:
    return ""


def board_is_genuine(model: str) -> bool:
  model = model.strip("\x00").strip()
  if not model.startswith("comma "):
    return False
  return model.split("comma ")[-1].strip() in GENUINE_DEVICE_TYPES


def compatible_has_qcom(compatible: str) -> bool:
  return "qcom" in compatible.replace("\x00", ",").lower()


def serial_is_plausible(serial: str) -> bool:
  return _SERIAL_RE.fullmatch(serial.strip()) is not None


def find_emulation_markers(signals: HardwareSignals) -> list[str]:
  markers: list[str] = []
  text = (signals.model + " " + signals.compatible).replace("\x00", " ").lower()
  if "dummy-virt" in text or "qemu" in text:
    markers.append(f"devicetree advertises virtualization: {text.strip()!r}")
  for key, value in signals.dmi.items():
    low = value.lower()
    for marker in EMULATION_VENDOR_MARKERS:
      if marker in low:
        markers.append(f"dmi {key} reports {value!r}")
        break
  if signals.cpu_hypervisor:
    markers.append("cpuinfo flags field exposes the hypervisor token")
  htype = signals.sys_hypervisor_type.strip().lower()
  if htype and any(t in htype for t in EMULATION_HYPERVISOR_TYPES):
    markers.append(f"/sys/hypervisor/type reports {signals.sys_hypervisor_type.strip()!r}")
  return markers


def _cpuinfo_has_hypervisor(cpuinfo: str) -> bool:
  for line in cpuinfo.splitlines():
    name, sep, rest = line.partition(":")
    if sep and name.strip().lower() == "flags" and "hypervisor" in rest.split():
      return True
  return False


def collect_signals(root: Path, serial: str = "") -> HardwareSignals:
  model = _read_text(root, "sys/firmware/devicetree/base/model")
  compatible = _read_text(root, "sys/firmware/devicetree/base/compatible")
  cpuinfo = _read_text(root, "proc/cpuinfo")
  dmi = {}
  for fieldname in DMI_FIELDS:
    value = _read_text(root, f"sys/class/dmi/id/{fieldname}").strip()
    if value:
      dmi[fieldname] = value
  return HardwareSignals(
    model=model,
    compatible=compatible,
    serial=serial,
    agnos=(root / "AGNOS").exists(),
    tici=(root / "TICI").exists(),
    persist_key=_persist_key_present(root),
    dmi=dmi,
    cpu_hypervisor=_cpuinfo_has_hypervisor(cpuinfo),
    sys_hypervisor_type=_read_text(root, "sys/hypervisor/type").strip(),
  )


def _persist_key_present(root: Path) -> bool:
  for key in ("id_rsa", "id_ecdsa"):
    priv = root / "persist" / "comma" / key
    if priv.is_file() and (root / "persist" / "comma" / f"{key}.pub").is_file():
      return True
  return False


def evaluate(signals: HardwareSignals) -> AttestationResult:
  failures: list[str] = []
  markers = find_emulation_markers(signals)

  if not compatible_has_qcom(signals.compatible):
    failures.append("devicetree compatible does not advertise a Qualcomm SoC")
  if not serial_is_plausible(signals.serial):
    failures.append(f"implausible SoC serial {signals.serial!r}")

  passed = not failures and not markers
  return AttestationResult(passed=passed, failures=failures, emulation_markers=markers)


def emulation_detected(root: Path = Path("/")) -> list[str]:
  return find_emulation_markers(collect_signals(root))


def read_panda_attestation() -> PandaAttestation:
  try:
    import usb1
    from panda import Panda, PandaDFU, FW_PATH
  except Exception as e:
    return PandaAttestation(present=False, signature_ok=False, detail=f"panda library unavailable: {e}")

  try:
    serials = Panda.list()
    dfu_serials = PandaDFU.list()
  except Exception as e:
    return PandaAttestation(present=False, signature_ok=False, detail=f"panda enumeration failed: {e}")
  if not serials and not dfu_serials:
    return PandaAttestation(present=False, signature_ok=False, detail="no panda enumerated")
  if not serials:
    return PandaAttestation(present=True, signature_ok=False, detail="panda in DFU, awaiting flash")

  panda = None
  try:
    panda = Panda(serials[0])
    if panda.bootstub:
      return PandaAttestation(present=True, signature_ok=False, detail="panda in bootstub, awaiting flash")
    expected = Panda.get_signature_from_firmware(os.path.join(FW_PATH, panda.get_mcu_type().config.app_fn))
    actual = panda.get_signature()
    ok = len(expected) > 0 and verify_panda_signature(actual, expected)
    return PandaAttestation(present=True, signature_ok=ok, detail="" if ok else "running firmware is not genuine-signed")
  except (usb1.USBErrorNoDevice, usb1.USBErrorPipe) as e:
    return PandaAttestation(present=False, signature_ok=False, detail=f"panda disconnected mid-check: {e}")
  except Exception as e:
    return PandaAttestation(present=True, signature_ok=False, detail=f"panda signature read failed: {e}")
  finally:
    if panda is not None:
      try:
        panda.close()
      except Exception:
        pass


def verify_panda_signature(actual: bytes, expected: bytes) -> bool:
  if not actual or not expected or len(actual) != len(expected):
    return False
  diff = 0
  for a, b in zip(actual, expected, strict=False):
    diff |= a ^ b
  return diff == 0


def attestation_enforced(params, env=None) -> bool:
  env = os.environ if env is None else env
  if env.get(ENFORCE_ENV) == "1":
    return True
  try:
    return bool(params.get_bool(ENFORCE_PARAM))
  except Exception:
    return False


def enforce_genuine_hardware(params, is_tici: bool, *, env=None, root: Path = Path("/"),
                             get_serial=None,
                             retry_window: float = DEFAULT_RETRY_WINDOW,
                             retry_interval: float = DEFAULT_RETRY_INTERVAL,
                             monotonic=time.monotonic, sleep=time.sleep) -> None:
  env = os.environ if env is None else env
  if not attestation_enforced(params, env):
    cloudlog.info("hardware attestation not enforced, skipping gate")
    return
  if not is_tici:
    cloudlog.info("hardware attestation skipped on non-tici host")
    return
  if not (root / "AGNOS").exists():
    cloudlog.info("hardware attestation skipped: no /AGNOS")
    return

  deadline = monotonic() + retry_window
  attempt = 0
  last_result: AttestationResult | None = None
  while True:
    attempt += 1
    serial = ""
    if get_serial is not None:
      try:
        serial = get_serial() or ""
      except Exception:
        cloudlog.exception("hardware attestation could not read serial")
    signals = collect_signals(root, serial)
    result = evaluate(signals)
    last_result = result
    cloudlog.event("hwgate.attestation",
                   attempt=attempt,
                   passed=result.passed,
                   failures=result.failures,
                   emulation_markers=result.emulation_markers,
                   board_allowlisted=board_is_genuine(signals.model))
    if result.passed:
      cloudlog.warning(f"hardware attestation passed on attempt {attempt}")
      return
    if result.definitely_emulated:
      break
    if monotonic() >= deadline:
      break
    sleep(retry_interval)

  reasons = (last_result.emulation_markers or []) + (last_result.failures if last_result else [])
  message = "hardware attestation failed; refusing to start: " + "; ".join(reasons)
  cloudlog.error(message)
  raise GenuineHardwareError(message)
