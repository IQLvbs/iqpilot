import math
import os
from collections import deque
from collections.abc import Callable
from typing import cast
from iqpilot.system.hardware import TICI
import raylib_nb as rl
from enum import Enum, IntEnum
from iqpilot.system.ui.lib.application import gui_app, MouseEvent
from iqpilot.common.filter_simple import FirstOrderFilter

LEGACY_MOUSE_WHEEL_SCROLL_SPEED = 50
LEGACY_BOUNCE_RETURN_RATE = 5
LEGACY_MIN_VELOCITY = 2
LEGACY_MIN_VELOCITY_FOR_CLICKING = 2 * 60
LEGACY_DRAG_THRESHOLD = 12
LEGACY_MAX_FLING_STEP = 0.05


class LegacyScrollState(IntEnum):
  IDLE = 0
  DRAGGING_CONTENT = 1


class GuiScrollPanel:
  def __init__(self):
    self._scroll_state: LegacyScrollState = LegacyScrollState.IDLE
    self._last_mouse_y: float = 0.0
    self._start_mouse_y: float = 0.0
    self._offset_filter_y = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)
    self._velocity_filter_y = FirstOrderFilter(0.0, 0.05, 1 / gui_app.target_fps)
    self._last_drag_time: float = 0.0

  def update(self, bounds: rl.Rectangle, content: rl.Rectangle) -> float:
    for mouse_event in gui_app.mouse_events:
      if mouse_event.slot == 0:
        self._handle_mouse_event(mouse_event, bounds, content)

    self._update_state(bounds, content)

    return float(self._offset_filter_y.x)

  def _update_state(self, bounds: rl.Rectangle, content: rl.Rectangle):
    wheel = rl.get_mouse_wheel_move()
    if wheel and rl.check_collision_point_rec(rl.get_mouse_position(), bounds):
      self._offset_filter_y.x += wheel * LEGACY_MOUSE_WHEEL_SCROLL_SPEED

    max_scroll_distance = max(0, content.height - bounds.height)
    if self._scroll_state == LegacyScrollState.IDLE:
      above_bounds, below_bounds = self._check_bounds(bounds, content)

      dt = min(rl.get_frame_time() or 1.0 / gui_app.target_fps, LEGACY_MAX_FLING_STEP)

      if abs(self._velocity_filter_y.x) > LEGACY_MIN_VELOCITY:
        friction = math.exp(-LEGACY_BOUNCE_RETURN_RATE * dt)
        self._velocity_filter_y.x *= friction ** 2 if (above_bounds or below_bounds) else friction
      else:
        self._velocity_filter_y.x = 0.0

      if above_bounds or below_bounds:
        if above_bounds:
          self._offset_filter_y.update(0)
        else:
          self._offset_filter_y.update(-max_scroll_distance)

      self._offset_filter_y.x += self._velocity_filter_y.x * dt

    elif self._scroll_state == LegacyScrollState.DRAGGING_CONTENT:
      if not len(gui_app.mouse_events):
        self._velocity_filter_y.update(0.0)

    if abs(self._offset_filter_y.x) < 1e-2:
      self._offset_filter_y.x = 0.0
    elif abs(self._offset_filter_y.x + max_scroll_distance) < 1e-2:
      self._offset_filter_y.x = -max_scroll_distance

  def _handle_mouse_event(self, mouse_event: MouseEvent, bounds: rl.Rectangle, content: rl.Rectangle):
    if self._scroll_state == LegacyScrollState.IDLE:
      if rl.check_collision_point_rec(rl.Vector2(mouse_event.pos.x, mouse_event.pos.y), bounds):
        if mouse_event.left_pressed:
          self._start_mouse_y = mouse_event.pos.y
          if abs(self._velocity_filter_y.x) > LEGACY_MIN_VELOCITY_FOR_CLICKING:
            self._scroll_state = LegacyScrollState.DRAGGING_CONTENT
            self._velocity_filter_y.initialized = False

        if mouse_event.left_down:
          if abs(mouse_event.pos.y - self._start_mouse_y) > LEGACY_DRAG_THRESHOLD:
            self._scroll_state = LegacyScrollState.DRAGGING_CONTENT
            self._velocity_filter_y.initialized = False

    elif self._scroll_state == LegacyScrollState.DRAGGING_CONTENT:
      if mouse_event.left_released:
        self._scroll_state = LegacyScrollState.IDLE
      else:
        delta_y = mouse_event.pos.y - self._last_mouse_y
        above_bounds, below_bounds = self._check_bounds(bounds, content)
        if above_bounds or below_bounds:
          delta_y /= 3

        self._offset_filter_y.x += delta_y

        dt = mouse_event.t - self._last_drag_time
        if dt > 0:
          drag_velocity = delta_y / dt
          self._velocity_filter_y.update(drag_velocity)

    self._last_drag_time = mouse_event.t
    self._last_mouse_y = mouse_event.pos.y

  def _check_bounds(self, bounds: rl.Rectangle, content: rl.Rectangle) -> tuple[bool, bool]:
    max_scroll_distance = max(0, content.height - bounds.height)
    above_bounds = self._offset_filter_y.x > 0
    below_bounds = self._offset_filter_y.x < -max_scroll_distance
    return above_bounds, below_bounds

  def is_touch_valid(self):
    return self._scroll_state == LegacyScrollState.IDLE and abs(self._velocity_filter_y.x) < LEGACY_MIN_VELOCITY_FOR_CLICKING

  def set_offset(self, position: float) -> None:
    self._offset_filter_y.x = position
    self._velocity_filter_y.x = 0.0
    self._scroll_state = LegacyScrollState.IDLE

  @property
  def offset(self) -> float:
    return float(self._offset_filter_y.x)


