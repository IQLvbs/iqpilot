import io
import json
import re
from collections import OrderedDict
from typing import Any

import raylib_nb as rl

from iqpilot.system.ui.lib.application import FONT_DIR

_emoji_font: Any = None
MAX_CACHE_ENTRIES = 256
_cache: OrderedDict[str, rl.Texture] = OrderedDict()

EMOJI_REGEX = re.compile(
"""[\U0001F600-\U0001F64F
\U0001F300-\U0001F5FF
\U0001F680-\U0001F6FF
\U0001F1E0-\U0001F1FF
\U00002700-\U000027BF
\U0001F900-\U0001F9FF
\U00002600-\U000026FF
\U00002300-\U000023FF
\U00002B00-\U00002BFF
\U0001FA70-\U0001FAFF
\U0001F700-\U0001F77F
\u2640-\u2642
\u2600-\u2B55
\u200d
\u23cf
\u23e9
\u231a
\ufe0f
\u3030
]+""".replace("\n", ""),
  flags=re.UNICODE
)

_emoji_font_loaded = False
_JOINERS = frozenset((0x200D, 0xFE0F, 0x20E3))
_coverage: frozenset[int] | None = None
_coverage_loaded = False

def _covered(emoji: str) -> bool:
  global _coverage, _coverage_loaded
  if not _coverage_loaded:
    _coverage_loaded = True
    try:
      _coverage = frozenset(json.loads(FONT_DIR.joinpath("NotoColorEmoji.coverage.json").read_text())["codepoints"])
    except Exception:
      _coverage = None
  return _coverage is None or all(ord(ch) in _coverage or ord(ch) in _JOINERS for ch in emoji)

def _load_emoji_font() -> Any:
  global _emoji_font, _emoji_font_loaded
  if not _emoji_font_loaded:
    _emoji_font_loaded = True
    try:
      from PIL import ImageFont
      _emoji_font = ImageFont.truetype(io.BytesIO(FONT_DIR.joinpath("NotoColorEmoji.ttf").read_bytes()), 109)
    except Exception:
      _emoji_font = None
  return _emoji_font

def find_emoji(text):
  return [(m.start(), m.end(), m.group()) for m in EMOJI_REGEX.finditer(text)]

def emoji_tex(emoji):
  if emoji in _cache:
    _cache.move_to_end(emoji)
    return _cache[emoji]
  if emoji not in _cache:
    font = _load_emoji_font()
    if font is None or not _covered(emoji):
      return None
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    try:
      draw.text((0, 0), emoji, font=font, embedded_color=True)
    except (OSError, ValueError):
      return None
    with io.BytesIO() as buffer:
      img.save(buffer, format="PNG")
      l = buffer.tell()
      buffer.seek(0)
      image = rl.load_image_from_memory(".png", buffer.getvalue(), l)
      try:
        _cache[emoji] = rl.load_texture_from_image(image)
      finally:
        rl.unload_image(image)
    if len(_cache) > MAX_CACHE_ENTRIES:
      rl.rl_draw_render_batch_active()
      rl.unload_texture(_cache.popitem(last=False)[1])
  return _cache.get(emoji)


def clear_cache():
  global _emoji_font, _emoji_font_loaded, _coverage, _coverage_loaded
  for texture in _cache.values():
    rl.unload_texture(texture)
  _cache.clear()
  _emoji_font = None
  _emoji_font_loaded = False
  _coverage = None
  _coverage_loaded = False
