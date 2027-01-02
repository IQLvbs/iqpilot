"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import numpy as np

COLOR_CAL_PATHS = (
  "/data/misc/display/color_cal/color_cal",
  "/sys/devices/platform/soc/894000.i2c/i2c-2/2-0017/color_cal",
  "/persist/comma/color_cal",
)
_CAL_BYTES = 26
_SRGB_GAMMA = 2.2


def read_color_cal(paths=COLOR_CAL_PATHS) -> tuple[float, np.ndarray, np.ndarray] | None:
  for path in paths:
    try:
      with open(path, "rb") as f:
        raw = f.read(_CAL_BYTES)
    except OSError:
      continue
    if len(raw) < _CAL_BYTES:
      continue
    values = np.frombuffer(raw, dtype="<f2").astype(np.float64)
    gamma, ccm, gains = float(values[0]), values[1:10].reshape(3, 3), values[10:13]
    if not np.all(np.isfinite(values)) or not plausible(gamma, ccm, gains):
      continue
    return gamma, ccm, gains
  return None


def plausible(gamma: float, ccm: np.ndarray, gains: np.ndarray) -> bool:
  if not (0.7 <= gamma <= 1.6) or np.any(gains < 0.5) or np.any(gains > 5.0):
    return False
  return bool(np.all(np.abs(ccm.sum(axis=0) - 1.0) <= 0.05) and np.all(np.diag(ccm) >= 0.5))


def _ctm_fixed(value: float) -> int:
  magnitude = min(int(round(abs(value) * (1 << 32))), (1 << 63) - 1)
  return magnitude | ((1 << 63) if value < 0 else 0)


def color_pipeline(gamma: float, ccm: np.ndarray, gains: np.ndarray, lut_size: int) -> tuple[list[int], np.ndarray]:
  ctm = [_ctm_fixed(float(v)) for v in ccm.reshape(-1)]
  column = ccm.sum(axis=0)
  weight = (1.0 / gains) @ ccm
  z = np.linspace(0.0, 1.0, lut_size)[:, None]
  out = np.clip((np.clip(z / column, 0.0, 1.0) ** _SRGB_GAMMA * weight) ** (1.0 / (_SRGB_GAMMA * gamma)), 0.0, 1.0)
  lut = np.zeros((lut_size, 4), dtype=np.uint16)
  lut[:, :3] = np.rint(out * 0xFFFF).astype(np.uint16)
  return ctm, lut
