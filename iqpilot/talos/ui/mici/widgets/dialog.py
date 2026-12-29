"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import abc
import math
import raylib_nb as rl
from collections.abc import Callable
from typing import cast
from iqpilot.system.ui.widgets import Widget, NavWidget
from iqpilot.system.ui.widgets.label import UnifiedLabel, gui_label
from iqpilot.system.ui.widgets.mici_keyboard import MiciKeyboard
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.system.ui.lib.text_measure import wrap_text
from iqpilot.system.ui.lib.application import gui_app, FontWeight, MousePos, MouseEvent, TextAlignment, TextAlignmentVertical
from iqpilot.system.ui.widgets.scroller import Scroller
from iqpilot.system.ui.widgets.slider import RedBigSlider, BigSlider
from iqpilot.common.filter_simple import FirstOrderFilter

DEBUG = False

PADDING = 20


WIDTH, HEIGHT = 112, 240


class SideButton(Widget):
  def __init__(self, btn_type: str):
    super().__init__()
    self.type = btn_type
    self.set_rect(rl.Rectangle(0, 0, WIDTH, HEIGHT))

    if btn_type not in ("check", "back"):
      btn_type = "back"
    btn_img_path = f"icons_mici/buttons/button_side_{btn_type}.png"
    btn_img_pressed_path = f"icons_mici/buttons/button_side_{btn_type}_pressed.png"
    self._txt_btn, self._txt_btn_back = gui_app.texture(btn_img_path, 100, 224), gui_app.texture(btn_img_pressed_path, 100, 224)

  def _render(self, _) -> bool:
    x = int(self._rect.x + 12)
    y = int(self._rect.y + (self._rect.height - self._txt_btn.height) / 2)
    rl.draw_texture(self._txt_btn if not self.is_pressed else self._txt_btn_back,
                    x, y, rl.WHITE)

    return False


class BigDialogBase(NavWidget, abc.ABC):
  def __init__(self, right_btn: str | None = None, right_btn_callback: Callable | None = None):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    self.set_back_callback(gui_app.pop_widget)

    self._right_btn = None
    if right_btn:
      def right_btn_callback_wrapper():
        gui_app.pop_widget()
        if right_btn_callback:
          right_btn_callback()

      self._right_btn = SideButton(right_btn)
      self._right_btn.set_click_callback(right_btn_callback_wrapper)
      self._right_btn._rect.x = self._rect.x + self._rect.width - self._right_btn._rect.width

  def _layout(self) -> None:
    rl.draw_rectangle_rec(rl.Rectangle(0, 0, gui_app.width, gui_app.height), rl.Color(8, 9, 10, 255))

  def _render(self, _):
    if self._right_btn:
      self._right_btn.set_position(self._right_btn._rect.x, self._rect.y)
      self._right_btn.render()


class BigDialog(BigDialogBase):
  def __init__(self,
               title: str,
               description: str,
               right_btn: str | None = None,
               right_btn_callback: Callable | None = None):
    super().__init__(right_btn, right_btn_callback)
    self._title = title
    self._description = description

  def _render(self, _):
    super()._render(_)

    max_width = self._rect.width - PADDING * 2
    if self._right_btn:
      max_width -= self._right_btn._rect.width

    title_wrapped = '\n'.join(wrap_text(gui_app.font(FontWeight.BOLD), self._title, 50, int(max_width)))
    title_size = measure_text_cached(gui_app.font(FontWeight.BOLD), title_wrapped, 50)
    text_x_offset = 0
    title_rect = rl.Rectangle(int(self._rect.x + text_x_offset + PADDING),
                              int(self._rect.y + PADDING),
                              int(max_width),
                              int(title_size.y))
    gui_label(title_rect, title_wrapped, 50, font_weight=FontWeight.BOLD,
              alignment=TextAlignment.CENTER)

    desc_wrapped = '\n'.join(wrap_text(gui_app.font(FontWeight.MEDIUM), self._description, 30, int(max_width)))
    desc_size = measure_text_cached(gui_app.font(FontWeight.MEDIUM), desc_wrapped, 30)
    desc_rect = rl.Rectangle(int(self._rect.x + text_x_offset + PADDING),
                             int(self._rect.y + self._rect.height / 3),
                             int(max_width),
                             int(desc_size.y))
    gui_label(desc_rect, desc_wrapped, 30, font_weight=FontWeight.MEDIUM,
              alignment=TextAlignment.CENTER)

