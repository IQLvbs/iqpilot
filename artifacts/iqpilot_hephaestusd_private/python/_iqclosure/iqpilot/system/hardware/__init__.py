import os
import sys
import threading
from typing import cast

TICI = os.path.isfile('/TICI')
AGNOS = os.path.isfile('/AGNOS')
PC = not TICI

_lazy_lock = threading.RLock()


def _build(name: str):
  if name == "HardwareBase":
    from iqpilot.system.hardware.base import HardwareBase
    return HardwareBase
  if name == "Tici":
    from iqpilot.system.hardware.tici.hardware import Tici
    return Tici
  if name == "Pc":
    from iqpilot.system.hardware.pc.hardware import Pc
    return Pc
  if name == "HARDWARE":
    return cast(__getattr__("HardwareBase"), __getattr__("Tici")() if TICI else __getattr__("Pc")())
  if name == "EGL_DMA_BUF_SUPPORTED":
    return TICI and __getattr__("HARDWARE").get_device_type() in ("tici", "tizi")
  raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __getattr__(name: str):
  if name not in ("HardwareBase", "Tici", "Pc", "HARDWARE", "EGL_DMA_BUF_SUPPORTED"):
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
  with _lazy_lock:
    if name not in globals():
      globals()[name] = _build(name)
    return globals()[name]


def _cpu_rasterizer_active() -> bool:
  m = sys.modules.get("raylib_nb")
  return m is not None and getattr(m, "__name__", "").endswith("rl_compat")


def egl_dma_buf_usable() -> bool:
  return __getattr__("EGL_DMA_BUF_SUPPORTED") and not _cpu_rasterizer_active()
