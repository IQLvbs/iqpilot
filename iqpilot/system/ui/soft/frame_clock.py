"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from __future__ import annotations

import threading


class FrameClock:
  STALE_S = 2.0
  MAX_DT = 0.1
  PERIOD_GAIN = 0.02
  LEAD_GAIN = 0.2
  MAX_DEPTH = 6
  CONTINUOUS_PERIODS = 2.5
  SLIP_PERIODS = 0.6
  INFLIGHT_S = 1.0

  def __init__(self, period: float = 1.0 / 60.0):
    self.nominal = period
    self.period = period
    self.vblank: float | None = None
    self.lead: float | None = None
    self.cold_lead: float | None = None
    self.display: float | None = None
    self.frame_dt = period
    self.slips = 0
    self._prev_begun: float | None = None
    self._prev_presented = False
    self._shift_total = 0.0
    self._pending = 0.0
    self._bias = 0.0
    self._inflight: dict[float, tuple[float, float, bool]] = {}
    self._lock = threading.Lock()

  def flipped(self, t: float, fresh: bool = True, begun: float | None = None) -> None:
    with self._lock:
      stamp = self._inflight.pop(begun, None) if begun is not None else None
      if not fresh:
        return
      if self.vblank is not None and t > self.vblank:
        n = round((t - self.vblank) / self.period)
        if 1 <= n <= 8:
          est = (t - self.vblank) / n
          if abs(est - self.nominal) < 0.1 * self.nominal:
            self.period += (est - self.period) * self.PERIOD_GAIN
      if self.vblank is None or t >= self.vblank:
        self.vblank = t
      if begun is None or stamp is None:
        return
      predicted, shift_then, cold = stamp
      lead = t - begun
      if 0.0 < lead < self.MAX_DEPTH * self.period:
        if cold:
          self.cold_lead = lead if self.cold_lead is None else self.cold_lead + (lead - self.cold_lead) * self.LEAD_GAIN
        else:
          self.lead = lead if self.lead is None else self.lead + (lead - self.lead) * self.LEAD_GAIN
      if cold:
        return
      err = t - (predicted + self._shift_total - shift_then) - self._bias
      if not self._pending and abs(err) > self.SLIP_PERIODS * self.period:
        step = round(err / self.period) * self.period
        if step > 0:
          self.slips += 1
          self._pending = step
        else:
          self._bias += step

  def end(self, presented: bool) -> None:
    self._prev_presented = presented

  def begin(self, now: float) -> float:
    with self._lock:
      vblank, period = self.vblank, self.period
      prev = self.display
      continuous = (prev is not None and vblank is not None and self._prev_presented and self._prev_begun is not None
                    and now - self._prev_begun < self.CONTINUOUS_PERIODS * period)
      lead = self.lead if continuous or self.cold_lead is None else self.cold_lead
      if continuous:
        shift, self._pending = self._pending, 0.0
        self._shift_total += shift
        display = prev + period + shift
      elif vblank is None or lead is None or now - vblank > self.STALE_S:
        display = now + (lead or 0.0)
        self._pending = self._bias = 0.0
      else:
        display = vblank + round((now + lead - vblank) / period) * period
        self._pending = self._bias = 0.0
      if prev is not None and display < prev + 0.5 * period:
        display = prev + 0.5 * period if continuous else prev + period
      self._inflight[now] = (display, self._shift_total, not continuous)
      if len(self._inflight) > 8:
        cutoff = now - self.INFLIGHT_S
        for k in [k for k in self._inflight if k < cutoff]:
          del self._inflight[k]
      dt = period if prev is None else min(max(display - prev, 0.0), self.MAX_DT)
      self.display, self.frame_dt, self._prev_begun = display, dt or period, now
      return display
