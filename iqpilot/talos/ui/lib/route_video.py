from __future__ import annotations

from dataclasses import dataclass

import numpy as np

HW_NV12 = "hw_nv12"
HW_RGB = "hw_rgb"
SW_RGB = "sw_rgb"


def decoder_mode(sources: list[str], hwdec: str | None, plane_available: bool, dims: tuple[int, int] | None,
                 camera: str = "road") -> str:
  if not hwdec:
    return SW_RGB
  if camera == "driver":
    return HW_RGB
  if plane_available and dims is not None and dims[0] % 2 == 0 and dims[1] % 2 == 0:
    return HW_NV12
  return HW_RGB


def frame_bytes(mode: str, width: int, height: int) -> int:
  if mode == HW_NV12:
    return width * height * 3 // 2
  return width * height * 3


@dataclass
class Nv12Frame:
  data: np.ndarray
  width: int
  height: int

  @property
  def stride(self) -> int:
    return self.width

  @property
  def uv_offset(self) -> int:
    return self.width * self.height


def new_frame(mode: str, width: int, height: int):
  if mode == HW_NV12:
    return Nv12Frame(np.empty(frame_bytes(mode, width, height), dtype=np.uint8), width, height)
  return np.empty((height, width, 3), dtype=np.uint8)


def frame_buffer(frame) -> np.ndarray:
  return frame.data if isinstance(frame, Nv12Frame) else frame


def cover_dst(rect_x: float, rect_y: float, rect_w: float, rect_h: float, width: int, height: int) -> tuple[float, float, float, float]:
  scale = max(rect_w / width, rect_h / height)
  w, h = width * scale, height * scale
  return rect_x + (rect_w - w) / 2, rect_y + (rect_h - h) / 2, w, h


def advance_progress(progress: float, dt: float, speed: float, duration: float,
                     last_decoded: int, total_frames: int, lead_frames: int = 12) -> float:
  progress = min(1.0, progress + max(0.0, dt) * speed / max(1.0, duration))
  if last_decoded >= 0:
    progress = min(progress, (last_decoded + lead_frames * max(1.0, speed)) / max(1, total_frames))
  return progress


def frame_index(progress: float, total_frames: int) -> int:
  return int(round(progress * max(0, total_frames - 1)))


def pick_frame(buffered: list[int], target: int) -> int | None:
  if not buffered:
    return None
  earlier = [k for k in buffered if k <= target]
  return max(earlier) if earlier else min(buffered)
