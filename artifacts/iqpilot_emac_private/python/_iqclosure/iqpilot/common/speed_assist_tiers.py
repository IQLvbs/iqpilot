"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from enum import IntEnum

STORE_KEY = "IQSpeedAssistMode"

SpeedAssistTier = IntEnum("SpeedAssistTier", "DISABLED ADVISORY ALERTING ACTUATING", start=0)

DEFAULT_TIER = SpeedAssistTier.ADVISORY


def actuates_speed(tier) -> bool:
  return int(tier) == SpeedAssistTier.ACTUATING


def stored_tier_actuates(params) -> bool:
  try:
    return actuates_speed(params.get(STORE_KEY, return_default=True))
  except (TypeError, ValueError):
    return False
