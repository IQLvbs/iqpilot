import numpy as np


def calm(request, steady):
  """Near the set speed and on a free road a small request goes out up to 0.1 smaller, both ways. steady: 0 to 1, built up over 1 s"""
  if abs(request) >= 0.4:
    return request
  return request - float(np.copysign(min(0.9 * abs(request), 0.1 * steady), request))