class BigConfirmationDialogV2(BigDialogBase):
  def __init__(self, title: str, icon: str, red: bool = False,
               exit_on_confirm: bool = True,
               confirm_callback: Callable | None = None):
    super().__init__()
    self._confirm_callback = confirm_callback
    self._exit_on_confirm = exit_on_confirm

    icon_txt = gui_app.texture(icon, 64, 53)
    self._slider: BigSlider | RedBigSlider
    if red:
      self._slider = RedBigSlider(title, icon_txt, confirm_callback=self._on_confirm)
    else:
      self._slider = BigSlider(title, icon_txt, confirm_callback=self._on_confirm)
    self._slider.set_enabled(lambda: self.enabled and not self._swiping_away)

  def _on_confirm(self):
    if self._exit_on_confirm:
      gui_app.pop_widget()
    if self._confirm_callback:
      self._confirm_callback()

  def _update_state(self):
    super()._update_state()
    if self._swiping_away and not self._slider.confirmed:
      self._slider.reset()

  def _render(self, _):
    self._slider.render(self._rect)


class BigInputDialog(BigDialogBase):
  BACK_TOUCH_AREA_PERCENTAGE = 0.2
  BACKSPACE_RATE = 25
  TEXT_INPUT_SIZE = 35

  def __init__(self,
               hint: str,
               default_text: str = "",
               minimum_length: int = 1,
               confirm_callback: Callable[[str], None] | None = None):
    super().__init__(None, None)
    self._hint_label = UnifiedLabel(hint, font_size=35, text_color=rl.Color(255, 255, 255, int(255 * 0.35)),
                                    font_weight=FontWeight.MEDIUM)
    self._keyboard = MiciKeyboard()
    self._keyboard.set_text(default_text)
    self._keyboard.set_enabled(lambda: self.enabled)
    self._minimum_length = minimum_length

    self._backspace_held_time: float | None = None

    self._backspace_img = gui_app.texture("icons_mici/settings/keyboard/backspace.png", 42, 36)
    self._backspace_img_alpha = FirstOrderFilter(0, 0.05, 1 / gui_app.target_fps)

    self._enter_img = gui_app.texture("icons_mici/settings/keyboard/confirm.png", 42, 36)
    self._enter_img_alpha = FirstOrderFilter(0, 0.05, 1 / gui_app.target_fps)

    self._top_left_button_rect = rl.Rectangle(0, 0, 0, 0)
    self._top_right_button_rect = rl.Rectangle(0, 0, 0, 0)

    def confirm_callback_wrapper():
      text = self._keyboard.text()
      gui_app.pop_widget()
      if confirm_callback:
        confirm_callback(text)
    self._confirm_callback = confirm_callback_wrapper

  def _update_state(self):
    super()._update_state()

    last_mouse_event = gui_app.last_mouse_event
    mouse_pos = rl.Vector2(last_mouse_event.pos.x, last_mouse_event.pos.y)
    if last_mouse_event.left_down and rl.check_collision_point_rec(mouse_pos, self._top_right_button_rect) and self._backspace_img_alpha.x > 1:
      if self._backspace_held_time is None:
        self._backspace_held_time = rl.get_time()

      if rl.get_time() - self._backspace_held_time > 0.5:
        if gui_app.frame % round(gui_app.target_fps / self.BACKSPACE_RATE) == 0:
          self._keyboard.backspace()

    else:
      self._backspace_held_time = None

  def _render(self, _):
    text = self._keyboard.text()
    candidate_char = self._keyboard.get_candidate_character()
    text_size = measure_text_cached(gui_app.font(FontWeight.ROMAN), text + candidate_char or self._hint_label.text, self.TEXT_INPUT_SIZE)

    bg_block_margin = 5
    text_x = PADDING * 2 + self._enter_img.width + bg_block_margin
    text_field_rect = rl.Rectangle(text_x, int(self._rect.y + PADDING) - bg_block_margin,
                                   int(self._rect.width - text_x - PADDING * 2 - self._enter_img.width) - bg_block_margin * 2,
                                   int(text_size.y))

    if text_size.x > text_field_rect.width:
      text_x -= text_size.x - text_field_rect.width

    rl.begin_scissor_mode(int(text_field_rect.x), int(text_field_rect.y), int(text_field_rect.width), int(text_field_rect.height))
    rl.draw_text_ex(gui_app.font(FontWeight.ROMAN), text, rl.Vector2(text_x, text_field_rect.y), self.TEXT_INPUT_SIZE, 0, rl.WHITE)

    if candidate_char:
      candidate_char_size = measure_text_cached(gui_app.font(FontWeight.ROMAN), candidate_char, self.TEXT_INPUT_SIZE)
      rl.draw_text_ex(gui_app.font(FontWeight.ROMAN), candidate_char,
                      rl.Vector2(min(text_x + text_size.x, text_field_rect.x + text_field_rect.width) - candidate_char_size.x, text_field_rect.y),
                      self.TEXT_INPUT_SIZE, 0, rl.Color(255, 255, 255, 128))

    rl.end_scissor_mode()

    if text_size.x > text_field_rect.width:
      rl.draw_rectangle_gradient_h(int(text_field_rect.x), int(text_field_rect.y), 80, int(text_field_rect.height),
                                   rl.BLACK, rl.BLANK)

    if text:
      blink_alpha = (math.sin(rl.get_time() * 6) + 1) / 2
      cursor_x = min(text_x + text_size.x + 3, text_field_rect.x + text_field_rect.width)
      rl.draw_rectangle_rounded(rl.Rectangle(int(cursor_x), int(text_field_rect.y), 4, int(text_size.y)),
                                1, 4, rl.Color(255, 255, 255, int(255 * blink_alpha)))

    self._backspace_img_alpha.update(255 * bool(text))
    if self._backspace_img_alpha.x > 1:
      color = rl.Color(255, 255, 255, int(self._backspace_img_alpha.x))
      rl.draw_texture(self._backspace_img, int(self._rect.width - self._enter_img.width - 15), int(text_field_rect.y), color)

    if not text and self._hint_label.text and not candidate_char:
      self._hint_label.render(text_field_rect)

    self._top_left_button_rect = rl.Rectangle(self._rect.x, self._rect.y, text_field_rect.x, self._rect.height - self._keyboard.get_keyboard_height())
    self._top_right_button_rect = rl.Rectangle(text_field_rect.x + text_field_rect.width, self._rect.y,
                                               self._rect.width - (text_field_rect.x + text_field_rect.width), self._top_left_button_rect.height)

    self._enter_img_alpha.update(255 if (len(text) >= self._minimum_length) else 255 * 0.35)
    if self._enter_img_alpha.x > 1:
      color = rl.Color(255, 255, 255, int(self._enter_img_alpha.x))
      rl.draw_texture(self._enter_img, int(self._rect.x + 15), int(text_field_rect.y), color)

    self._keyboard.render(self._rect)

    if DEBUG:
      rl.draw_rectangle_lines_ex(text_field_rect, 1, rl.Color(100, 100, 100, 255))
      rl.draw_rectangle_lines_ex(self._top_right_button_rect, 1, rl.Color(0x12, 0x97, 0x91, 0xFF))
      rl.draw_rectangle_lines_ex(self._top_left_button_rect, 1, rl.Color(0x12, 0x97, 0x91, 0xFF))

  def _handle_mouse_press(self, mouse_pos: MousePos):
    super()._handle_mouse_press(mouse_pos)
    if rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._top_right_button_rect) and self._backspace_img_alpha.x > 254:
      self._keyboard.backspace()
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._top_left_button_rect) and self._enter_img_alpha.x > 254:
      self._confirm_callback()


