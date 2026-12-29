"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

from iqdbc.car.can_definitions import CanData

REQUEST_ADDR = 0x750
RESPONSE_MSG = "BSM_DEBUG_RESPONSE"

SIDE_LEFT = 0x41
SIDE_RIGHT = 0x42
SIDES = (SIDE_LEFT, SIDE_RIGHT)

ISOTP_SINGLE_FRAME = 0x02
SESSION_CONTROL = 0x10
DEBUG_SESSION = 0x60
DEFAULT_SESSION = 0x01
READ_LOCAL_ID = 0x21
BSM_STATUS_ID = 0x69
POSITIVE_RESPONSE = 0x61

ZONE_NOISE_FLOOR = 35
DETECTION_HOLD = 100

STARTUP_SETTLE = 200
POLL_PERIOD = 20
POLL_PHASE = {SIDE_LEFT: 5, SIDE_RIGHT: 15}

ENABLE_SPEED = 3.1
KEEP_ALIVE_SPEED = 2.7
EXIT_GUARD = 50


def _request(side, service, parameter):
  return bytes([side, ISOTP_SINGLE_FRAME, service, parameter, 0x00, 0x00, 0x00, 0x00])


def enter_request(side):
  return _request(side, SESSION_CONTROL, DEBUG_SESSION)


def exit_request(side):
  return _request(side, SESSION_CONTROL, DEFAULT_SESSION)


def poll_request(side):
  return _request(side, READ_LOCAL_ID, BSM_STATUS_ID)


class EnhancedBsmDecoder:
  def __init__(self):
    self.hold = {side: 0 for side in SIDES}

  def update(self, cp) -> tuple[bool, bool]:
    for side in SIDES:
      self.hold[side] = max(self.hold[side] - 1, 0)

    frames = cp.vl_all[RESPONSE_MSG]
    for echo, service, zone_a, zone_b in zip(frames["SIDE_ECHO"], frames["RESPONSE_SERVICE"],
                                             frames["ZONE_CODE_A"], frames["ZONE_CODE_B"], strict=True):
      side = int(echo)
      detected = zone_a > ZONE_NOISE_FLOOR or zone_b > ZONE_NOISE_FLOOR
      if side in self.hold and int(service) == POSITIVE_RESPONSE and detected:
        self.hold[side] = DETECTION_HOLD

    return self.hold[SIDE_LEFT] > 0, self.hold[SIDE_RIGHT] > 0


class _SideController:
  def __init__(self, side):
    self.side = side
    self.poll_phase = POLL_PHASE[side]
    self.in_debug = False
    self.last_activity_frame = 0

  def update(self, frame, v_ego):
    speed_ok = v_ego > (KEEP_ALIVE_SPEED if self.in_debug else ENABLE_SPEED)

    if speed_ok:
      if not self.in_debug:
        self.in_debug = True
        self.last_activity_frame = frame
        return enter_request(self.side)
      if frame % POLL_PERIOD == self.poll_phase:
        self.last_activity_frame = frame
        return poll_request(self.side)
    elif self.in_debug and (frame - self.last_activity_frame) > EXIT_GUARD:
      # The BSM debug session must be torn down at low speed; leaving it active disrupts the rear eagle-eye camera.
      self.in_debug = False
      return exit_request(self.side)

    return None


class EnhancedBsmController:
  def __init__(self):
    self.controllers = [_SideController(side) for side in SIDES]

  def update(self, frame, v_ego) -> list[CanData]:
    can_sends = []
    if frame < STARTUP_SETTLE:
      return can_sends

    for controller in self.controllers:
      payload = controller.update(frame, v_ego)
      if payload is not None:
        can_sends.append(CanData(REQUEST_ADDR, payload, 0))

    return can_sends
