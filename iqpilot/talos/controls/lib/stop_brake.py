import numpy as np


def stop_brake(v, way):
  """Brakes to the spot where the driving model plans to stand: lightly at first, then firmer, and 10 % early at the end.
  way: m to that spot, the middle of the last 11 plans. Starts at 27 mph, or earlier when 1.0 to 1.2 is needed"""
  need = v * v / (2. * max(way, 0.3))
  share = max(np.interp(v, [6., 14.], [1.0, 0.85]), np.interp(need, [1.3, 1.7], [0.85, 1.0]))  # no light start when it is late
  return -float(min(np.interp(v, [4., 8.], [1.1 * need, share * need]), 2.2))
