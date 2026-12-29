"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""

from iqpilot.cereal import car
from iqpilot.common.params import Params

_ENABLE_KEY = "IQLiveSteerDelay"
_FIXED_KEY = "IQSoftwareSteerDelay"
_CACHE_KEY = "IQSteerDelayCache"
_LAG_MIN, _LAG_MAX = 0.15, 0.65
_SOFTWARE_MIN, _SOFTWARE_MAX = 0.05, 0.5
# widest actuator delay any car sets: iqdbc/car/gm/interface.py:215
_WIDEST_ACTUATOR_DELAY = 0.5


def _stored_delay_within(params, key, low, high):
  value = float(params.get(key, return_default=True))
  return value if low <= value <= high else float(params.get_default_value(key))


def fixed_steer_delay(params, stock_delay):
  return stock_delay + _stored_delay_within(params, _FIXED_KEY, _SOFTWARE_MIN, _SOFTWARE_MAX)


def resolve_steer_delay(params, stock_delay):
  if not params.get_bool(_ENABLE_KEY):
    return fixed_steer_delay(params, stock_delay)
  low = min(_LAG_MIN, stock_delay + _SOFTWARE_MIN)
  high = max(_LAG_MAX, stock_delay + _SOFTWARE_MAX)
  return _stored_delay_within(params, _CACHE_KEY, low, high)


def lateral_action_delay(params, car_params, live_delay):
  if car_params.steerControlType == car.CarParams.SteerControlType.angle:
    return resolve_steer_delay(params, car_params.steerActuatorDelay)
  return live_delay


def cached_steer_delay():
  return _stored_delay_within(Params(), _CACHE_KEY, _SOFTWARE_MIN, _WIDEST_ACTUATOR_DELAY + _SOFTWARE_MAX)


class SteerDelayPublisher:

  def __init__(self, car_params):
    self._params = Params()
    self._actuator_delay = car_params.steerActuatorDelay

  def update(self, lag_msg):
    live = self._params.get_bool(_ENABLE_KEY)
    value = lag_msg.lateralDelay.lateralDelay if live else fixed_steer_delay(self._params, self._actuator_delay)
    self._params.put_nonblocking(_CACHE_KEY, value)
