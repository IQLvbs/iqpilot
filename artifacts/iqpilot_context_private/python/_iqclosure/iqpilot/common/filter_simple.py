
import numpy as np


class FirstOrderFilter:
  def __init__(self, x0, rc, dt, initialized=True):
    self.x = x0
    self.dt = dt
    self.update_alpha(rc)
    self.initialized = initialized

  def update_alpha(self, rc):
    self.alpha = self.dt / (rc + self.dt)

  def update(self, x):
    if self.initialized:
      self.x = (1. - self.alpha) * self.x + self.alpha * x
    else:
      self.initialized = True
      self.x = x
    return self.x


class BounceFilter(FirstOrderFilter):
  def __init__(self, x0, rc, dt, initialized=True, bounce=2):
    self.velocity = FirstOrderFilter(0.0, 0.15, dt)
    self.bounce = bounce
    super().__init__(x0, rc, dt, initialized)

  def update(self, x):
    super().update(x)
    scale = self.dt / (1.0 / 60.0)
    self.velocity.x += (x - self.x) * self.bounce * scale * self.dt
    self.velocity.update(0.0)
    if abs(self.velocity.x) < 1e-5:
      self.velocity.x = 0.0
    self.x += self.velocity.x
    return self.x






def clip(x, lo, hi):
  if x != x or lo != lo or hi != hi:
    return np.float64('nan')
  value = lo if x < lo else x
  return np.float64(hi if value > hi else value)


def make_gradient(coordinates):
  coordinates = np.asarray(coordinates, dtype=float)
  spacing = np.diff(coordinates)
  before, after = spacing[:-1], spacing[1:]
  a = -after / (before * (before + after))
  b = (after - before) / (before * after)
  c = before / (after * (before + after))
  first, last = spacing[0], spacing[-1]

  def gradient(values):
    out = np.empty_like(values, dtype=float)
    out[1:-1] = a * values[:-2] + b * values[1:-1] + c * values[2:]
    out[0] = (values[1] - values[0]) / first
    out[-1] = (values[-1] - values[-2]) / last
    return out

  return gradient