MIN_VELOCITY = 10
MIN_VELOCITY_FOR_CLICKING = 2 * 60
MIN_DRAG_PIXELS = 12
AUTO_SCROLL_TC_SNAP = 0.025
AUTO_SCROLL_TC = 0.18
BOUNCE_RETURN_RATE = 10.0
REJECT_DECELERATION_FACTOR = 3
MAX_SPEED = 10000.0
FLING_VELOCITY_SAMPLES = 6

DEBUG = os.getenv("DEBUG_SCROLL", "0") == "1"


def fit_velocity(samples: deque[tuple[float, float]]) -> float:
  if len(samples) < 2:
    return 0.0
  mean_t = sum(t for t, _ in samples) / len(samples)
  mean_pos = sum(pos for _, pos in samples) / len(samples)
  var_t = sum((t - mean_t) ** 2 for t, _ in samples)
  if var_t == 0.0:
    return 0.0
  return sum((t - mean_t) * (pos - mean_pos) for t, pos in samples) / var_t


class ScrollState(Enum):
  STEADY = 0
  PRESSED = 1
  MANUAL_SCROLL = 2
  AUTO_SCROLL = 3


class GuiScrollPanel2:
  def __init__(self, horizontal: bool = True, handle_out_of_bounds: bool = True) -> None:
    self._horizontal = horizontal
    self._handle_out_of_bounds = handle_out_of_bounds
    self._AUTO_SCROLL_TC = AUTO_SCROLL_TC_SNAP if not self._handle_out_of_bounds else AUTO_SCROLL_TC
    self._state = ScrollState.STEADY
    self._offset: rl.Vector2 = rl.Vector2(0, 0)
    self._initial_click_event: MouseEvent | None = None
    self._previous_mouse_event: MouseEvent | None = None
    self._velocity = 0.0
    self._velocity_buffer: deque[float] = deque(maxlen=12 if TICI else 6)
    self._position_buffer: deque[tuple[float, float]] = deque(maxlen=FLING_VELOCITY_SAMPLES)
    self._enabled: bool | Callable[[], bool] = True

  def set_enabled(self, enabled: bool | Callable[[], bool]) -> None:
    self._enabled = enabled

  @property
  def enabled(self) -> bool:
    return self._enabled() if callable(self._enabled) else self._enabled

  def update(self, bounds: rl.Rectangle, content_size: float) -> float:
    if DEBUG:
      print('Old state:', self._state)

    bounds_size = bounds.width if self._horizontal else bounds.height

    for mouse_event in gui_app.mouse_events:
      if mouse_event.slot == 0:
        self._handle_mouse_event(mouse_event, bounds, bounds_size, content_size)
        self._previous_mouse_event = mouse_event

    self._update_state(bounds_size, content_size)

    if DEBUG:
      print('Velocity:', self._velocity)
      print('Offset X:', self._offset.x, 'Y:', self._offset.y)
      print('New state:', self._state)
      print()
    return self.get_offset()

  def _get_offset_bounds(self, bounds_size: float, content_size: float) -> tuple[float, float]:
    return 0.0, min(0.0, bounds_size - content_size)

  def _update_state(self, bounds_size: float, content_size: float) -> None:
    if self._state == ScrollState.AUTO_SCROLL:
      max_offset, min_offset = self._get_offset_bounds(bounds_size, content_size)
      out_of_bounds = self.get_offset() > max_offset or self.get_offset() < min_offset
      if out_of_bounds and self._handle_out_of_bounds:
        target = max_offset if self.get_offset() > max_offset else min_offset

        dt = rl.get_frame_time() or 1e-6
        factor = 1.0 - math.exp(-BOUNCE_RETURN_RATE * dt)

        dist = target - self.get_offset()
        self.set_offset(self.get_offset() + dist * factor)
        self._velocity *= (1.0 - factor)

        if abs(dist) < 1 and abs(self._velocity) < MIN_VELOCITY:
          self.set_offset(target)
          self._velocity = 0.0
          self._state = ScrollState.STEADY

      elif abs(self._velocity) < MIN_VELOCITY:
        self._velocity = 0.0
        self._state = ScrollState.STEADY

      dt = rl.get_frame_time()
      self.set_offset(self.get_offset() + self._velocity * dt)
      alpha = 1 - (dt / (self._AUTO_SCROLL_TC + dt))
      self._velocity *= alpha

  def _handle_mouse_event(self, mouse_event: MouseEvent, bounds: rl.Rectangle, bounds_size: float,
                          content_size: float) -> None:
    max_offset, min_offset = self._get_offset_bounds(bounds_size, content_size)
    out_of_bounds = self.get_offset() > max_offset or self.get_offset() < min_offset
    if DEBUG:
      print('Mouse event:', mouse_event)

    mouse_pos = self._get_mouse_pos(mouse_event)

    if not self.enabled:
      self._state = ScrollState.STEADY
      self._velocity = 0.0
      self._velocity_buffer.clear()
      self._position_buffer.clear()

    elif self._state == ScrollState.STEADY:
      if rl.check_collision_point_rec(rl.Vector2(mouse_event.pos.x, mouse_event.pos.y), bounds):
        if mouse_event.left_pressed:
          self._state = ScrollState.PRESSED
          self._initial_click_event = mouse_event

    elif self._state == ScrollState.PRESSED:
      initial_click_pos = self._get_mouse_pos(cast(MouseEvent, self._initial_click_event))
      diff = abs(mouse_pos - initial_click_pos)
      if mouse_event.left_released:
        if out_of_bounds:
          self._state = ScrollState.AUTO_SCROLL
        elif diff <= MIN_DRAG_PIXELS:
          self._state = ScrollState.STEADY
        else:
          self._state = ScrollState.MANUAL_SCROLL
      elif diff > MIN_DRAG_PIXELS:
        self._state = ScrollState.MANUAL_SCROLL

    elif self._state == ScrollState.MANUAL_SCROLL:
      if mouse_event.left_released:
        high_decel = False
        if len(self._velocity_buffer) > 2:
          abs_velocity_buffer = [(abs(v), i) for i, v in enumerate(self._velocity_buffer)]
          max_idx = max(abs_velocity_buffer[:len(abs_velocity_buffer) // 2])[1]
          min_idx = min(abs_velocity_buffer)[1]
          if DEBUG:
            print('min_idx:', min_idx, 'max_idx:', max_idx, 'velocity buffer:', self._velocity_buffer)
          if (abs(self._velocity_buffer[min_idx]) * REJECT_DECELERATION_FACTOR < abs(self._velocity_buffer[max_idx]) and
              max_idx < min_idx):
            if DEBUG:
              print('deceleration too high, going to STEADY')
            high_decel = True

        self._velocity = max(-MAX_SPEED, min(MAX_SPEED, fit_velocity(self._position_buffer)))
        low_speed = abs(self._velocity) <= MIN_VELOCITY_FOR_CLICKING * 1.5

        if out_of_bounds or not (high_decel or low_speed):
          self._state = ScrollState.AUTO_SCROLL
        else:
          self._velocity = 0.0
          self._state = ScrollState.STEADY
        self._velocity_buffer.clear()
        self._position_buffer.clear()
      else:
        previous_mouse_pos = self._get_mouse_pos(cast(MouseEvent, self._previous_mouse_event))
        delta_x = mouse_pos - previous_mouse_pos
        delta_t = max((mouse_event.t - cast(MouseEvent, self._previous_mouse_event).t), 1e-6)
        self._velocity = delta_x / delta_t
        self._velocity = max(-MAX_SPEED, min(MAX_SPEED, self._velocity))
        self._velocity_buffer.append(delta_x)

        if len(self._position_buffer) == 0:
          self._position_buffer.append((cast(MouseEvent, self._previous_mouse_event).t, previous_mouse_pos))
        self._position_buffer.append((mouse_event.t, mouse_pos))

        if out_of_bounds:
          delta_x *= 0.25

        current_offset = self._offset.x if self._horizontal else self._offset.y
        self.set_offset(current_offset + delta_x)

    elif self._state == ScrollState.AUTO_SCROLL:
      if mouse_event.left_pressed:
        if abs(self._velocity) <= MIN_VELOCITY_FOR_CLICKING:
          self._state = ScrollState.PRESSED
          self._initial_click_event = mouse_event
        else:
          self._state = ScrollState.MANUAL_SCROLL
          self._velocity = 0.0

  def _get_mouse_pos(self, mouse_event: MouseEvent) -> float:
    return mouse_event.pos.x if self._horizontal else mouse_event.pos.y

  def get_offset(self) -> float:
    return self._offset.x if self._horizontal else self._offset.y

  def set_offset(self, value: float) -> None:
    if self._horizontal:
      self._offset.x = value
    else:
      self._offset.y = value

  @property
  def state(self) -> ScrollState:
    return self._state

  def is_touch_valid(self) -> bool:
    return bool(self._state != ScrollState.MANUAL_SCROLL)
