"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

from __future__ import annotations

import abc
import math
import os
import raylib_nb as rl
from enum import IntEnum
from typing import TypeVar
from collections.abc import Callable
from iqpilot.common.filter_simple import BounceFilter, FirstOrderFilter
from iqpilot.system.ui.lib.application import gui_app, MousePos, MAX_TOUCH_SLOTS, MouseEvent

W = TypeVar('W', bound='Widget')

RETAIN = os.environ.get("IQ_SOFT_UI_RETAIN", "1") not in ("0", "", "false", "False")
_device = None
_device_unavailable = False


def device_awake() -> bool:
  global _device, _device_unavailable
  if _device is None:
    if _device_unavailable:
      return True
    try:
      from iqpilot.talos.ui.ui_state import device
      _device = device
    except ModuleNotFoundError:
      _device_unavailable = True
      return True
    except Exception:
      return True
  return _device.awake


class DialogResult(IntEnum):
  CANCEL = 0
  CONFIRM = 1
  NO_ACTION = -1


class Widget(abc.ABC):
  def __init__(self):
    self._rect: rl.Rectangle = rl.Rectangle(0, 0, 0, 0)
    self._parent_rect: rl.Rectangle | None = None
    self.__is_pressed = [False] * MAX_TOUCH_SLOTS
    self.__tracking_is_pressed = [False] * MAX_TOUCH_SLOTS
    self._enabled: bool | Callable[[], bool] = True
    self._is_visible: bool | Callable[[], bool] = True
    self._touch_valid_callback: Callable[[], bool] | None = None
    self._click_callback: Callable[[], None] | None = None
    self._multi_touch = False
    self.__was_awake = True
    self._children: list[Widget] = []
    self._click_delay: float | None = None
    self._click_release_time: float | None = None
    self._retained: dict = {}

  def render_key(self):
    return None

  def _retain(self, slot: str, key, draw) -> None:
    mark = rl.rec_mark() if RETAIN and key is not None and hasattr(rl, "rec_mark") else None
    if mark is None:
      draw()
      return
    held = self._retained.get(slot)
    if held is not None and held[0] == key:
      rl.rec_splice(held[1])
      return
    draw()
    self._retained[slot] = (key, rl.rec_since(mark))

  def _child(self, widget: W) -> W:
    assert widget not in self._children
    self._children.append(widget)
    return widget

  @property
  def rect(self) -> rl.Rectangle:
    return self._rect

  def set_rect(self, rect: rl.Rectangle) -> None:
    changed = (self._rect.x != rect.x or self._rect.y != rect.y or
               self._rect.width != rect.width or self._rect.height != rect.height)
    self._rect = rect
    if changed:
      self._update_layout_rects()

  def set_parent_rect(self, parent_rect: rl.Rectangle) -> None:
    self._parent_rect = parent_rect

  @property
  def is_pressed(self) -> bool:
    return any(self.__is_pressed) or self._click_release_time is not None

  @property
  def enabled(self) -> bool:
    return self._enabled() if callable(self._enabled) else self._enabled

  def set_enabled(self, enabled: bool | Callable[[], bool]) -> None:
    self._enabled = enabled

  @property
  def is_visible(self) -> bool:
    return self._is_visible() if callable(self._is_visible) else self._is_visible

  def set_visible(self, visible: bool | Callable[[], bool]) -> None:
    self._is_visible = visible

  def set_click_callback(self, click_callback: Callable[[], None] | None) -> None:
    self._click_callback = click_callback

  def set_touch_valid_callback(self, touch_callback: Callable[[], bool]) -> None:
    self._touch_valid_callback = touch_callback

  def _touch_valid(self) -> bool:
    return self._touch_valid_callback() if self._touch_valid_callback else True

  def set_position(self, x: float, y: float) -> None:
    changed = (self._rect.x != x or self._rect.y != y)
    self._rect = rl.Rectangle(x, y, self._rect.width, self._rect.height)
    if changed:
      self._update_layout_rects()

  @property
  def _hit_rect(self) -> rl.Rectangle:
    if self._parent_rect is None:
      return self._rect
    return rl.get_collision_rec(self._rect, self._parent_rect)

  def render(self, rect: rl.Rectangle | None = None) -> bool | int | None:
    if rect is not None:
      self.set_rect(rect)

    if self._click_release_time is not None and rl.get_time() >= self._click_release_time:
      self._click_release_time = None

    self._update_state()

    if not self.is_visible:
      return None

    self._layout()
    key = self.render_key() if RETAIN else None
    if key is not None:
      rect_ = self._rect
      full = (rect_.x, rect_.y, rect_.width, rect_.height, key)
      held = self._retained.get("")
      if held is not None and held[0] == full and hasattr(rl, "rec_mark") and rl.rec_mark() is not None:
        rl.rec_splice(held[1])
        ret = held[2]
        for child in self._children:
          child._retained_input()
      else:
        mark = rl.rec_mark() if hasattr(rl, "rec_mark") else None
        ret = self._render(self._rect)
        if mark is not None:
          self._retained[""] = (full, rl.rec_since(mark), ret)
    else:
      ret = self._render(self._rect)

    if self.enabled and self.__was_awake:
      self._process_mouse_events()
    else:
      self.__is_pressed = [False] * MAX_TOUCH_SLOTS
      self.__tracking_is_pressed = [False] * MAX_TOUCH_SLOTS

    self.__was_awake = device_awake()

    return ret

  def input_only(self, rect: rl.Rectangle | None = None, draw: Callable[[], None] | None = None) -> None:
    if rect is not None:
      self.set_rect(rect)
    if self._click_release_time is not None and rl.get_time() >= self._click_release_time:
      self._click_release_time = None
    self._update_state()
    if draw is not None and self.is_visible:
      draw()
    self._retained_input()

  def _retained_input(self) -> None:
    if not self.is_visible:
      return
    if self.enabled and self.__was_awake:
      self._process_mouse_events()
    else:
      self.__is_pressed = [False] * MAX_TOUCH_SLOTS
      self.__tracking_is_pressed = [False] * MAX_TOUCH_SLOTS
    self.__was_awake = device_awake()
    for child in self._children:
      child._retained_input()

  def _process_mouse_events(self) -> None:
    hit_rect = self._hit_rect
    touch_valid = self._touch_valid()

    for mouse_event in gui_app.mouse_events:
      if not self._multi_touch and mouse_event.slot != 0:
        continue

      mouse_in_rect = rl.check_collision_point_rec(rl.Vector2(mouse_event.pos.x, mouse_event.pos.y), hit_rect)
      if mouse_event.left_pressed and touch_valid:
        if mouse_in_rect:
          self._handle_mouse_press(mouse_event.pos)
          self.__is_pressed[mouse_event.slot] = True
          self.__tracking_is_pressed[mouse_event.slot] = True
          self._handle_mouse_event(mouse_event)

      elif not touch_valid:
        self.__is_pressed[mouse_event.slot] = False
        self.__tracking_is_pressed[mouse_event.slot] = False

      elif mouse_event.left_released:
        self._handle_mouse_event(mouse_event)
        if self.__is_pressed[mouse_event.slot] and mouse_in_rect:
          self._handle_mouse_release(mouse_event.pos)
        self.__is_pressed[mouse_event.slot] = False
        self.__tracking_is_pressed[mouse_event.slot] = False

      elif mouse_in_rect:
        if self.__tracking_is_pressed[mouse_event.slot]:
          self.__is_pressed[mouse_event.slot] = True
          self._handle_mouse_event(mouse_event)

      elif not mouse_in_rect:
        self.__is_pressed[mouse_event.slot] = False
        self._handle_mouse_event(mouse_event)

  def _layout(self) -> None:
    pass

  def _update_state(self):
    pass

  @abc.abstractmethod
  def _render(self, rect: rl.Rectangle) -> bool | int | None:
    pass

  def _update_layout_rects(self) -> None:
    pass

  def _handle_mouse_press(self, mouse_pos: MousePos) -> None:
    pass

  def _handle_mouse_release(self, mouse_pos: MousePos) -> None:
    if self._click_delay is not None:
      self._click_release_time = rl.get_time() + self._click_delay
    if self._click_callback:
      self._click_callback()

  def _handle_mouse_event(self, mouse_event: MouseEvent) -> None:
    pass

  def show_event(self):
    for child in self._children:
      child.show_event()

  def hide_event(self):
    for child in self._children:
      child.hide_event()

  def dismiss(self, callback: Callable[[], None] | None = None):
    gui_app.pop_widget()
    if callback is not None:
      callback()


