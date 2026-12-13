"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import sys
import types
import pytest
from pathlib import Path

from iqpilot.system.hardware import attestation
from iqpilot.system.hardware.attestation import (
  GenuineHardwareError,
  collect_signals,
  evaluate,
  emulation_detected,
  verify_panda_signature,
  enforce_genuine_hardware,
  attestation_enforced,
  read_panda_attestation,
)

GENUINE_SERIAL = "07d9f3b1"


class FakeParams:
  def __init__(self, enforced=False):
    self._d = {"HardwareAttestationEnforced": enforced}

  def get_bool(self, key):
    return bool(self._d.get(key, False))


def write(path: Path, text: str) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(text)


def genuine_root(tmp_path: Path, model="comma tici\x00", compatible="qcom,sdm845\x00comma,tici\x00",
                 cpuinfo="processor\t: 0\nFeatures\t: fp asimd\n", dmi=None,
                 agnos=True, tici=True, persist_key=True, sys_hypervisor_type=None) -> Path:
  write(tmp_path / "sys/firmware/devicetree/base/model", model)
  write(tmp_path / "sys/firmware/devicetree/base/compatible", compatible)
  write(tmp_path / "proc/cpuinfo", cpuinfo)
  if agnos:
    write(tmp_path / "AGNOS", "1")
  if tici:
    write(tmp_path / "TICI", "1")
  if persist_key:
    write(tmp_path / "persist/comma/id_rsa", "KEY")
    write(tmp_path / "persist/comma/id_rsa.pub", "PUB")
  for key, value in (dmi or {}).items():
    write(tmp_path / f"sys/class/dmi/id/{key}", value)
  if sys_hypervisor_type is not None:
    write(tmp_path / "sys/hypervisor/type", sys_hypervisor_type)
  return tmp_path


def run(root: Path, serial=GENUINE_SERIAL):
  return evaluate(collect_signals(root, serial))


def test_genuine_hardware_passes(tmp_path):
  assert run(genuine_root(tmp_path)).passed


def test_gate_does_not_depend_on_panda(tmp_path):
  assert run(genuine_root(tmp_path)).passed


def test_qemu_devicetree_fails(tmp_path):
  root = genuine_root(tmp_path, model="linux,dummy-virt\x00", compatible="linux,dummy-virt\x00")
  result = run(root)
  assert not result.passed
  assert result.definitely_emulated


def test_spoofed_dmi_fails_even_with_everything_else(tmp_path):
  root = genuine_root(tmp_path, dmi={"sys_vendor": "QEMU", "product_name": "Standard PC (Q35 + ICH9, 2009)"})
  result = run(root)
  assert not result.passed
  assert result.definitely_emulated


def test_cpuinfo_x86_hypervisor_flag_fails(tmp_path):
  root = genuine_root(tmp_path, cpuinfo="processor\t: 0\nflags\t\t: fpu vme hypervisor lm\n")
  result = run(root)
  assert not result.passed
  assert result.definitely_emulated


def test_cpuinfo_arm64_features_does_not_false_trip(tmp_path):
  root = genuine_root(tmp_path, cpuinfo="processor\t: 0\nFeatures\t: fp asimd aes hypervisor-ish\n")
  assert not run(root).definitely_emulated


def test_cpuinfo_stray_flags_without_token_does_not_trip(tmp_path):
  root = genuine_root(tmp_path, cpuinfo="processor\t: 0\nflags\t\t: fp asimd somehypervisorname\n")
  assert not run(root).definitely_emulated


def test_sys_hypervisor_known_vm_type_fails(tmp_path):
  for vm in ("kvm", "xen", "VMware", "Microsoft Hv"):
    result = run(genuine_root(tmp_path / vm, sys_hypervisor_type=vm))
    assert result.definitely_emulated, vm


def test_sys_hypervisor_gunyah_passes(tmp_path):
  # a genuine board under Qualcomm Gunyah/QHEE registers the node with a non-VM type
  result = run(genuine_root(tmp_path, sys_hypervisor_type="gunyah"))
  assert result.passed
  assert not result.definitely_emulated


def test_missing_qcom_compatible_fails(tmp_path):
  result = run(genuine_root(tmp_path, compatible="brcm,bcm2711\x00"))
  assert not result.passed
  assert any("Qualcomm" in f for f in result.failures)


