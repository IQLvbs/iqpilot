import numpy as np

DT = 0.02  # one SCC message


class TucsonPull:
  """In 1st gear the gas Tucson pushes with 1.6 times what it is asked for, in 2nd gear with about as much (1-2 shift at 6.7 mph).
  So a start stays under a line that rises with the speed, and every other pull builds up at a pace the gearbox follows. It only ever takes gas away."""
  START_PACE = 1.0                                                               # m/s^3
  LINE_V, LINE = [0.10, 0.12, 0.6, 1.0, 3.0, 3.6], [1.2, 0.85, 1.05, 1.05, 1.3, 1.5]  # 1.2 until the wheels turn: uphill the car needs it
  SECOND_GEAR, SECOND, FULL_V = 3.6, 1.5, [7.4, 8.3]                             # m/s, m/s^2, m/s: 1.5 in 2nd gear, then all of it
  CRAWL, CRAWL_PACE = 2.2, 0.75                                                  # m/s, m/s^3: out of a crawl the engine answers a second late ...
  GAINED, CRAWL_LINE, CRAWL_SECOND = [0.12, 1.95], [0.757, 1.5], 2.45            # ... so the line goes by the speed gained
  AHEAD, WAIT, MORE = 0.6, 2.0, 0.3                                              # and stays near what the car does, for 2 s
  PACE_V, PACE = [0., 11., 16.], [0.45, 0.45, 2.5]                               # m/s, m/s^3: every other pull
  END_SPEED, END_TIME = 8.7, 8.0
  CARRY = 3                                                                      # messages after the driver's foot left the gas: 2.0 needs two until its request is there

  def __init__(self):
    self.carry, self.foot = 0, 0.0
    self.reset()

  def reset(self):
    self.active = self.second = False
    self.time = self.rolled = 0.0

  def line(self, v_ego, accel):
    if self.second:
      return self.SECOND + max(accel - self.SECOND, 0.0) * np.interp(v_ego, self.FULL_V, [0., 1.])
    if self.rolled <= 0.3:
      return np.interp(v_ego, self.LINE_V, self.LINE)
    return np.interp(v_ego - self.rolled, self.GAINED, self.CRAWL_LINE)

  def update(self, CC, CS, accel, last, stopping):
    """accel: the request, last: the one that went out before. Returns the request for this message"""
    v_ego = CS.out.vEgo
    if not CC.enabled or CC.cruiseControl.override or CS.out.gasPressed or CS.out.brakePressed:
      gas = CC.cruiseControl.override or CS.out.gasPressed
      self.carry, self.foot = self.CARRY if gas else 0, max(CS.out.aEgo, 0.0) * float(np.interp(v_ego, [2.7, 3.3], [0.67, 1.]))
      self.reset()
      return accel
    if self.carry > 0:  # go on from the pull that the driver's foot had
      self.carry -= 1
      last = max(last, min(self.foot, accel))
    if stopping or accel <= 0.0:
      self.reset()
      return accel
    if not self.active and last <= 0.0 and v_ego < self.CRAWL:
      self.active, self.second, self.time, self.rolled = True, v_ego >= self.CRAWL_SECOND, 0.0, v_ego
    elif self.active:
      self.time += DT
      if v_ego > self.END_SPEED or self.time > self.END_TIME or (self.second and last >= accel - 0.05):
        self.reset()
    last = max(last, 0.0)
    if not self.active:
      return min(accel, last + float(np.interp(v_ego, self.PACE_V, self.PACE)) * DT)

    crawl = self.rolled > 0.3
    self.second = self.second or v_ego >= (self.CRAWL_SECOND if crawl else self.SECOND_GEAR)
    top = float(self.line(v_ego, accel))
    if crawl:
      top = min(min(top, max(self.CRAWL_LINE[0], CS.out.aEgo + self.AHEAD)) + self.MORE * max(self.time - self.WAIT, 0.0), max(top, self.SECOND))
    top = max(top, min(last, accel))  # the line stops the rise, it never pulls the request down
    return min(accel, top, last + (self.CRAWL_PACE if crawl else self.START_PACE) * DT)
