"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

EASE_LINEAR = 0
EASE_IN_OUT_CUBIC = 1
EASE_OUT_CUBIC = 2

PARALLAX = 0.28
MAX_DIM = 0.5
SHADOW_W = 32


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
  return max(lo, min(hi, x))


def lerp(a: float, b: float, t: float) -> float:
  return a + (b - a) * t


def ease_emphasized(x: float) -> float:
  x = clamp(x)
  if x < 0.5:
    return 4.0 * x * x * x
  return 1.0 - pow(-2.0 * x + 2.0, 3.0) / 2.0


def ease_out_cubic(x: float) -> float:
  return 1.0 - pow(1.0 - clamp(x), 3.0)


def dim_amount(covered: float, delay: float) -> float:
  return clamp((covered - delay) / (1.0 - delay)) * MAX_DIM


def slide_geometry(pushing: bool, e: float, w: float, dim_delay: float) -> tuple[float, float, int]:
  if pushing:
    top_x = lerp(w, 0.0, e)
    back_x = lerp(0.0, -w * PARALLAX, e)
    dim = dim_amount(e, dim_delay) if dim_delay else lerp(0.0, MAX_DIM, e)
  else:
    top_x = lerp(0.0, w, e)
    back_x = lerp(-w * PARALLAX, 0.0, e)
    dim = dim_amount(1.0 - e, dim_delay) if dim_delay else lerp(MAX_DIM, 0.0, e)
  return top_x, back_x, int(dim * 255)


def slide_specs(pushing: bool, w: float, h: float, dim_delay: float) -> dict:
  if pushing:
    top = ((w - SHADOW_W, 0.0, w + SHADOW_W, h), (-SHADOW_W, 0.0, w + SHADOW_W, h))
    back = ((0.0, 0.0, w, h), (-w * PARALLAX, 0.0, w, h))
    alpha = (1.0, 1.0 - MAX_DIM, dim_delay, 1.0)
  else:
    top = ((-SHADOW_W, 0.0, w + SHADOW_W, h), (w - SHADOW_W, 0.0, w + SHADOW_W, h))
    back = ((-w * PARALLAX, 0.0, w, h), (0.0, 0.0, w, h))
    alpha = (1.0 - MAX_DIM, 1.0, 0.0, 1.0 - dim_delay)
  return {"top": top, "back": back, "alpha": alpha}


class PlaneSlide:
  BACK = 0
  TOP = 1

  def __init__(self, layers, pushing: bool, width: float, height: float, duration: float,
               dim_delay: float, dim_floor8: int):
    self._layers = layers
    self._specs = slide_specs(pushing, width, height, dim_delay)
    self._duration = duration
    self._dim_floor8 = dim_floor8
    self._generation = layers.generation
    self.started = False

  def begin(self, back_surface, top_surface) -> bool:
    layers = self._layers
    if not layers.usable(needs_alpha=True):
      return False
    if not layers.stage(self.BACK, back_surface) or not layers.stage(self.TOP, top_surface, pad=SHADOW_W, shadow=True):
      return False
    back_from, back_to = self._specs["back"]
    top_from, top_to = self._specs["top"]
    layers.animate(self.BACK, back_from, back_to, self._duration, EASE_IN_OUT_CUBIC, self._specs["alpha"],
                   self._dim_floor8)
    layers.animate(self.TOP, top_from, top_to, self._duration, EASE_IN_OUT_CUBIC)
    layers.show(self.BACK, self.TOP)
    self._generation = layers.generation
    self.started = True
    return True

  def finished(self) -> bool:
    layers = self._layers
    if not layers.usable() or layers.generation != self._generation:
      return True
    return layers.done(self.BACK) and layers.done(self.TOP)

  def release(self) -> None:
    self._layers.hide_all()


class PlaneDrag:
  BACK = 0
  FRONT = 1

  def __init__(self, layers, width: float, height: float):
    self._layers = layers
    self._w = width
    self._h = height
    self._generation = layers.generation
    self.settling = False

  def begin(self, back_surface, front_surface, dx: float) -> bool:
    layers = self._layers
    if not layers.usable():
      return False
    if not layers.stage(self.BACK, back_surface) or not layers.stage(self.FRONT, front_surface):
      return False
    self.move(dx)
    layers.show(self.BACK, self.FRONT)
    self._generation = layers.generation
    return True

  def alive(self) -> bool:
    return self._layers.usable() and self._layers.generation == self._generation

  def move(self, dx: float) -> None:
    self._layers.place(self.BACK, dx - self._w, 0.0, self._w, self._h)
    self._layers.place(self.FRONT, dx, 0.0, self._w, self._h)

  def settle(self, dx_from: float, dx_to: float, duration: float) -> None:
    self.settling = True
    layers = self._layers
    layers.animate(self.BACK, (dx_from - self._w, 0.0, self._w, self._h), (dx_to - self._w, 0.0, self._w, self._h),
                   duration, EASE_OUT_CUBIC)
    layers.animate(self.FRONT, (dx_from, 0.0, self._w, self._h), (dx_to, 0.0, self._w, self._h), duration,
                   EASE_OUT_CUBIC)

  def finished(self) -> bool:
    if not self.alive():
      return True
    return self.settling and self._layers.done(self.BACK) and self._layers.done(self.FRONT)

  def release(self) -> None:
    self._layers.hide_all()
