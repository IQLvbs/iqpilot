import math

from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car.fastmath import clip as np_clip
from iqdbc.car.volkswagen.mqbcan import ESPOverride


class MqbPreEnableGate:

  MOVEMENT_TIMEOUT = 10.0

  def __init__(self, dt: float):
    self.timeout_frames = round(self.MOVEMENT_TIMEOUT / dt)
    self.awaiting_movement = False
    self.wait_frames = 0

  def update(self, CS, CC) -> tuple[bool, bool]:
    if not CC.longActive:
      self.awaiting_movement = False
      return False, False

    if CS.out.brakePressed:
      self.awaiting_movement = CS.out.standstill
      self.wait_frames = 0
      return False, False

    if self.awaiting_movement:
      if CS.out.standstill and self.wait_frames < self.timeout_frames:
        self.wait_frames += 1
        return False, False
      self.awaiting_movement = False

    force_drive_off = not CS.out.gasPressed and CS.esp_hold_confirmation
    return True, force_drive_off


class MqbHillControl:

  BRAKE_TORQUE_RAMP_RATE = 2000.0
  ASSUMED_WHEEL_RADIUS = 0.328
  GRAVITY = 9.81
  MAX_SAFE_STOPPING_SPEED = 10.0 * CV.KPH_TO_MS
  LAUNCH_SPEED_MIN = 0.5

  def __init__(self, vehicle_mass: float, accel_min: float):
    self.vehicle_mass = vehicle_mass
    self.accel_min = accel_min
    self.rollback_detected = False
    self.start_commit_active = False
    self.prev_accel = 0

  def get_hill_hold_decel_deficit(self, pitch: float, brake_torque: float) -> float:
    if self.vehicle_mass <= 0:
      return 0.0

    uphill_pitch = max(pitch, 0.0)
    hill_hold_decel = self.GRAVITY * math.sin(uphill_pitch)
    brake_decel = max(brake_torque, 0.0) / (self.vehicle_mass * self.ASSUMED_WHEEL_RADIUS)
    return max(hill_hold_decel - brake_decel, 0.0)

  def get_safe_speed_for_brake_torque(self, pitch: float, brake_torque: float) -> float:
    missing_brake_decel = self.get_hill_hold_decel_deficit(pitch, brake_torque)
    if missing_brake_decel <= 0 or self.vehicle_mass <= 0:
      return 0.0

    brake_decel_build_rate = self.BRAKE_TORQUE_RAMP_RATE / (self.vehicle_mass * self.ASSUMED_WHEEL_RADIUS)
    forward_speed_needed_while_brake_builds = 1.5 * missing_brake_decel ** 2 / brake_decel_build_rate

    return min(forward_speed_needed_while_brake_builds, self.MAX_SAFE_STOPPING_SPEED)

  def get_blended_brake_accel(self, raw_accel: float, v_ego: float, pitch: float, brake_torque: float) -> float:
    zero_brake_decel_deficit = self.get_hill_hold_decel_deficit(pitch, 0.0)
    current_brake_decel_deficit = self.get_hill_hold_decel_deficit(pitch, brake_torque)
    zero_brake_safe_speed = self.get_safe_speed_for_brake_torque(pitch, 0.0)
    if zero_brake_decel_deficit <= 0 or zero_brake_safe_speed <= 0:
      return raw_accel

    brake_deficit_risk = current_brake_decel_deficit / zero_brake_decel_deficit
    speed_risk = max(zero_brake_safe_speed - v_ego, 0.0) / zero_brake_safe_speed
    rollback_risk = float(np_clip(speed_risk * brake_deficit_risk, 0.0, 1.0))
    blended_accel = raw_accel + rollback_risk * (self.accel_min - raw_accel)
    return min(raw_accel, blended_accel)

  def update(self, CS, CC, long_active: bool, force_drive_off: bool, accel: float) -> float:
    actuators = CC.actuators
    pitch = CC.orientationNED[1] if len(CC.orientationNED) == 3 else 0.0
    safe_stopping_speed = self.get_safe_speed_for_brake_torque(pitch, 0.0)
    below_safe_stop_speed = CS.out.vEgo < safe_stopping_speed
    can_accelerate = actuators.launchSpeed > self.LAUNCH_SPEED_MIN
    uphill_grade_pct = max(math.tan(pitch) * 100.0, 0.0)
    takeoff_acceleration = max(0.2, 0.1 * uphill_grade_pct)

    if CS.rolling_backward:
      self.rollback_detected = True
    elif CS.rolling_forward:
      self.rollback_detected = False

    if long_active and not CS.out.gasPressed:
      if force_drive_off:
        self.start_commit_active = True
      if can_accelerate and below_safe_stop_speed and accel > 0:
        self.start_commit_active = True
      elif self.start_commit_active:
        if CS.out.vEgo > safe_stopping_speed:
          self.start_commit_active = False
    else:
      self.start_commit_active = False

    if long_active:
      if self.start_commit_active:
        accel = max(accel, takeoff_acceleration)
      elif self.rollback_detected:
        accel = self.accel_min
      elif below_safe_stop_speed:
        accel = self.get_blended_brake_accel(accel, CS.out.vEgo, pitch, CS.tsk_brake_torque)
      if not CS.out.gasPressed and not self.start_commit_active and below_safe_stop_speed and accel > 0:
        accel = min(self.prev_accel, 0.0)
      if CS.out.standstill and accel < 0:
        accel = min(accel, self.prev_accel)

    self.prev_accel = accel
    return accel


class MqbStandstillBits:

  ESP_OVERRIDE_SPEED = 9.5 * CV.KPH_TO_MS

  def __init__(self):
    self.can_stop_forever = False

  def update(self, *, v_ego: float, esp_stopping: bool, esp_hold_confirmation: bool,
             long_active: bool, accel: float) -> tuple[bool, bool, ESPOverride | None]:
    if not long_active:
      self.can_stop_forever = False
      return False, False, None

    if v_ego >= self.ESP_OVERRIDE_SPEED:
      self.can_stop_forever = False
      return False, False, None

    if esp_stopping:
      self.can_stop_forever = True
    elif esp_hold_confirmation:
      self.can_stop_forever = False

    starting = esp_stopping or not self.can_stop_forever or accel > 0
    stopping = not starting
    esp_override = ESPOverride.START if self.can_stop_forever or accel > 0 else ESPOverride.STOP
    return stopping, starting, esp_override
