"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
import math
from dataclasses import dataclass

import raylib_nb as _p
from iqpilot.system.ui.lib.text_measure import measure_text_cached as _measure
from iqpilot.system.ui.lib.application import FontWeight, gui_app

Rgba = _p.Color
Box = _p.Rectangle
Pt = _p.Vector2

WHITE = _p.Color(255, 255, 255, 255)
BLACK = _p.Color(0, 0, 0, 255)
RED = _p.Color(230, 41, 55, 255)
CLEAR = _p.Color(0, 0, 0, 0)


def shade(r: int, g: int, b: int, a: int = 255) -> Rgba:
  return _p.Color(r, g, b, a)


def with_opacity(color: Rgba, alpha: float) -> Rgba:
  r, g, b = (color.r, color.g, color.b) if hasattr(color, "r") else color[:3]
  return _p.Color(r, g, b, int(alpha))



def panel(box: Box, roundness: float, segments: int, color: Rgba) -> None:
  _p.draw_rectangle_rounded(box, roundness, segments, color)


def panel_outline(box: Box, roundness: float, segments: int, thickness: float, color: Rgba) -> None:
  _p.draw_rectangle_rounded_lines_ex(box, roundness, segments, thickness, color)


def h_sweep(x: float, y: float, w: float, h: float, left: Rgba, right: Rgba) -> None:
  _p.draw_rectangle_gradient_h(int(x), int(y), int(w), int(h), left, right)


def disc_at(center: Pt, radius: float, color: Rgba) -> None:
  _p.draw_circle_v(center, radius, color)


def annulus(center: Pt, inner: float, outer: float, start: float, end: float, segments: int, color: Rgba) -> None:
  _p.draw_ring(center, inner, outer, start, end, segments, color)


def span(box_w, text: str, size: int, spacing: float = 0):
  return _measure(box_w, text, size, spacing)


def glyphs(font, text: str, at: Pt, size: int, color: Rgba, spacing: float = 0) -> None:
  _p.draw_text_ex(font, text, at, size, spacing, color)


def glyphs_centered(font, text: str, size: int, center: Pt, color: Rgba, spacing: float = 0) -> None:
  extent = _measure(font, text, size, spacing)
  _p.draw_text_ex(font, text, _p.Vector2(center.x - extent.x / 2, center.y - extent.y / 2), size, spacing, color)



def stamp(tex, x: float, y: float, tint: Rgba) -> None:
  _p.draw_texture(tex, int(x), int(y), tint)


_STAR_RING: list[tuple[float, float]] = []
for _k in range(10):
  _theta = math.radians(-90.0 + _k * 36.0)
  _r = 1.0 if _k % 2 == 0 else 0.5
  _STAR_RING.append((_r * math.cos(_theta), _r * math.sin(_theta)))


def draw_star(center_x: float, center_y: float, radius: float, is_filled: bool, color: _p.Color) -> None:
  pts = [_p.Vector2(center_x + ux * radius, center_y + uy * radius) for ux, uy in _STAR_RING]

  if is_filled:
    inner = [pts[k] for k in range(1, 10, 2)]
    for i in range(5):
      _p.draw_triangle(inner[i - 1], pts[2 * i], inner[i], color)
    for i in range(1, 4):
      _p.draw_triangle(inner[0], inner[i], inner[i + 1], color)

  for k in range(10):
    _p.draw_line_ex(pts[k], pts[(k + 1) % 10], 2, color)


PILL_HEIGHT = 48
PILL_ICON = 26
PILL_FONT_SIZE = 28
PILL_PAD = 16
PILL_GAP = 10
_STROKE = 4.0


@dataclass(frozen=True)
class StatusPill:
  label: str
  color: _p.Color
  glyph: str


def _line(x0: float, y0: float, x1: float, y1: float, color: _p.Color, thick: float = _STROKE) -> None:
  _p.draw_line_ex(_p.Vector2(x0, y0), _p.Vector2(x1, y1), thick, color)