def test_missing_fuse_serial_fails(tmp_path):
  result = run(genuine_root(tmp_path), serial="")
  assert not result.passed
  assert any("serial" in f for f in result.failures)


def test_agnos_and_tici_are_run_conditions_not_evaluate_failures(tmp_path):
  # version skew (/TICI present, /AGNOS absent) must not false-reject in evaluate;
  # /AGNOS gates whether enforce runs at all
  assert run(genuine_root(tmp_path / "a", agnos=False)).passed
  assert run(genuine_root(tmp_path / "b", tici=False)).passed


# --- brick-safety: genuine devices that legitimately lack soft signals must PASS ---

def test_fresh_flash_missing_persist_key_does_not_brick(tmp_path):
  assert run(genuine_root(tmp_path, persist_key=False)).passed


def test_unknown_qcom_board_does_not_brick(tmp_path):
  assert run(genuine_root(tmp_path, model="comma d1\x00", compatible="qcom,sm8550\x00")).passed


def test_faked_tici_marker_only_fails(tmp_path):
  root = genuine_root(tmp_path, model="linux,dummy-virt\x00", compatible="linux,dummy-virt\x00",
                      persist_key=False, agnos=False)
  result = run(root, serial="")
  assert not result.passed


@pytest.mark.parametrize("device", ["tici", "tizi", "mici"])
def test_all_genuine_device_types_pass(tmp_path, device):
  assert run(genuine_root(tmp_path, model=f"comma {device}\x00")).passed


# --- emulation_detected() helper (used by the recovery-service launch guard) ---

def test_emulation_detected_true_on_qemu_dmi(tmp_path):
  assert emulation_detected(genuine_root(tmp_path, dmi={"sys_vendor": "QEMU"}))


def test_emulation_detected_false_on_genuine(tmp_path):
  assert not emulation_detected(genuine_root(tmp_path))


def test_verify_panda_signature():
  assert verify_panda_signature(b"\x01" * 128, b"\x01" * 128)
  assert not verify_panda_signature(b"\x01" * 128, b"\x02" * 128)
  assert not verify_panda_signature(b"", b"")
  assert not verify_panda_signature(b"\x01" * 64, b"\x01" * 128)


def test_enforce_noop_when_flag_off(tmp_path):
  enforce_genuine_hardware(FakeParams(enforced=False), True, root=genuine_root(tmp_path))


def test_enforce_noop_on_pc(tmp_path):
  enforce_genuine_hardware(FakeParams(enforced=True), False, env={}, root=tmp_path)


def test_enforce_noop_when_no_agnos(tmp_path):
  # /TICI present but /AGNOS absent: gate must not run (no false-reject); a bad
  # serial would otherwise raise, so reaching the end proves the no-op
  enforce_genuine_hardware(FakeParams(enforced=True), True, env={}, root=genuine_root(tmp_path, agnos=False),
                           get_serial=lambda: "", retry_window=0.0)


def test_enforce_env_override(tmp_path):
  enforce_genuine_hardware(FakeParams(enforced=False), True, env={"IQ_HWGATE": "1"},
                           root=genuine_root(tmp_path), get_serial=lambda: GENUINE_SERIAL)


def test_enforce_passes_on_genuine(tmp_path):
  enforce_genuine_hardware(FakeParams(enforced=True), True, env={}, root=genuine_root(tmp_path),
                           get_serial=lambda: GENUINE_SERIAL)


def test_enforce_raises_on_emulation(tmp_path):
  root = genuine_root(tmp_path, dmi={"sys_vendor": "QEMU"})
  with pytest.raises(GenuineHardwareError):
    enforce_genuine_hardware(FakeParams(enforced=True), True, env={}, root=root,
                             get_serial=lambda: GENUINE_SERIAL, retry_window=0.0)


def test_enforce_fails_fast_on_emulation_without_retry(tmp_path):
  reads = []

  def serial():
    reads.append(1)
    return GENUINE_SERIAL

  root = genuine_root(tmp_path, model="linux,dummy-virt\x00", compatible="linux,dummy-virt\x00")
  with pytest.raises(GenuineHardwareError):
    enforce_genuine_hardware(FakeParams(enforced=True), True, env={}, root=root,
                             get_serial=serial, retry_window=100.0,
                             monotonic=lambda: 0.0, sleep=lambda s: None)
  assert len(reads) == 1


