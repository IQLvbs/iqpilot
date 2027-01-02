#!/usr/bin/env python3
from iqpilot.system.ui.soft.install import install as _install_soft_ui
_install_soft_ui()

import raylib_nb as rl
import os
import re
import select
import subprocess
import sys

from iqpilot.system.hardware import HARDWARE, PC
from iqpilot.system.ui.lib.application import BIG_UI, gui_app
from iqpilot.system.ui.lib.scroll_panel import GuiScrollPanel
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.widgets.button import Button, ButtonStyle

if gui_app.big_ui():
  PROGRESS_BAR_WIDTH = 1000
  PROGRESS_BAR_HEIGHT = 20
  TEXTURE_SIZE = 360
  WRAPPED_SPACING = 50
  CENTERED_SPACING = 150
else:
  PROGRESS_BAR_WIDTH = 268
  PROGRESS_BAR_HEIGHT = 10
  TEXTURE_SIZE = 140
  WRAPPED_SPACING = 10
  CENTERED_SPACING = 20
LOGO_SCALE = 0.82
LOGO_SIZE = int(TEXTURE_SIZE * LOGO_SCALE)
LOGO_Y_OFFSET = int(TEXTURE_SIZE * 0.04)
MARGIN_H = 100
FONT_SIZE = 96
LINE_HEIGHT = 104
DARKGRAY = rl.Color(55, 55, 55, 255)
PROGRESS_START = rl.Color(0x1B, 0x94, 0x88, 0xFF)
PROGRESS_END = rl.Color(0xA3, 0x0B, 0x8C, 0xFF)
DOT_REGION_X = 0.83
DOT_REGION_Y = 0.58
DOT_BOUNCE_HEIGHT = TEXTURE_SIZE * 0.08
DOT_BOUNCE_PERIOD = 0.9


if BIG_UI:
  TEXT_MARGIN = 50
  TEXT_SPACING = 40
  TEXT_FONT_SIZE = 72
  TEXT_LINE_HEIGHT = 80
  TEXT_BUTTON_SIZE = rl.Vector2(560, 160)
else:
  TEXT_MARGIN = 20
  TEXT_SPACING = 30
  TEXT_FONT_SIZE = 25
  TEXT_LINE_HEIGHT = 25
  TEXT_BUTTON_SIZE = rl.Vector2(280, 80)


def wrap_text(text, font_size, max_width):
  lines = []
  font = gui_app.font()

  for paragraph in text.split("\n"):
    if not paragraph.strip():
      if lines:
        lines.append("")
      continue
    indent = re.match(r"^\s*", paragraph).group()
    current_line = indent
    words = re.split(r"(\s+|-)", paragraph[len(indent):])
    while len(words):
      word = words.pop(0)
      test_line = current_line + word + (words.pop(0) if words else "")
      if measure_text_cached(font, test_line, font_size).x <= max_width:
        current_line = test_line
      else:
        lines.append(current_line)
        current_line = word + " "
    current_line = current_line.rstrip()
    if current_line:
      lines.append(current_line)

  return lines


def clamp(value, min_value, max_value):
  return max(min(value, max_value), min_value)


def lerp_color(start: rl.Color, end: rl.Color, t: float) -> rl.Color:
  t = clamp(t, 0.0, 1.0)
  return rl.Color(
    int(round(start.r + (end.r - start.r) * t)),
    int(round(start.g + (end.g - start.g) * t)),
    int(round(start.b + (end.b - start.b) * t)),
    int(round(start.a + (end.a - start.a) * t)),
  )


