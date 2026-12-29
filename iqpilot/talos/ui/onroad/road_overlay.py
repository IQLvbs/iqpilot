"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import ctypes
import time
from concurrent.futures import ThreadPoolExecutor

from iqpilot.common.realtime import place_worker
from iqpilot.system.ui.soft.canvas import float_ptr


class RoadOverlay:

  def __init__(self, plane):
    self._plane = plane
    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="road_overlay", initializer=place_worker)
    self._job = None
    self.key = None
    self._drawn_rows: tuple[int, int] | None = None

  def update(self, key, polys, clip_logical) -> None:
    if key == self.key:
      return
    if self._job is not None and not self._job.done():
      return
    self.key = key
    self._job = self._pool.submit(self._draw, polys, clip_logical)

  def _draw(self, polys, clip_logical) -> None:
    cv = self._plane.canvas
    cv.reset_clip()
    if self._drawn_rows is not None:
      cv.clear_rect_px(0, self._drawn_rows[0], cv._pw, self._drawn_rows[1])
    x, y, w, h = cv._rect(*clip_logical)
    cv.intersect_clip((int(x), int(y), int(x + w), int(y + h)))
    cv.reset_damage()
    for out, n, stops, fills, g in polys:
      cv.draw_triangle_strip_xy(float_ptr(out), n, stops, fills, g)
    cv.reset_clip()
    d = cv.damage()
    rows = (d[1], d[3]) if d is not None else None
    publish = rows
    if self._drawn_rows is not None:
      publish = (min(self._drawn_rows[0], rows[0]), max(self._drawn_rows[1], rows[1])) if rows else self._drawn_rows
    self._drawn_rows = rows
    for _ in range(40):
      if self._plane.publish(publish):
        return
      time.sleep(0.002)
    self.key = None

  def hide(self) -> None:
    self._plane.hide()
    self.key = None


class NativeRoadOverlay:

  def __init__(self, plane, draw, forget):
    self._plane = plane
    self._draw_ops = draw
    self._forget = forget
    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="road_overlay", initializer=place_worker)
    self._job = None

  def busy(self) -> bool:
    return self._job is not None and not self._job.done()

  def submit(self, ov, ops: bytes, clip) -> None:
    self._job = self._pool.submit(self._draw, ov, ops, clip)

  def _draw(self, ov, ops: bytes, clip) -> None:
    cv = self._plane.canvas
    rows = (ctypes.c_int * 2)()
    published = self._draw_ops(ov, ctypes.byref(cv._s), cv.rot, cv._pw, ops, len(ops), clip, rows)
    if published < 0:
      self._forget(ov)
      return
    publish = (rows[0], rows[1]) if published else None
    for _ in range(40):
      if self._plane.publish(publish):
        return
      time.sleep(0.002)
    self._forget(ov)

  def hide(self) -> None:
    self._plane.hide()
