from collections import OrderedDict

import raylib_nb as rl
from iqpilot.system.ui.lib.application import FONT_SCALE, font_fallback
from iqpilot.system.ui.lib.emoji import find_emoji

MAX_CACHE_ENTRIES = 4096
_cache: OrderedDict[tuple, rl.Vector2] = OrderedDict()


def measure_text_cached(font: rl.Font, text: str, font_size: int, spacing: float = 0) -> rl.Vector2:
  font = font_fallback(font, text)
  spacing = round(spacing, 4)
  key = (font.texture.id, text, font_size, spacing)
  if key in _cache:
    _cache.move_to_end(key)
    return _cache[key]

  emoji = find_emoji(text)
  if emoji:
    non_emoji_text = ""
    last_index = 0
    for start, end, _ in emoji:
      non_emoji_text += text[last_index:start]
      last_index = end
    non_emoji_text += text[last_index:]
  else:
    non_emoji_text = text

  result = rl.measure_text_ex(font, non_emoji_text, font_size * FONT_SCALE, spacing)  # noqa: TID251
  if emoji:
    result.x += len(emoji) * font_size * FONT_SCALE
    if result.y == 0:
      result.y = font_size * FONT_SCALE

  _cache[key] = result
  if len(_cache) > MAX_CACHE_ENTRIES:
    _cache.popitem(last=False)
  return result


def _break_long_word(font: rl.Font, word: str, font_size: int, max_width: int, spacing: float = 0) -> list[str]:
  if not word:
    return []

  parts = []
  remaining = word

  while remaining:
    if measure_text_cached(font, remaining, font_size, spacing).x <= max_width:
      parts.append(remaining)
      break

    left, right = 1, len(remaining)
    best_fit = 1

    while left <= right:
      mid = (left + right) // 2
      substring = remaining[:mid]
      width = measure_text_cached(font, substring, font_size, spacing).x

      if width <= max_width:
        best_fit = mid
        left = mid + 1
      else:
        right = mid - 1

    parts.append(remaining[:best_fit])
    remaining = remaining[best_fit:]

  return parts


MAX_WRAP_CACHE_ENTRIES = 1024
_wrap_cache: OrderedDict[tuple, list[str]] = OrderedDict()


def wrap_text(font: rl.Font, text: str, font_size: int, max_width: int, spacing: float = 0) -> list[str]:
  font = font_fallback(font)
  spacing = round(spacing, 4)
  key = (font.texture.id, text, font_size, max_width, spacing)
  if key in _wrap_cache:
    _wrap_cache.move_to_end(key)
    return _wrap_cache[key]

  if not text or max_width <= 0:
    return []

  paragraphs = text.split('\n')
  all_lines: list[str] = []

  for paragraph in paragraphs:
    if not paragraph.strip():
      all_lines.append("")
      continue

    words = paragraph.split()
    if not words:
      all_lines.append("")
      continue

    lines: list[str] = []
    current_line: list[str] = []

    for word in words:
      word_width = measure_text_cached(font, word, font_size, spacing).x

      if word_width > max_width:
        if current_line:
          lines.append(" ".join(current_line))
          current_line = []

        lines.extend(_break_long_word(font, word, font_size, max_width, spacing))
        continue

      test_line = " ".join(current_line + [word]) if current_line else word
      test_width = measure_text_cached(font, test_line, font_size, spacing).x

      if test_width <= max_width:
        current_line.append(word)
      else:
        if current_line:
          lines.append(" ".join(current_line))
        current_line = [word]

    if current_line:
      lines.append(" ".join(current_line))

    all_lines.extend(lines)

  _wrap_cache[key] = all_lines
  if len(_wrap_cache) > MAX_WRAP_CACHE_ENTRIES:
    _wrap_cache.popitem(last=False)
  return all_lines


def draw_dotted_text(font, parts: list[str], x: float, y: float, size: int, color) -> None:
  cx = x
  for i, part in enumerate(parts):
    if i > 0:
      cx += 10
      rl.draw_circle(int(cx), int(y + size / 2), 3, rl.Color(color.r, color.g, color.b, 150))
      cx += 16
    rl.draw_text_ex(font, part, rl.Vector2(int(cx), int(y)), size, 0, color)
    cx += measure_text_cached(font, part, size).x
