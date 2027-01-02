from abc import abstractmethod

import raylib_nb as rl

from iqpilot.system.ui.lib.application import MouseEvent
from iqpilot.talos.ui.layouts.slide_plan import clamp, ease_emphasized, lerp
from iqpilot.system.ui.widgets import Widget


EDGE_SWIPE_ZONE = 80
EDGE_SWIPE_ARM_DISTANCE = 8
EDGE_SWIPE_BLOCK_VERTICAL = 60
EDGE_SWIPE_COMPLETE_FRACTION = 0.3
SWIPE_SETTLE_SECONDS = 0.16


class SwipeBackLayout(Widget):
  def __init__(self):
    super().__init__()
    self._reset_swipe()
    self._swipe_settling = False
    self._swipe_settle_from = 0.0
    self._swipe_settle_to = 0.0
    self._swipe_settle_t = 0.0
    self._swipe_completing = False

  @abstractmethod
  def _can_swipe_back(self) -> bool:
    ...

  def _reset_swipe(self):
    self._swipe_start_pos = None
    self._swipe_active = False
    self._swipe_blocked = False
    self._swipe_dx = 0.0

  def _handle_mouse_event(self, mouse_event: MouseEvent) -> None:
    super()._handle_mouse_event(mouse_event)

    if self._swipe_settling:
      return

    if mouse_event.slot != 0 or not self._can_swipe_back():
      self._reset_swipe()
      return

    if mouse_event.left_pressed:
      self._reset_swipe()
      if mouse_event.pos.x - self._rect.x <= EDGE_SWIPE_ZONE:
        self._swipe_start_pos = mouse_event.pos

    elif self._swipe_start_pos is not None:
      if mouse_event.left_down:
        dx = mouse_event.pos.x - self._swipe_start_pos.x
        dy = abs(mouse_event.pos.y - self._swipe_start_pos.y)
        if not self._swipe_active and not self._swipe_blocked:
          if dy > EDGE_SWIPE_BLOCK_VERTICAL and dy > dx:
            self._swipe_blocked = True
          elif dx > EDGE_SWIPE_ARM_DISTANCE:
            self._swipe_active = True
        if self._swipe_active:
          self._swipe_dx = max(0.0, dx)

      elif mouse_event.left_released:
        if self._swipe_active:
          complete = self._swipe_dx > self._rect.width * EDGE_SWIPE_COMPLETE_FRACTION
          self._begin_swipe_settle(complete)
        self._reset_swipe()

  def _begin_swipe_settle(self, complete: bool):
    self._swipe_settle_from = self._swipe_dx
    self._swipe_settle_to = self._rect.width if complete else 0.0
    self._swipe_completing = complete
    self._swipe_settle_t = 0.0
    self._swipe_settling = True

  def _advance_swipe_settle(self) -> bool:
    self._swipe_settle_t += rl.get_frame_time()
    p = clamp(self._swipe_settle_t / SWIPE_SETTLE_SECONDS)
    self._swipe_dx = lerp(self._swipe_settle_from, self._swipe_settle_to, 1.0 - pow(1.0 - p, 3.0))
    return p < 1.0
