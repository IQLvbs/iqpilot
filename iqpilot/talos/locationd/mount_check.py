"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import math
import numpy as np

from iqpilot.common.transformations.orientation import rot_from_euler

ROLL_TAU_S = 25.0
ROLL_LIMIT = math.radians(60)
ROLL_MIN_RESULTANT = 0.5
ROLL_SUSTAIN_S = 30.0
YAW_TAU_S = 25.0
YAW_MIN_RATE = 0.05
YAW_AGREEMENT_LIMIT = -0.5
YAW_MIN_TURN_SAMPLES = 200
YAW_SUSTAIN_S = 30.0
MAX_GYRO_NORM = 20.0
MAX_DT_S = 1.0
MAX_JUMP_S = 5.0
JUMP_CONFIRM_SAMPLES = 5
MIN_REPORT_INTERVAL_S = 60.0
MAX_REPORTS = 10


class MountCheck:
  def __init__(self) -> None:
    self.last_t: float | None = None
    self.jump_t: float | None = None
    self.jump_samples = 0
    self.roll_vec = np.zeros(2)
    self.roll_seeded = False
    self.yaw_agreement = 0.0
    self.n_turn = 0
    self.roll_bad_since: float | None = None
    self.yaw_bad_since: float | None = None
    self.last_report_t: float | None = None
    self.reports = 0

  @property
  def roll(self) -> float:
    return math.atan2(self.roll_vec[1], self.roll_vec[0])

  @property
  def resultant(self) -> float:
    return float(np.hypot(*self.roll_vec))

  def update(self, t: float, orientation_ned, angular_velocity_device, rpy) -> None:
    ned = np.asarray(orientation_ned, dtype=float)
    gyro = np.asarray(angular_velocity_device, dtype=float)
    cal = np.asarray(rpy, dtype=float)
    if ned.shape != (3,) or gyro.shape != (3,) or cal.shape != (3,) or not (np.isfinite(ned).all() and np.isfinite(gyro).all() and np.isfinite(cal).all()):
      return
    if not math.isfinite(t) or float(np.linalg.norm(gyro)) > MAX_GYRO_NORM:
      return
    if self.last_t is not None and t <= self.last_t:
      return

    dt = 0.0 if self.last_t is None else min(t - self.last_t, MAX_DT_S)
    if self.last_t is not None and t - self.last_t > MAX_JUMP_S:
      consecutive = self.jump_t is not None and 0.0 < t - self.jump_t <= MAX_JUMP_S
      self.jump_samples = self.jump_samples + 1 if consecutive else 1
      self.jump_t = t
      if self.jump_samples < JUMP_CONFIRM_SAMPLES:
        return
      dt = 0.0
    self.jump_t = None
    self.jump_samples = 0
    self.last_t = t

    unit = np.array([math.cos(ned[0]), math.sin(ned[0])])
    if not self.roll_seeded:
      self.roll_vec = unit
      self.roll_seeded = True
    else:
      alpha = 1.0 - math.exp(-dt / ROLL_TAU_S)
      self.roll_vec = (1.0 - alpha) * self.roll_vec + alpha * unit

    ned_down_rate = float((rot_from_euler(ned) @ gyro)[2])
    if abs(ned_down_rate) > YAW_MIN_RATE:
      calibrated_rate = float((rot_from_euler(cal).T @ gyro)[2])
      agree = 1.0 if (calibrated_rate > 0) == (ned_down_rate > 0) else -1.0
      alpha = 1.0 - math.exp(-dt / YAW_TAU_S) if self.n_turn else 1.0
      self.yaw_agreement = (1.0 - alpha) * self.yaw_agreement + alpha * agree
      self.n_turn += 1

    yaw_bad = self.n_turn >= YAW_MIN_TURN_SAMPLES and self.yaw_agreement < YAW_AGREEMENT_LIMIT
    if not yaw_bad:
      self.yaw_bad_since = None
    elif self.yaw_bad_since is None:
      self.yaw_bad_since = t

    roll_bad = abs(self.roll) > ROLL_LIMIT and self.resultant >= ROLL_MIN_RESULTANT
    if not roll_bad:
      self.roll_bad_since = None
    elif self.roll_bad_since is None:
      self.roll_bad_since = t

  def suspect(self, t: float, calibrated: bool) -> dict | None:
    if not calibrated or self.reports >= MAX_REPORTS:
      return None
    roll_flag = self.roll_bad_since is not None and t - self.roll_bad_since >= ROLL_SUSTAIN_S
    yaw_flag = self.yaw_bad_since is not None and t - self.yaw_bad_since >= YAW_SUSTAIN_S
    if not (roll_flag or yaw_flag):
      return None
    if self.last_report_t is not None and t - self.last_report_t < MIN_REPORT_INTERVAL_S:
      return None
    self.last_report_t = t
    self.reports += 1
    return {
      "roll_deg": round(math.degrees(self.roll), 1),
      "resultant": round(self.resultant, 3),
      "yaw_sign_agreement": round(self.yaw_agreement, 3),
      "n_turn": self.n_turn,
    }