class Spinner(Widget):
  def __init__(self):
    super().__init__()
    self._brand_texture, self._has_bouncing_dot = self._load_center_texture()
    self._progress: int | None = None
    self._wrapped_lines: list[str] = []

  @staticmethod
  def _load_center_texture():
    try:
      return gui_app.texture("images/k3_spinner.png", LOGO_SIZE, LOGO_SIZE), True
    except Exception:
      return gui_app.texture("images/spinner_iq.png", LOGO_SIZE, LOGO_SIZE), False

  def _draw_logo(self, position: rl.Vector2) -> None:
    if not self._has_bouncing_dot:
      rl.draw_texture_v(self._brand_texture, position, rl.WHITE)
      return

    width = self._brand_texture.width
    height = self._brand_texture.height
    dot_x = int(width * DOT_REGION_X)
    dot_y = int(height * DOT_REGION_Y)
    source_top = rl.Rectangle(0, 0, width, dot_y)
    source_left = rl.Rectangle(0, dot_y, dot_x, height - dot_y)
    source_dot = rl.Rectangle(dot_x, dot_y, width - dot_x, height - dot_y)
    origin = rl.Vector2(0, 0)

    rl.draw_texture_pro(self._brand_texture, source_top, rl.Rectangle(position.x, position.y, width, dot_y), origin, 0, rl.WHITE)
    rl.draw_texture_pro(self._brand_texture, source_left, rl.Rectangle(position.x, position.y + dot_y, dot_x, height - dot_y), origin, 0, rl.WHITE)

    phase = (rl.get_time() % DOT_BOUNCE_PERIOD) / DOT_BOUNCE_PERIOD
    bounce = -4.0 * DOT_BOUNCE_HEIGHT * phase * (1.0 - phase)
    rl.draw_texture_pro(self._brand_texture, source_dot,
                        rl.Rectangle(position.x + dot_x, position.y + dot_y + bounce, width - dot_x, height - dot_y),
                        origin, 0, rl.WHITE)

  def set_text(self, text: str) -> None:
    if text.isdigit():
      self._progress = clamp(int(text), 0, 100)
      self._wrapped_lines = []
    else:
      self._progress = None
      self._wrapped_lines = wrap_text(text, FONT_SIZE, gui_app.width - MARGIN_H)

  def _render(self, rect: rl.Rectangle):
    if self._wrapped_lines:
      spacing = WRAPPED_SPACING
      total_height = TEXTURE_SIZE + spacing + len(self._wrapped_lines) * LINE_HEIGHT
      center_y = (rect.height - total_height) / 2.0 + TEXTURE_SIZE / 2.0
    else:
      spacing = CENTERED_SPACING
      center_y = rect.height / 2.0
    y_pos = center_y + TEXTURE_SIZE / 2.0 + spacing

    center = rl.Vector2(rect.width / 2.0, center_y)
    logo_position = rl.Vector2(center.x - LOGO_SIZE / 2.0, center.y - LOGO_SIZE / 2.0 + LOGO_Y_OFFSET)

    self._draw_logo(logo_position)

    if self._progress is not None:
      bar = rl.Rectangle(center.x - PROGRESS_BAR_WIDTH / 2.0, y_pos, PROGRESS_BAR_WIDTH, PROGRESS_BAR_HEIGHT)
      rl.draw_rectangle_rounded(bar, 1, 10, DARKGRAY)

      bar.width *= self._progress / 100.0
      if bar.width > 0:
        radius = bar.height / 2.0
        if bar.width <= bar.height:
          fill_color = lerp_color(PROGRESS_START, PROGRESS_END, bar.width / PROGRESS_BAR_WIDTH)
          rl.draw_circle_v(rl.Vector2(bar.x + bar.width / 2.0, bar.y + radius), min(bar.width, bar.height) / 2.0, fill_color)
        else:
          rl.draw_circle_v(rl.Vector2(bar.x + radius, bar.y + radius), radius, PROGRESS_START)
          right_color = lerp_color(PROGRESS_START, PROGRESS_END, bar.width / PROGRESS_BAR_WIDTH)
          rl.draw_circle_v(rl.Vector2(bar.x + bar.width - radius, bar.y + radius), radius, right_color)
          rect_x = int(bar.x + radius)
          rect_y = int(bar.y)
          rect_width = int(max(0, bar.width - (2.0 * radius)))
          if rect_width > 0:
            rl.draw_rectangle_gradient_h(rect_x, rect_y, rect_width, int(bar.height), PROGRESS_START, right_color)
    elif self._wrapped_lines:
      for i, line in enumerate(self._wrapped_lines):
        text_size = measure_text_cached(gui_app.font(), line, FONT_SIZE)
        rl.draw_text_ex(gui_app.font(), line, rl.Vector2(center.x - text_size.x / 2, y_pos + i * LINE_HEIGHT),
                        FONT_SIZE, 0.0, rl.WHITE)


