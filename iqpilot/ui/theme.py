"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import time
import raylib_nb as rl

try:
  from iqpilot.common.params import Params
except ImportError:
  Params = None

REFRESH_INTERVAL = 2.0

DEFAULT_ACCENT_HEX = "#00FFF5"


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
  h = hex_str.strip().lstrip("#")
  if len(h) == 3:
    h = h[0] * 2 + h[1] * 2 + h[2] * 2
  if len(h) != 6:
    return (0x00, 0xFF, 0xF5)
  try:
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
  except ValueError:
    return (0x00, 0xFF, 0xF5)


class _NeonTheme:
  def __init__(self):
    self._params = Params() if Params else None
    self._last_refresh: float = 0.0
    self._hex: str = DEFAULT_ACCENT_HEX
    self._r, self._g, self._b = _hex_to_rgb(DEFAULT_ACCENT_HEX)
    self._refresh()

  def _refresh(self):
    self._last_refresh = time.monotonic()
    if self._params is None:
      return
    try:
      stored = self._params.get("UIAccentColor")
      if stored and isinstance(stored, str) and stored.strip():
        self._hex = stored.strip()
        self._r, self._g, self._b = _hex_to_rgb(self._hex)
    except Exception:
      pass

  def _maybe_refresh(self):
    if time.monotonic() - self._last_refresh >= REFRESH_INTERVAL:
      self._refresh()

  def glow(self, alpha: int = 255) -> rl.Color:
    self._maybe_refresh()
    return rl.Color(self._r, self._g, self._b, alpha)

  def glow_outer(self, alpha: int = 45) -> rl.Color:
    return self.glow(alpha)

  def _background(self, factor: float, minimum: int) -> rl.Color:
    self._maybe_refresh()
    return rl.Color(max(minimum, int(self._r * factor)),
                    max(minimum, int(self._g * factor)),
                    max(minimum, int(self._b * factor)), 255)

  def bg(self) -> rl.Color:
    return self._background(0.08, 0x0A)

  def bg_pressed(self) -> rl.Color:
    return self._background(0.13, 0x0D)

  @property
  def hex(self) -> str:
    self._maybe_refresh()
    return self._hex


NeonTheme = _NeonTheme()