SWIPE_AWAY_THRESHOLD = 80
START_DISMISSING_THRESHOLD = 40
BLOCK_SWIPE_AWAY_THRESHOLD = 60

NAV_BAR_MARGIN = 6
NAV_BAR_WIDTH = 205
NAV_BAR_HEIGHT = 8
EDGE_SHADOW_HEIGHT = 20

DISMISS_PUSH_OFFSET = 50 + NAV_BAR_MARGIN + NAV_BAR_HEIGHT
DISMISS_TIME_SECONDS = 1.5


class NavBar(Widget):
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, NAV_BAR_WIDTH, NAV_BAR_HEIGHT))
    self._alpha = 1.0
    self._alpha_filter = FirstOrderFilter(1.0, 0.1, 1 / gui_app.target_fps)
    self._fade_time = 0.0

  def set_alpha(self, alpha: float) -> None:
    self._alpha = alpha
    self._fade_time = rl.get_time()

  def show_event(self):
    super().show_event()
    self._alpha = 1.0
    self._alpha_filter.x = 1.0
    self._fade_time = rl.get_time()

  def _render(self, _):
    if rl.get_time() - self._fade_time > DISMISS_TIME_SECONDS:
      self._alpha = 0.0
    alpha = self._alpha_filter.update(self._alpha)

    rl.draw_rectangle_rounded(self._rect, 1.0, 6, rl.Color(255, 255, 255, int(255 * 0.9 * alpha)))
    rl.draw_rectangle_rounded_lines_ex(self._rect, 1.0, 6, 2, rl.Color(0, 0, 0, int(255 * 0.3 * alpha)))


