import numpy as np


def set_speed_brake(over, last, dt=0.02):
  """Slows down to a lower set speed. Only when nothing but the set speed asks for the brake: no car ahead, no stop, no bend.
  over: speed above the set speed, last: the request before this one"""
  want = -float(np.interp(over, [0., 1.4, 4.5], [0., 1.0, 1.4]))
  return max(want, min(last, 0.) - 1.2 * dt)
