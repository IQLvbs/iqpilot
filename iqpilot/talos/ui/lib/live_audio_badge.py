# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://konn3kt.com/tos/
import raylib_nb as rl

from iqpilot.system.ui.lib.application import FontWeight, gui_app
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.text_measure import measure_text_cached

BADGE_BG = rl.Color(0, 0, 0, 190)
BADGE_BORDER = rl.Color(239, 68, 68, 230)
BADGE_DOT = rl.Color(239, 68, 68, 255)
BADGE_TEXT = rl.Color(255, 255, 255, 255)


def live_audio_label(listening: bool, talking: bool) -> str:
  if listening and talking:
    return tr("Remote audio: listening + talking")
  if talking:
    return tr("Remote audio: talking")
  if listening:
    return tr("Remote audio: listening")
  return ""


def draw_live_audio_badge(rect: rl.Rectangle, listening: bool, talking: bool, font_size: int = 40, bottom_margin: int = 70) -> None:
  label = live_audio_label(listening, talking)
  if not label:
    return
  font = gui_app.font(FontWeight.BOLD)
  size = measure_text_cached(font, label, font_size)
  pad_x = font_size * 0.6
  pad_y = font_size * 0.3
  dot_r = font_size * 0.22
  width = size.x + pad_x * 2 + dot_r * 2 + pad_x * 0.5
  height = size.y + pad_y * 2
  x = rect.x + (rect.width - width) / 2
  y = rect.y + rect.height - height - bottom_margin
  badge = rl.Rectangle(x, y, width, height)
  rl.draw_rectangle_rounded(badge, 1.0, 16, BADGE_BG)
  rl.draw_rectangle_rounded_lines_ex(badge, 1.0, 16, 3, BADGE_BORDER)
  rl.draw_circle(int(x + pad_x + dot_r), int(y + height / 2), dot_r, BADGE_DOT)
  rl.draw_text_ex(font, label, rl.Vector2(int(x + pad_x + dot_r * 2 + pad_x * 0.5), int(y + pad_y)), font_size, 0, BADGE_TEXT)
