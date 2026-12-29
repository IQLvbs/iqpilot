"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import numpy as np

GL_CAMERA_GAMMA = 1.0 / 1.28
CHROMA_GAIN_CAP = 1.5
CHROMA_GAIN_SHIFT = 6
# the msm DPU plane CSC is fixed BT.601 limited range with no per-plane gamma property, so the GL view's gamma is applied here
LUMA_BLACK = 16
LUMA_RANGE = 219


def _luma_levels() -> tuple[np.ndarray, np.ndarray]:
  y = np.arange(256, dtype=np.float64)
  x = (y - LUMA_BLACK) / LUMA_RANGE
  inside = (x >= 0.0) & (x <= 1.0)
  return y, np.where(inside, np.clip(x, 0.0, 1.0), np.nan)


def luma_table() -> np.ndarray:
  y, x = _luma_levels()
  toned = np.rint(LUMA_BLACK + LUMA_RANGE * np.power(np.nan_to_num(x), GL_CAMERA_GAMMA))
  return np.where(np.isnan(x), y, toned).astype(np.uint8)


def chroma_gain_table() -> np.ndarray:
  y = np.arange(256, dtype=np.float64)
  level = np.clip((y - LUMA_BLACK) / LUMA_RANGE, 1.0 / LUMA_RANGE, 1.0)
  slope = np.minimum(GL_CAMERA_GAMMA * np.power(level, GL_CAMERA_GAMMA - 1.0), CHROMA_GAIN_CAP)
  return np.rint(slope * (1 << CHROMA_GAIN_SHIFT)).astype(np.uint8)


LUMA_TABLE = np.ascontiguousarray(luma_table())
CHROMA_GAIN_TABLE = np.ascontiguousarray(chroma_gain_table())


def tone_nv12_reference(y: np.ndarray, uv: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
  h, w = y.shape
  blocks = y.astype(np.int32).reshape(h // 2, 2, w // 2, 2).sum(axis=(1, 3))
  gain = CHROMA_GAIN_TABLE[(blocks + 2) >> 2].astype(np.int32)
  pairs = uv.astype(np.int32).reshape(h // 2, w // 2, 2) - 128
  toned = 128 + ((pairs * gain[..., None] + (1 << (CHROMA_GAIN_SHIFT - 1))) >> CHROMA_GAIN_SHIFT)
  return LUMA_TABLE[y], np.clip(toned, 0, 255).astype(np.uint8).reshape(h // 2, w)