class NavWidget(Widget, abc.ABC):
  BACK_TOUCH_AREA_PERCENTAGE = 0.65

  def __init__(self):
    super().__init__()
    self._back_callback: Callable[[], None] | None = None
    self._back_button_start_pos: MousePos | None = None
    self._swiping_away = False
    self._can_swipe_away = True

    self._pos_filter = BounceFilter(0.0, 0.1, 1 / gui_app.target_fps, bounce=1)
    self._playing_dismiss_animation = False
    self._trigger_animate_in = False
    self._back_enabled: bool | Callable[[], bool] = True
    self._nav_bar = NavBar()

    self._nav_bar_y_filter = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)

    self._set_up = False

  @property
  def back_enabled(self) -> bool:
    return self._back_enabled() if callable(self._back_enabled) else self._back_enabled

  def set_back_callback(self, callback: Callable[[], None]) -> None:
    self._back_callback = callback

  def covers_below(self) -> bool:
    return (self._rect.y < 1.0
            and self._back_button_start_pos is None
            and not self._playing_dismiss_animation
            and abs(self._pos_filter.velocity.x) < 0.5)

  def settle_to_top(self) -> None:
    self._pos_filter.x = 0.0
    self._pos_filter.velocity.x = 0.0
    self._back_button_start_pos = None
    self._swiping_away = False
    self._playing_dismiss_animation = False
    self.set_position(self._rect.x, 0.0)

  def _handle_mouse_event(self, mouse_event: MouseEvent) -> None:
    super()._handle_mouse_event(mouse_event)

    if not self.back_enabled:
      self._back_button_start_pos = None
      self._swiping_away = False
      self._can_swipe_away = True
      return

    if mouse_event.left_pressed:
      self._pos_filter.update_alpha(0.04)
      in_dismiss_area = mouse_event.pos.y < self._rect.height * self.BACK_TOUCH_AREA_PERCENTAGE

      scroller_at_top = False
      vertical_scroller = False
      if hasattr(self, '_scroller'):
        scroller_at_top = self._scroller.scroll_panel.get_offset() >= -20 and not self._scroller._horizontal
        vertical_scroller = not self._scroller._horizontal
      elif hasattr(self, '_scroll_panel'):
        scroller_at_top = self._scroll_panel.get_offset() >= -20 and not self._scroll_panel._horizontal
        vertical_scroller = not self._scroll_panel._horizontal

      if (not vertical_scroller and in_dismiss_area) or scroller_at_top:
        self._can_swipe_away = True
        self._back_button_start_pos = mouse_event.pos

    elif mouse_event.left_down:
      if self._back_button_start_pos is not None:
        horizontal_movement = abs(mouse_event.pos.x - self._back_button_start_pos.x) > BLOCK_SWIPE_AWAY_THRESHOLD
        upward_movement = mouse_event.pos.y - self._back_button_start_pos.y < -BLOCK_SWIPE_AWAY_THRESHOLD
        if not self._swiping_away and (horizontal_movement or upward_movement):
          self._can_swipe_away = False
          self._back_button_start_pos = None

        if self._can_swipe_away:
          if mouse_event.pos.y - self._back_button_start_pos.y > START_DISMISSING_THRESHOLD:
            self._swiping_away = True

    elif mouse_event.left_released:
      self._pos_filter.update_alpha(0.1)
      if self._back_button_start_pos is not None:
        if mouse_event.pos.y - self._back_button_start_pos.y > SWIPE_AWAY_THRESHOLD:
          self._playing_dismiss_animation = True

      self._back_button_start_pos = None
      self._swiping_away = False

  def _update_state(self):
    super()._update_state()

    if not self._set_up:
      self._set_up = True
      if hasattr(self, '_scroller'):
        original_enabled = self._scroller._enabled
        self._scroller.set_enabled(lambda: self.enabled and not self._swiping_away and (original_enabled() if callable(original_enabled) else
                                                                                        original_enabled))
      elif hasattr(self, '_scroll_panel'):
        original_enabled = self._scroll_panel.enabled
        self._scroll_panel.set_enabled(lambda: self.enabled and not self._swiping_away and (original_enabled() if callable(original_enabled) else
                                                                                            original_enabled))

    if self._trigger_animate_in:
      self._pos_filter.x = self._rect.height
      self._nav_bar_y_filter.x = -NAV_BAR_MARGIN - NAV_BAR_HEIGHT
      self._trigger_animate_in = False

    new_y = 0.0

    if not self.enabled:
      self._back_button_start_pos = None

    if self._back_button_start_pos is not None:
      last_mouse_event = gui_app.last_mouse_event
      new_y = max(last_mouse_event.pos.y - self._back_button_start_pos.y, 0)
      if new_y < SWIPE_AWAY_THRESHOLD:
        new_y /= 2

    if self._swiping_away:
      self._nav_bar.set_alpha(1.0)

    if self._playing_dismiss_animation:
      new_y = self._rect.height + DISMISS_PUSH_OFFSET

    new_y = round(self._pos_filter.update(new_y))
    if abs(new_y) < 1 and self._pos_filter.velocity.x == 0.0:
      new_y = self._pos_filter.x = 0.0

    if new_y > self._rect.height + DISMISS_PUSH_OFFSET - 10:
      if self._back_callback is not None:
        self._back_callback()

      self._playing_dismiss_animation = False
      self._back_button_start_pos = None
      self._swiping_away = False

    self.set_position(self._rect.x, new_y)

  def render(self, rect: rl.Rectangle | None = None) -> bool | int | None:
    ret = super().render(rect)

    if self.back_enabled:
      bar_x = self._rect.x + (self._rect.width - self._nav_bar.rect.width) / 2
      if self._back_button_start_pos is not None or self._playing_dismiss_animation:
        self._nav_bar_y_filter.x = NAV_BAR_MARGIN + self._pos_filter.x
      else:
        self._nav_bar_y_filter.update(NAV_BAR_MARGIN)

      self._nav_bar.set_position(bar_x, round(self._nav_bar_y_filter.x))
      self._nav_bar.render()

      if self._rect.y > 0:
        shadow_height = EDGE_SHADOW_HEIGHT
        shadow_y = max(math.floor(self._rect.y) - shadow_height, 0)
        if shadow_y > 0:
          rl.draw_rectangle(int(self._rect.x), 0, int(self._rect.width), shadow_y, rl.BLACK)
        rl.draw_rectangle_gradient_v(int(self._rect.x), shadow_y,
                                     int(self._rect.width), shadow_height + 1,
                                     rl.BLANK, rl.Color(0, 0, 0, 204))

    return ret

  def show_event(self):
    super().show_event()
    self._trigger_animate_in = True
    self._nav_bar.show_event()