def draw_glyph(glyph: str, x: float, cy: float, size: float, color: _p.Color) -> None:
  cx = x + size / 2
  if glyph == "check":
    _line(x + size * 0.04, cy + size * 0.06, x + size * 0.38, cy + size * 0.34, color)
    _line(x + size * 0.38, cy + size * 0.34, x + size * 0.98, cy - size * 0.34, color)
  elif glyph == "download":
    _line(cx, cy - size * 0.42, cx, cy + size * 0.14, color)
    _line(cx - size * 0.26, cy - size * 0.1, cx, cy + size * 0.18, color)
    _line(cx + size * 0.26, cy - size * 0.1, cx, cy + size * 0.18, color)
    _line(x + size * 0.12, cy + size * 0.42, x + size * 0.88, cy + size * 0.42, color)
  elif glyph == "chip":
    box = _p.Rectangle(x + size * 0.2, cy - size * 0.28, size * 0.6, size * 0.56)
    _p.draw_rectangle_rounded_lines_ex(box, 0.2, 6, 3, color)
    _p.draw_circle(int(cx), int(cy), 3, color)
    for dx in (-size * 0.12, size * 0.12):
      _line(cx + dx, box.y - size * 0.14, cx + dx, box.y, color, 3)
      _line(cx + dx, box.y + box.height, cx + dx, box.y + box.height + size * 0.14, color, 3)


def status_pill_width(pill: StatusPill) -> float:
  text = _measure(gui_app.font(FontWeight.MEDIUM), pill.label, PILL_FONT_SIZE)
  return PILL_PAD + PILL_ICON + PILL_GAP + text.x + PILL_PAD


def draw_status_pill(pill: StatusPill, x_right: float, cy: float) -> float:
  font = gui_app.font(FontWeight.MEDIUM)
  text = _measure(font, pill.label, PILL_FONT_SIZE)
  width = PILL_PAD + PILL_ICON + PILL_GAP + text.x + PILL_PAD
  rect = _p.Rectangle(x_right - width, cy - PILL_HEIGHT / 2, width, PILL_HEIGHT)
  c = pill.color
  _p.draw_rectangle_rounded(rect, 0.5, 10, _p.Color(c.r, c.g, c.b, 38))
  _p.draw_rectangle_rounded_lines_ex(rect, 0.5, 10, 2, _p.Color(c.r, c.g, c.b, 210))
  draw_glyph(pill.glyph, rect.x + PILL_PAD, cy, PILL_ICON, c)
  _p.draw_text_ex(font, pill.label, _p.Vector2(rect.x + PILL_PAD + PILL_ICON + PILL_GAP, cy - text.y / 2), PILL_FONT_SIZE, 0, c)
  return rect.x


def _hex(rgb: int, alpha: int = 0xFF) -> _p.Color:
  return _p.Color((rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF, alpha)


class ink:

  PANEL = _hex(0x393939)

  ACCENT = _hex(0x1C65BA)

  TITLE = _p.WHITE
  READOUT = _hex(0xAAAAAA)
  CAPTION = _hex(0x808080)
  DISABLED = _hex(0x585858)


  FAINT = _p.Color(255, 255, 255, 0x33)

  KEY_ACTION = _hex(0x465BEA)
  KEY_SUNKEN = _hex(0x1E1E1E)

  STATUS_GOOD = _hex(0x129791)
  STATUS_INFO = _hex(0x0086E9)
  STATUS_WARN = _hex(0xFFD500)

  PUSH = _hex(0x34373E)
  PUSH_PRESSED = _hex(0x464A52)
  PUSH_DISABLED = _hex(0x121212)
  PUSH_TEXT_DISABLED = _hex(0x5C5C5C)


class metrics:

  ROW = 170
  GUTTER = 20
  TITLE_FS = 50
  CAPTION_DY = 150

  TOGGLE_H = 120
  TOGGLE_W = int(TOGGLE_H * 2.2)
  TOGGLE_TRACK_H = TOGGLE_H - 20

  ACTION_W = 300
  ROW_BTN_H = 120
