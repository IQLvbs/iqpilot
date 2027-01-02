"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import json
import time
import math
from dataclasses import dataclass

import numpy as np

from iqpilot.common.constants import CV

ENABLE_PARAM = "TrueSpeedLearning"
CALIBRATION_PARAM = "TrueSpeedCalibration"
CALIBRATION_VERSION = 1

BIN_EDGES_MPH = (30.0, 50.0, 70.0)
BIN_CENTERS_MPH = (20.0, 40.0, 60.0, 78.0)
N_BINS = len(BIN_CENTERS_MPH)

FACTOR_MIN = 0.9
FACTOR_MAX = 1.1
SAMPLE_RATIO_MIN = 0.85
SAMPLE_RATIO_MAX = 1.15

MIN_SPEED = 5.0
MAX_ACCEL = 0.25
SPEED_BAND = 0.5
WINDOW_S = 12.0
MAX_YAW_RATE = 0.02
MAX_STEER_DEG = 10.0
MAX_BEARING_RATE_DEG = 1.5
MAX_GRADE = 0.05
MAX_HORIZONTAL_ACCURACY = 5.0
MAX_SPEED_ACCURACY = 0.3
MIN_SATELLITES = 6
GPS_MAX_AGE_S = 0.5

CONFIDENT_SAMPLES = 5
CONFIDENT_STD = 0.01
MIN_ALPHA = 0.05
OUTLIER_SIGMA = 3.0
OUTLIER_FLOOR = 0.015
RESET_AFTER_REJECTS = 8
MAX_COUNT = 1000

SAVE_INTERVAL_S = 30.0
FACTOR_SLEW_PER_S = 0.005


def bin_index(v_ego: float) -> int:
  v_mph = v_ego * CV.MS_TO_MPH
  for i, edge in enumerate(BIN_EDGES_MPH):
    if v_mph < edge:
      return i
  return N_BINS - 1


def car_yaw_fits_gate(CP) -> bool:
  # VW PQ ESP yaw reads up to +0.012 rad/s on straight road (11-27 route logs), too close to MAX_YAW_RATE.
  if getattr(CP, "brand", "") != "volkswagen":
    return True
  from iqdbc.car.volkswagen.values import VolkswagenFlags
  return not CP.flags & VolkswagenFlags.PQ


def car_key(CP) -> str:
  if CP is None:
    return ""
  return f"{getattr(CP, 'carFingerprint', '')}|{getattr(CP, 'carVin', '')}"


@dataclass
class GpsFix:
  speed: float
  bearing_deg: float
  has_fix: bool
  horizontal_accuracy: float
  speed_accuracy: float
  satellite_count: int
  vertical_speed: float | None = None

  @classmethod
  def from_msg(cls, gps) -> "GpsFix":
    vned = list(getattr(gps, "vNED", []) or [])
    vertical = float(vned[2]) if len(vned) == 3 else None
    speed = math.sqrt(sum(float(x) ** 2 for x in vned)) if vertical is not None else float(gps.speed)
    return cls(
      speed=speed,
      bearing_deg=float(gps.bearingDeg),
      has_fix=bool(getattr(gps, "hasFix", True)),
      horizontal_accuracy=float(gps.horizontalAccuracy),
      speed_accuracy=float(getattr(gps, "speedAccuracy", 0.0)),
      satellite_count=int(getattr(gps, "satelliteCount", 0)),
      vertical_speed=vertical,
    )


def gps_ok(gps: GpsFix | None) -> bool:
  if gps is None or not gps.has_fix:
    return False
  if not 0.0 < gps.horizontal_accuracy <= MAX_HORIZONTAL_ACCURACY:
    return False
  if gps.speed_accuracy > MAX_SPEED_ACCURACY:
    return False
  if 0 < gps.satellite_count < MIN_SATELLITES:
    return False
  if gps.vertical_speed is not None and gps.speed > 0.0 and abs(gps.vertical_speed) / gps.speed > MAX_GRADE:
    return False
  return True


def sample_gate(v_ego: float, a_ego: float, yaw_rate: float, steer_deg: float, standstill: bool, gps: GpsFix | None) -> bool:
  if standstill or v_ego < MIN_SPEED:
    return False
  if abs(a_ego) > MAX_ACCEL or abs(yaw_rate) > MAX_YAW_RATE or abs(steer_deg) > MAX_STEER_DEG:
    return False
  if gps is None or not gps_ok(gps):
    return False
  return SAMPLE_RATIO_MIN <= gps.speed / v_ego <= SAMPLE_RATIO_MAX


