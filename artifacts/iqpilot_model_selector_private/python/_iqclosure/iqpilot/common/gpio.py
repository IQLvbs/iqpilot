import os
import glob
from functools import cache

TLMM_PINCTRL = "3400000.pinctrl"

@cache
def tlmm_gpio_base() -> int:
  for path in sorted(glob.glob(f"/sys/bus/platform/devices/{TLMM_PINCTRL}/gpio/*/base")):
    try:
      with open(path) as f:
        return int(f.read().strip())
    except (OSError, ValueError):
      continue
  return 0

def gpio_attr_path(pin: int, attr: str) -> str:
  return f"/sys/class/gpio/gpio{tlmm_gpio_base() + pin}/{attr}"

def gpio_init(pin: int, output: bool) -> None:
  try:
    with open(gpio_attr_path(pin, "direction"), 'wb') as f:
      f.write(b"out" if output else b"in")
  except Exception as e:
    print(f"Failed to set gpio {pin} direction: {e}")

def gpio_set(pin: int, high: bool) -> None:
  try:
    with open(gpio_attr_path(pin, "value"), 'wb') as f:
      f.write(b"1" if high else b"0")
  except Exception as e:
    print(f"Failed to set gpio {pin} value: {e}")

def gpio_read(pin: int) -> bool | None:
  val = None
  try:
    with open(gpio_attr_path(pin, "value"), 'rb') as f:
      val = bool(int(f.read().strip()))
  except Exception as e:
    print(f"Failed to set gpio {pin} value: {e}")

  return val

@cache
def get_irq_action(irq: int) -> list[str]:
  try:
    with open(f"/sys/kernel/irq/{irq}/actions") as f:
      actions = f.read().strip().split(',')
      return actions
  except FileNotFoundError:
    return []

def get_irqs_for_action(action: str) -> list[str]:
  ret = []
  with open("/proc/interrupts") as f:
    for l in f.readlines():
      irq = l.split(':')[0].strip()
      if irq.isdigit() and action in get_irq_action(irq):
        ret.append(irq)
  return ret