def test_enforce_rereads_serial_each_attempt(tmp_path):
  # a transient empty fused-serial read on the first attempts must not brick
  reads = iter(["", "", GENUINE_SERIAL])
  clock = {"t": 0.0}

  def tick():
    clock["t"] += 1.0
    return clock["t"]

  enforce_genuine_hardware(FakeParams(enforced=True), True, env={}, root=genuine_root(tmp_path),
                           get_serial=lambda: next(reads),
                           retry_window=100.0, retry_interval=0.0, monotonic=tick, sleep=lambda s: None)


def test_enforce_raises_when_serial_never_valid(tmp_path):
  clock = {"t": 0.0}

  def tick():
    clock["t"] += 10.0
    return clock["t"]

  with pytest.raises(GenuineHardwareError):
    enforce_genuine_hardware(FakeParams(enforced=True), True, env={}, root=genuine_root(tmp_path),
                             get_serial=lambda: "", retry_window=20.0, retry_interval=0.0,
                             monotonic=tick, sleep=lambda s: None)


def test_attestation_enforced_reads_param_and_env():
  assert attestation_enforced(FakeParams(enforced=True), env={})
  assert not attestation_enforced(FakeParams(enforced=False), env={})
  assert attestation_enforced(FakeParams(enforced=False), env={"IQ_HWGATE": "1"})


# --- read_panda_attestation is exercised against a fake USB layer (used by pandad) ---

EXPECTED_SIG = b"\x11" * 128
WRONG_SIG = b"\x22" * 128


class _FakeUSBError(Exception):
  pass


def _install_fake_panda(monkeypatch, *, serials, dfu_serials, bootstub=False, signature=EXPECTED_SIG, raise_on_open=None):
  usb1_mod = types.ModuleType("usb1")
  usb1_mod.USBErrorNoDevice = _FakeUSBError
  usb1_mod.USBErrorPipe = _FakeUSBError

  class FakeConfig:
    app_fn = "app.bin"

  class FakeMcu:
    config = FakeConfig()

  class FakePanda:
    USB_VIDS = attestation.PANDA_USB_VENDOR_IDS

    def __init__(self, serial):
      if raise_on_open is not None:
        raise raise_on_open
      self.bootstub = bootstub

    @classmethod
    def list(cls):
      return list(serials)

    @staticmethod
    def get_signature_from_firmware(fn):
      return EXPECTED_SIG

    def get_mcu_type(self):
      return FakeMcu()

    def get_signature(self):
      return signature

    def close(self):
      pass

  class FakePandaDFU:
    @staticmethod
    def list():
      return list(dfu_serials)

  panda_mod = types.ModuleType("panda")
  panda_mod.Panda = FakePanda
  panda_mod.PandaDFU = FakePandaDFU
  panda_mod.FW_PATH = "/tmp/fw"

  monkeypatch.setitem(sys.modules, "usb1", usb1_mod)
  monkeypatch.setitem(sys.modules, "panda", panda_mod)


def test_read_panda_no_device(monkeypatch):
  _install_fake_panda(monkeypatch, serials=[], dfu_serials=[])
  r = read_panda_attestation()
  assert not r.present and not r.signature_ok


def test_read_panda_dfu_is_present(monkeypatch):
  _install_fake_panda(monkeypatch, serials=[], dfu_serials=["dfu0"])
  r = read_panda_attestation()
  assert r.present and not r.signature_ok


def test_read_panda_bootstub_is_present(monkeypatch):
  _install_fake_panda(monkeypatch, serials=["s0"], dfu_serials=[], bootstub=True)
  r = read_panda_attestation()
  assert r.present and not r.signature_ok


def test_read_panda_good_firmware(monkeypatch):
  _install_fake_panda(monkeypatch, serials=["s0"], dfu_serials=[], bootstub=False, signature=EXPECTED_SIG)
  r = read_panda_attestation()
  assert r.present and r.signature_ok


def test_read_panda_post_ota_mismatch(monkeypatch):
  _install_fake_panda(monkeypatch, serials=["s0"], dfu_serials=[], bootstub=False, signature=WRONG_SIG)
  r = read_panda_attestation()
  assert r.present and not r.signature_ok


def test_read_panda_disconnect_mid_check_is_retryable(monkeypatch):
  _install_fake_panda(monkeypatch, serials=["s0"], dfu_serials=[], raise_on_open=_FakeUSBError("gone"))
  r = read_panda_attestation()
  assert not r.present and not r.signature_ok
