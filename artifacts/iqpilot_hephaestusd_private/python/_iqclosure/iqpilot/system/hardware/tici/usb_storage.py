import os
import subprocess

from iqpilot.common.params import Params

SCRIPT_NAME = "set_usb_storage.sh"


def _script_path() -> str:
  sibling = os.path.join(os.path.dirname(os.path.abspath(__file__)), SCRIPT_NAME)
  if os.path.isfile(sibling):
    return sibling
  return os.path.join(os.environ.get("BASEDIR", "/data/iqpilot"), "iqpilot", "system", "hardware", "tici", SCRIPT_NAME)


SCRIPT_PATH = _script_path()


def apply_usb_storage_state(state: bool):
  Params().put_bool("UsbStorageEnabled", state)


def ensure_ncm_gadget() -> bool:
  return os.path.isdir("/sys/class/net/usb0")


INPUT_SUSPEND = "/sys/class/power_supply/battery/input_suspend"
EMAC_USB_HELPER = "/usr/libexec/iqos/iq-emac-usb"


def emac_usb_helper_available() -> bool:
  return os.access(EMAC_USB_HELPER, os.X_OK)


EMAC_USB_HELPER_ARGV = {
  "up": ["sudo", "-n", EMAC_USB_HELPER, "up"],
  "bind": ["sudo", "-n", EMAC_USB_HELPER, "bind"],
  "compact": ["sudo", "-n", EMAC_USB_HELPER, "compact"],
  "suspend-input": ["sudo", "-n", EMAC_USB_HELPER, "suspend-input"],
  "down": ["sudo", "-n", EMAC_USB_HELPER, "down"],
}


def run_emac_usb_helper(verb: str, timeout: float = 30.0) -> int:
  argv = EMAC_USB_HELPER_ARGV.get(verb)
  if argv is None:
    return -1
  try:
    return subprocess.run(argv, timeout=timeout, check=False, capture_output=True).returncode
  except (OSError, subprocess.SubprocessError):
    return -1


def prepare_emac_usb() -> bool:
  if not emac_usb_helper_available():
    return suspend_usb_input(True)
  return run_emac_usb_helper("up") == 0


def suspend_usb_input(suspend: bool = True) -> bool:
  if emac_usb_helper_available():
    return run_emac_usb_helper("suspend-input" if suspend else "down") == 0
  if not os.path.exists(INPUT_SUSPEND):
    return False
  try:
    with open(INPUT_SUSPEND) as f:
      if f.read().strip() == ("1" if suspend else "0"):
        return True
  except OSError:
    pass
  try:
    with open(INPUT_SUSPEND, "w") as f:
      f.write(f"{int(suspend)}\n")
  except OSError:
    return False
  return True