class TextWindow(Widget):
  def __init__(self, text: str):
    super().__init__()
    self._textarea_rect = rl.Rectangle(TEXT_MARGIN, TEXT_MARGIN, gui_app.width - TEXT_MARGIN * 2, gui_app.height - TEXT_MARGIN * 2)
    self._wrapped_lines = wrap_text(text, TEXT_FONT_SIZE, self._textarea_rect.width - 20)
    self._content_rect = rl.Rectangle(0, 0, self._textarea_rect.width - 20, len(self._wrapped_lines) * TEXT_LINE_HEIGHT)
    self._scroll_panel = GuiScrollPanel()
    self._scroll_panel._offset_filter_y.x = -max(self._content_rect.height - self._textarea_rect.height, 0)

    button_text = "Exit" if PC else "Update & Reboot"
    self._button = Button(button_text, click_callback=self._on_button_clicked, button_style=ButtonStyle.TRANSPARENT_WHITE_BORDER, font_size=TEXT_FONT_SIZE)

  @staticmethod
  def _on_button_clicked():
    if PC:
      gui_app.request_close()
      return

    try:
      basedir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
      branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=basedir, timeout=10).decode().strip()
      remote = subprocess.check_output(
        ["git", "config", f"branch.{branch}.remote"], cwd=basedir, timeout=10
      ).decode().strip() or "origin"
      subprocess.run(["git", "fetch", remote], cwd=basedir, timeout=60)
      subprocess.run(["git", "reset", "--hard", f"{remote}/{branch}"], cwd=basedir, timeout=30)
    except Exception:
      pass

    gui_app.request_close()
    HARDWARE.reboot()

  def _render(self, rect: rl.Rectangle):
    scroll = self._scroll_panel.update(self._textarea_rect, self._content_rect)
    rl.begin_scissor_mode(int(self._textarea_rect.x), int(self._textarea_rect.y), int(self._textarea_rect.width), int(self._textarea_rect.height))
    for i, line in enumerate(self._wrapped_lines):
      position = rl.Vector2(self._textarea_rect.x, self._textarea_rect.y + scroll + i * TEXT_LINE_HEIGHT)
      if position.y + TEXT_LINE_HEIGHT < self._textarea_rect.y or position.y > self._textarea_rect.y + self._textarea_rect.height:
        continue
      rl.draw_text_ex(gui_app.font(), line, position, TEXT_FONT_SIZE, 0, rl.WHITE)
    rl.end_scissor_mode()

    button_bounds = rl.Rectangle(rect.width - TEXT_MARGIN - TEXT_BUTTON_SIZE.x - TEXT_SPACING,
                                 rect.height - TEXT_MARGIN - TEXT_BUTTON_SIZE.y, TEXT_BUTTON_SIZE.x, TEXT_BUTTON_SIZE.y)
    self._button.render(button_bounds)


def _read_stdin():
  lines = []
  while True:
    rlist, _, _ = select.select([sys.stdin], [], [], 0.0)
    if not rlist:
      break
    line = sys.stdin.readline().strip()
    if line == "":
      break
    lines.append(line)
  return lines


def main():
  show_text = len(sys.argv) > 1 and sys.argv[1] == "--text"
  if show_text and len(sys.argv) != 3:
    raise SystemExit("usage: spinner.py --text TEXT")
  gui_app.init_window("Text Viewer" if show_text else "Spinner")
  window = TextWindow(sys.argv[2]) if show_text else Spinner()
  for _ in gui_app.render():
    if not show_text:
      text_list = _read_stdin()
      if text_list:
        window.set_text(text_list[-1])

    window.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))


if __name__ == "__main__":
  main()
