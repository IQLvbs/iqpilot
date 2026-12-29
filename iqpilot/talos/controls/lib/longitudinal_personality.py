"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from dataclasses import dataclass

from iqpilot.cereal import log

Personality = log.LongitudinalPersonality

SAFETY_STOP_DISTANCE = 3.0


@dataclass(frozen=True)
class LongitudinalProfile:
  t_follow: float
  jerk_factor: float
  stop_distance: float
  gap_push_cap: float
  gap_backoff_cap: float
  accel_scale: float
  accel_scale_cap: float
  cruise_rise_jerk_scale: float


PROFILES = {
  Personality.aggressive: LongitudinalProfile(t_follow=1.25, jerk_factor=0.5, stop_distance=3.0, gap_push_cap=0.20, gap_backoff_cap=0.0,
                                              accel_scale=1.20, accel_scale_cap=0.30, cruise_rise_jerk_scale=1.25),
  Personality.standard: LongitudinalProfile(t_follow=1.45, jerk_factor=1.0, stop_distance=3.25, gap_push_cap=0.0, gap_backoff_cap=0.0,
                                            accel_scale=1.0, accel_scale_cap=0.0, cruise_rise_jerk_scale=1.0),
  Personality.relaxed: LongitudinalProfile(t_follow=1.85, jerk_factor=1.5, stop_distance=4.5, gap_push_cap=0.0, gap_backoff_cap=0.30,
                                           accel_scale=0.85, accel_scale_cap=0.30, cruise_rise_jerk_scale=0.8),
}


def personality_value(personality) -> int:
  return int(getattr(personality, 'raw', personality))


def get_profile(personality=Personality.standard) -> LongitudinalProfile:
  try:
    return PROFILES[personality_value(personality)]
  except KeyError:
    raise NotImplementedError("Longitudinal personality not supported") from None


def scale_model_accel(a_model: float, personality) -> float:
  if not a_model > 0.0:
    return a_model
  profile = get_profile(personality)
  delta = a_model * (profile.accel_scale - 1.0)
  return a_model + min(max(delta, -profile.accel_scale_cap), profile.accel_scale_cap)


def gap_trim_target(v_ego: float, personality) -> float:
  profile = get_profile(personality)
  return profile.stop_distance + profile.t_follow * v_ego
