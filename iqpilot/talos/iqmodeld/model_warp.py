"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

from iqpilot.common.swaglog import cloudlog

MEOW_SELFTEST_MAX_MISMATCH = 1e-3


def FrameWarp(cam_w: int, cam_h: int, frame_skip: int):
  from iqpilot.talos.iqmodeld.meow_warp import MeowFrameWarp, selftest_mismatch
  warp = MeowFrameWarp(cam_w, cam_h, frame_skip)
  mismatch = selftest_mismatch(warp)
  if mismatch > MEOW_SELFTEST_MAX_MISMATCH:
    raise RuntimeError(f"meowgrad warp self-test differs from the reference on {mismatch:.2%} of pixels")
  cloudlog.warning(f"meowgrad warp up for {cam_w}x{cam_h} (self-test mismatch {mismatch:.6f})")
  return warp