@dataclass
class BinStats:
  n: int = 0
  mean: float = 1.0
  var: float = 0.0
  rejects: int = 0

  @property
  def valid(self) -> bool:
    spread = SAMPLE_RATIO_MAX - SAMPLE_RATIO_MIN
    return (0 <= self.n <= MAX_COUNT and 0 <= self.rejects < RESET_AFTER_REJECTS
            and SAMPLE_RATIO_MIN <= self.mean <= SAMPLE_RATIO_MAX and 0.0 <= self.var <= spread * spread)

  @property
  def std(self) -> float:
    return math.sqrt(max(self.var, 0.0))

  @property
  def confident(self) -> bool:
    return self.n >= CONFIDENT_SAMPLES and self.std <= CONFIDENT_STD

  def add(self, ratio: float) -> bool:
    if not SAMPLE_RATIO_MIN <= ratio <= SAMPLE_RATIO_MAX:
      return False
    if self.n >= CONFIDENT_SAMPLES and abs(ratio - self.mean) > max(OUTLIER_SIGMA * self.std, OUTLIER_FLOOR):
      self.rejects += 1
      if self.rejects >= RESET_AFTER_REJECTS:
        self.n, self.mean, self.var, self.rejects = 0, 1.0, 0.0, 0
      return False
    alpha = max(1.0 / (self.n + 1), MIN_ALPHA)
    delta = ratio - self.mean
    self.mean += alpha * delta
    self.var = (1.0 - alpha) * (self.var + alpha * delta * delta)
    self.n = min(self.n + 1, MAX_COUNT)
    self.rejects = 0
    return True


class Calibration:
  def __init__(self, key: str = "", bins: list[BinStats] | None = None):
    self.key = key
    self.bins = bins if bins is not None else [BinStats() for _ in range(N_BINS)]

  def to_json(self) -> str:
    return json.dumps({
      "version": CALIBRATION_VERSION,
      "car": self.key,
      "bins": [{"n": b.n, "mean": round(b.mean, 6), "var": b.var, "rejects": b.rejects} for b in self.bins],
    })

  @classmethod
  def from_raw(cls, raw, key: str) -> "Calibration":
    try:
      if isinstance(raw, bytes):
        raw = raw.decode()
      data = json.loads(raw) if isinstance(raw, str) else raw
      if not isinstance(data, dict) or data.get("version") != CALIBRATION_VERSION or data.get("car") != key:
        return cls(key)
      bins = [BinStats(int(b["n"]), float(b["mean"]), float(b["var"]), int(b.get("rejects", 0))) for b in data["bins"]]
      if len(bins) != N_BINS or not all(b.valid for b in bins):
        return cls(key)
      return cls(key, bins)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
      return cls(key)

  def pooled(self) -> BinStats:
    total = sum(b.n for b in self.bins)
    if total == 0:
      return BinStats()
    mean = sum(b.n * b.mean for b in self.bins) / total
    var = sum(b.n * (b.var + (b.mean - mean) ** 2) for b in self.bins) / total
    return BinStats(total, mean, var)

  def anchors(self) -> tuple[list[float], list[float]] | None:
    centers = [c for c, b in zip(BIN_CENTERS_MPH, self.bins, strict=True) if b.confident]
    means = [b.mean for b in self.bins if b.confident]
    if not centers:
      pooled = self.pooled()
      if not pooled.confident:
        return None
      centers, means = [BIN_CENTERS_MPH[0]], [pooled.mean]
    return centers, [float(np.clip(m, FACTOR_MIN, FACTOR_MAX)) for m in means]

  def factor(self, v_ego: float) -> float | None:
    anchors = self.anchors()
    if anchors is None:
      return None
    return float(np.interp(v_ego * CV.MS_TO_MPH, *anchors))


def load_calibration(params, key: str) -> Calibration:
  return Calibration.from_raw(params.get(CALIBRATION_PARAM), key)


def learning_enabled(params) -> bool:
  return bool(params.get_bool(ENABLE_PARAM))


class SteadyWindow:
  def __init__(self):
    self.reset()

  def reset(self):
    self.start_t = None
    self.v_min = math.inf
    self.v_max = -math.inf
    self.sum_v = 0.0
    self.sum_gps = 0.0
    self.count = 0
    self.last_bearing = None
    self.last_t = None

  def step(self, t: float, v_ego: float, gps: GpsFix) -> tuple[float, float] | None:
    if self.last_bearing is not None and t > self.last_t:
      bearing_delta = abs((gps.bearing_deg - self.last_bearing + 180.0) % 360.0 - 180.0)
      if bearing_delta / (t - self.last_t) > MAX_BEARING_RATE_DEG:
        self.reset()
    if max(self.v_max, v_ego) - min(self.v_min, v_ego) > SPEED_BAND:
      self.reset()
    if self.start_t is None:
      self.start_t = t
    self.v_min = min(self.v_min, v_ego)
    self.v_max = max(self.v_max, v_ego)
    self.sum_v += v_ego
    self.sum_gps += gps.speed
    self.count += 1
    self.last_bearing = gps.bearing_deg
    self.last_t = t
    if t - self.start_t >= WINDOW_S and self.sum_v > 0.0:
      result = (self.sum_gps / self.sum_v, self.sum_v / self.count)
      self.reset()
      return result
    return None


