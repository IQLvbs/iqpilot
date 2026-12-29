"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import ctypes

import numpy as np

from iqpilot.system.ui.soft.app import EASE_IN_OUT_CUBIC, bind_layers

LAYER_COUNT = 2
LAYER_PAD = 64
SHADOW_ALPHA = 120


def shadow_alphas(width: int, peak: int = SHADOW_ALPHA) -> list[int]:
  return [int(peak * ((i + 0.5) / width) + 0.5) for i in range(width)]


class PlaneLayers:

  def __init__(self, ui, native, bufs, has_alpha: bool):
    self._ui = ui
    self._native = native
    self._bufs = bufs
    self.has_alpha = has_alpha
    self.count = len(bufs)
    self.panel_w = ui.d.width
    self.panel_h = ui.d.height
    self.rot = bool(ui.rot)
    self.ui_w = self.panel_h if self.rot else self.panel_w
    self.ui_h = self.panel_w if self.rot else self.panel_h
    self.staged_copies = 0
    self.generation = 0

  @classmethod
  def create(cls, ui) -> PlaneLayers | None:
    native = getattr(ui, "_native", None)
    lib = ui._lib
    if native is None or not hasattr(lib, "iq_layers_setup") or not bind_layers(lib):
      return None
    found = lib.iq_layers_setup(ctypes.byref(ui.d), LAYER_COUNT)
    if found < LAYER_COUNT:
      return None
    from iqpilot.system.ui.soft.app import _DumbBuffer
    bufs = []
    for _ in range(LAYER_COUNT):
      pair = []
      for _ in range(2):
        b = _DumbBuffer()
        if lib.iq_dumb_create(ui.d.fd, ctypes.byref(b), ui.d.width, ui.d.height + LAYER_PAD) != 0:
          return None
        pair.append(b)
      bufs.append(pair)
    fbs = [b.fb_id for pair in bufs for b in pair]
    has_alpha = bool(lib.iq_layers_has_alpha())
    if not native.layers_bind(fbs, ui.d.width, ui.d.height, bool(ui.rot), has_alpha):
      return None
    native.set_period(int(1e9 / ui.d.refresh) if 30 <= ui.d.refresh <= 240 else 16_666_667)
    return cls(ui, native, bufs, has_alpha)

  def usable(self, needs_alpha: bool = False) -> bool:
    ui = self._ui
    if self._native is None or not self._native.layers_ok():
      return False
    if needs_alpha and not self.has_alpha:
      return False
    if getattr(ui, "camera_live", False):
      return False
    overlay = getattr(ui, "overlay", None)
    return not (overlay is not None and getattr(overlay, "_visible", False))

  def covers(self, rect) -> bool:
    return (rect.x == 0 and rect.y == 0 and int(rect.width) == self.ui_w and int(rect.height) == self.ui_h)

  def now_ns(self) -> int:
    return self._native.now_ns()

  def stage(self, layer: int, source, pad: int = 0, shadow: bool = False) -> bool:
    idx = self._native.layer_claim(layer)
    if idx < 0:
      return False
    tex = source.texture
    bw = getattr(tex, "buf_width", tex.width)
    bh = getattr(tex, "buf_height", tex.height)
    dst_buf = self._bufs[layer][idx]
    arr = np.ctypeslib.as_array((ctypes.c_uint8 * (dst_buf.pitch * dst_buf.height)).from_address(dst_buf.pixels))
    dst = arr.reshape(dst_buf.height, dst_buf.pitch)
    src = np.ctypeslib.as_array(tex._buf).reshape(bh, bw * 4)
    if self.rot:
      content_w, content_h = bh + pad, bw
      dst[pad:pad + bh, :bw * 4] = src
      if pad:
        dst[:pad, :bw * 4] = 0
        if shadow:
          for i, a in enumerate(shadow_alphas(pad)):
            dst[i, 3:bw * 4:4] = a
    else:
      content_w, content_h = bw + pad, bh
      dst[:bh, pad * 4:(pad + bw) * 4] = src
      if pad:
        dst[:bh, :pad * 4] = 0
        if shadow:
          for i, a in enumerate(shadow_alphas(pad)):
            dst[:bh, i * 4 + 3] = a
    self._native.layer_ready(layer, idx, content_w, content_h)
    self.staged_copies += 1
    return True

  def place(self, layer: int, x: float, y: float, w: float, h: float, alpha: float = 1.0) -> None:
    self._native.layer_set(layer, (x, y, w, h), alpha)

  def animate(self, layer: int, from_rect: tuple, to_rect: tuple, duration_s: float,
              easing: int = EASE_IN_OUT_CUBIC, alpha: tuple = (1.0, 1.0, 0.0, 1.0), dim_floor8: int = 0) -> None:
    self._native.layer_animate(layer, from_rect, to_rect, int(duration_s * 1e9), easing, alpha, dim_floor8)

  def show(self, *layers: int) -> None:
    for i in range(self.count):
      self._native.layer_visible(i, i in layers)

  def hide_all(self) -> None:
    for i in range(self.count):
      self._native.layer_visible(i, False)

  def done(self, layer: int) -> bool:
    return bool(self._native.layer_state(layer).done)

  def state(self, layer: int):
    return self._native.layer_state(layer)

  def flush(self) -> None:
    self._native.layers_flush()

  def rebind(self) -> bool:
    fresh = PlaneLayers.create(self._ui)
    if fresh is None:
      return False
    generation = self.generation + 1
    self.__dict__.update(fresh.__dict__)
    self.generation = generation
    return True