class BigDialogOptionButton(Widget):
  HEIGHT = 64
  SELECTED_HEIGHT = 74

  def __init__(self, option: str):
    super().__init__()
    self.option = option
    self.set_rect(rl.Rectangle(0, 0, int(gui_app.width / 2 + 220), self.HEIGHT))

    self._selected = False

    self._label = UnifiedLabel(option, font_size=70, text_color=rl.Color(255, 255, 255, int(255 * 0.58)),
                               font_weight=FontWeight.DISPLAY_REGULAR, alignment_vertical=TextAlignmentVertical.MIDDLE,
                               scroll=True)

  def show_event(self):
    super().show_event()
    self._label.reset_scroll()

  def set_selected(self, selected: bool):
    self._selected = selected
    self._rect.height = self.SELECTED_HEIGHT if selected else self.HEIGHT

  def _render(self, _):
    if DEBUG:
      rl.draw_rectangle_lines_ex(self._rect, 1, rl.Color(0x12, 0x97, 0x91, 0xFF))

    if self._selected:
      self._label.set_font_size(self.SELECTED_HEIGHT)
      self._label.set_color(rl.Color(255, 255, 255, int(255 * 0.9)))
      self._label.set_font_weight(FontWeight.DISPLAY)
    else:
      self._label.set_font_size(self.HEIGHT)
      self._label.set_color(rl.Color(255, 255, 255, int(255 * 0.58)))
      self._label.set_font_weight(FontWeight.DISPLAY_REGULAR)

    self._label.render(self._rect)


