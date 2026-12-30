import math

DT = 0.02   # one SCC message
STEP = 0.1  # m/s^2 per message, as in create_acc_control


class GearWait:
  """While the gearbox shifts, the car's own cruise control adds up the pull that is missing and lets all of it out at once when the gear is in.
  So no more pull is asked for than the car can follow until the shift is done."""
  SMALL = 0.4               # m/s^2 that is always allowed
  FROM, TO = 5.5, 7.0       # m/s, downshifts fade out: faster than that a downshift is the answer to more gas
  LONGEST = 2.6             # s, 99 % of 1,250 downshifts are done by then
  SLOWER, SLOWER_UP = 0.15, 0.5  # m/s lost since the wait began: a hill, give way
  STANDSTILL = 0.3          # m/s
  BEHIND, DROP = 0.3, 5.0   # upshift: m/s^2 over what the car really does, m/s^3 down to there
  TAIL, SAME = 0.15, 0.5    # s, the next upshift often follows right away
  PATIENCE, GROW = 1.5, 1.0  # s, then m/s^3
  PEDAL = 1.5               # s after the driver's foot has left the gas

  def __init__(self):
    self.gears = (0, 0)
    self.busy = 0.0
    self.reset()

  def reset(self):
    """driver on a pedal, or cruise off"""
    self.pedal, self.tail, self.waited, self.past = self.PEDAL, 0.0, 0.0, 0.0
    self.began, self.free, self.base = None, False, None
    self.back = False

  def update(self, CC, CS, accel, last):
    """accel: the request, last: the one that went out before. Returns the request for this message"""
    if not CC.enabled or CC.cruiseControl.override or CS.out.gasPressed or CS.out.brakePressed:
      self.reset()
      return accel
    out = self.limit(accel, last, CS.out.vEgo, CS.out.aEgo, *CS.gear_shift)
    self.back = out < accel or (self.back and accel > last + STEP)  # after the shift the pull comes back in steps, not at once
    return min(out, max(last, 0.0) + STEP) if self.back else out

  def limit(self, accel, last, v_ego, a_ego, shifting, gear, target):
    if target != self.gears[1]:
      self.gears, self.busy, self.base = (gear, target), 0.0, None
      if not (shifting and 0 < gear < target) or not self.waited:
        self.began, self.free, self.waited = None, False, 0.0
    up, down = shifting and 0 < gear < target <= 8, shifting and 0 < target < gear <= 8
    self.tail = self.TAIL if up else max(self.tail - DT, 0.0)
    self.pedal = max(self.pedal - DT, 0.0)
    late = up or self.tail > 0.0
    changing = late or down
    self.busy = self.busy + DT if changing else 0.0
    self.past = 0.0 if changing else self.past + DT
    if not changing:
      self.base = None
      if not self.waited or self.past > self.SAME:
        self.began, self.free, self.waited = None, False, 0.0
    elif self.base is None:
      self.base = 0.0 if self.pedal > 0.0 and not self.waited else last
    if late and self.began is not None:
      self.waited += DT
    if not changing or self.free or self.busy > self.LONGEST:
      return accel

    if late:
      top = max(self.SMALL, a_ego + self.BEHIND, self.base, last - self.DROP * DT) + self.GROW * max(self.waited - self.PATIENCE, 0.0)
    else:
      top = max(self.SMALL, last)
      top += (2.0 - top) * min(max((v_ego - self.FROM) / (self.TO - self.FROM), 0.0), 1.0)
    if accel <= top or not math.isfinite(top):
      return accel
    if self.began is None:
      self.began = v_ego
    self.free = v_ego < self.STANDSTILL or v_ego < self.began - (self.SLOWER_UP if late else self.SLOWER)
    return accel if self.free else top