class TrueSpeedLearner:
  def __init__(self, params, key: str):
    self.params = params
    self.key = key
    self.calibration = load_calibration(params, key)
    self.window = SteadyWindow()
    self._dirty = False
    self._last_save_t = -math.inf

  def update(self, t: float, v_ego: float, a_ego: float, yaw_rate: float, steer_deg: float, standstill: bool,
             gps: GpsFix | None) -> bool:
    if not sample_gate(v_ego, a_ego, yaw_rate, steer_deg, standstill, gps):
      self.window.reset()
      return False
    window = self.window.step(t, v_ego, gps)
    if window is None:
      return False
    ratio, window_v = window
    was_confident = self.calibration.anchors() is not None
    accepted = self.calibration.bins[bin_index(window_v)].add(ratio)
    self._dirty = True
    became_confident = not was_confident and self.calibration.anchors() is not None
    self.maybe_save(t, force=became_confident)
    return accepted

  def maybe_save(self, t: float, force: bool = False) -> None:
    if self._dirty and (force or t - self._last_save_t >= SAVE_INTERVAL_S):
      self.params.put_nonblocking(CALIBRATION_PARAM, self.calibration.to_json())
      self._dirty = False
      self._last_save_t = t


class TrueSpeedLearnerRunner:
  def __init__(self, params, CP, gps_service: str):
    self.params = params
    self.gps_service = gps_service
    self.enabled = learning_enabled(params)
    self.learner = TrueSpeedLearner(params, car_key(CP))
    self.gate_on_car_yaw = car_yaw_fits_gate(CP)
    self._last_enabled_check_t = -math.inf

  def update(self, sm) -> None:
    t = sm.logMonoTime["carState"] * 1e-9
    if t - self._last_enabled_check_t >= 2.0:
      self.enabled = learning_enabled(self.params)
      self._last_enabled_check_t = t
    if not self.enabled:
      return
    gps = None
    gps_t = sm.logMonoTime[self.gps_service] * 1e-9
    if sm.valid[self.gps_service] and abs(t - gps_t) <= GPS_MAX_AGE_S:
      gps = GpsFix.from_msg(sm[self.gps_service])
    cs = sm["carState"]
    yaw_rate = cs.yawRate if self.gate_on_car_yaw else 0.0
    self.learner.update(t, cs.vEgo, cs.aEgo, yaw_rate, cs.steeringAngleDeg, cs.standstill, gps)


class TrueSpeedFactor:
  def __init__(self, params, refresh_s: float = 2.0):
    self.params = params
    self.refresh_s = refresh_s
    self.enabled = False
    self.calibration = Calibration()
    self._last_read_t = -math.inf
    self._applied = 1.0

  def refresh(self, t: float, key: str) -> None:
    if t - self._last_read_t < self.refresh_s and key == self.calibration.key:
      return
    self._last_read_t = t
    self.enabled = learning_enabled(self.params)
    self.calibration = load_calibration(self.params, key) if self.enabled else Calibration(key)

  def target(self, v_ego: float) -> float | None:
    if not self.enabled:
      return None
    return self.calibration.factor(v_ego)

  def slewed(self, v_ego: float, dt: float) -> float | None:
    target = self.target(v_ego)
    goal = 1.0 if target is None else target
    step = FACTOR_SLEW_PER_S * dt
    applied = float(np.clip(goal, self._applied - step, self._applied + step))
    if math.isfinite(applied):
      self._applied = applied
    if target is None and self._applied == 1.0:
      return None
    return self._applied


_display_factor: TrueSpeedFactor | None = None


def displayed_speed(car_state, reported_speed: float, CP) -> float:
  global _display_factor
  if _display_factor is None:
    from iqpilot.common.params import Params
    _display_factor = TrueSpeedFactor(Params())
  _display_factor.refresh(time.monotonic(), car_key(CP))
  factor = _display_factor.target(car_state.vEgo)
  return reported_speed if factor is None else car_state.vEgo * factor