class BigMultiOptionDialog(BigDialogBase):
  BACK_TOUCH_AREA_PERCENTAGE = 0.1

  def __init__(self, options: list[str], default: str | None,
               right_btn: str | None = 'check', right_btn_callback: Callable[[], None] | None = None):
    super().__init__(right_btn, right_btn_callback=right_btn_callback)
    self._options = options
    if default is not None:
      assert default in options

    self._default_option: str | None = default
    self._selected_option: str = self._default_option or (options[0] if len(options) > 0 else "")
    self._last_selected_option: str = self._selected_option

    self._can_click = True

    self._scroller = Scroller([], horizontal=False, pad_start=100, pad_end=100, spacing=0, snap_items=True)
    if self._right_btn is not None:
      self._scroller.set_enabled(lambda: not cast(Widget, self._right_btn).is_pressed)

    for option in options:
      self._scroller.add_widget(BigDialogOptionButton(option))

  def show_event(self):
    super().show_event()
    self._scroller.show_event()
    if self._default_option is not None:
      self._on_option_selected(self._default_option)

  def get_selected_option(self) -> str:
    return self._selected_option

  def _on_option_selected(self, option: str):
    y_pos = 0.0
    for btn in self._scroller._items:
      btn = cast(BigDialogOptionButton, btn)
      if btn.option == option:
        rect_center_y = self._rect.y + self._rect.height / 2
        if btn._selected:
          height = btn.rect.height
        else:
          btn_center_y = btn.rect.y + btn.rect.height / 2
          height_offset = BigDialogOptionButton.SELECTED_HEIGHT - BigDialogOptionButton.HEIGHT
          height = (BigDialogOptionButton.HEIGHT - height_offset) if rect_center_y < btn_center_y else BigDialogOptionButton.SELECTED_HEIGHT
        y_pos = rect_center_y - (btn.rect.y + height / 2)
        break

    self._scroller.scroll_to(-y_pos)

  def _selected_option_changed(self):
    pass

  def _handle_mouse_press(self, mouse_pos: MousePos):
    super()._handle_mouse_press(mouse_pos)
    self._can_click = True

  def _handle_mouse_event(self, mouse_event: MouseEvent) -> None:
    super()._handle_mouse_event(mouse_event)

    if not self._scroller.scroll_panel.is_touch_valid():
      self._can_click = False

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)

    if not self._can_click:
      return

    for btn in self._scroller._items:
      btn = cast(BigDialogOptionButton, btn)
      if btn.option == self._selected_option:
        self._on_option_selected(btn.option)
        break

  def _update_state(self):
    super()._update_state()

    center_y = self._rect.y + self._rect.height / 2
    closest_btn = (None, float('inf'))
    for btn in self._scroller._items:
      dist_y = abs((btn.rect.y + btn.rect.height / 2) - center_y)
      if dist_y < closest_btn[1]:
        closest_btn = (btn, dist_y)

    if closest_btn[0]:
      for btn in self._scroller._items:
        btn.set_selected(btn.option == closest_btn[0].option)
      self._selected_option = closest_btn[0].option

    if self._selected_option != self._last_selected_option:
      self._selected_option_changed()
      self._last_selected_option = self._selected_option

  def _render(self, _):
    super()._render(_)
    self._scroller.render(self._rect)
