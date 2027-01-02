"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from iqpilot.system.ui.soft.canvas import GlyphAtlas


def _kv(line: str) -> dict[str, str]:
  out: dict[str, str] = {}
  key = None
  buf: list[str] = []
  for tok in line.split():
    if "=" in tok and not (buf and buf[0].startswith('"') and not buf[-1].endswith('"')):
      if key is not None:
        out[key] = " ".join(buf)
      key, _, first = tok.partition("=")
      buf = [first]
    else:
      buf.append(tok)
  if key is not None:
    out[key] = " ".join(buf)
  return out


@dataclass
class BitmapFont:
  atlas: GlyphAtlas
  base_size: float
  line_height: float
  name: str


def _coverage_from_png(png_path: Path) -> tuple[bytes, int, int]:
  from PIL import Image

  with Image.open(png_path) as im:
    w, h = im.size
    if "A" not in im.getbands():
      im = im.convert("RGBA")
    return im.getchannel("A").tobytes(), w, h


def decode_font_coverage(png_path: str | Path) -> tuple[bytes, int, int]:
  return _coverage_from_png(Path(png_path))


def load_bmfont(fnt_path: str | Path, coverage: tuple[bytes, int, int] | None = None) -> BitmapFont:
  fnt_path = Path(fnt_path)
  glyphs: dict[int, tuple[int, int, int, int, int, int, int]] = {}
  base_size = 0.0
  line_height = 0.0
  name = fnt_path.stem
  page_file = fnt_path.with_suffix(".png").name

  for line in fnt_path.read_text(errors="replace").splitlines():
    if line.startswith("info "):
      d = _kv(line[5:])
      base_size = abs(float(d.get("size", 0) or 0))
      name = d.get("face", name).strip('"')
    elif line.startswith("common "):
      d = _kv(line[7:])
      line_height = float(d.get("lineHeight", 0) or 0)
    elif line.startswith("page "):
      d = _kv(line[5:])
      page_file = d.get("file", page_file).strip('"')
    elif line.startswith("char "):
      d = _kv(line[5:])
      try:
        glyphs[int(d["id"])] = (int(d["x"]), int(d["y"]), int(d["width"]), int(d["height"]),
                                int(d["xoffset"]), int(d["yoffset"]), int(d["xadvance"]))
      except (KeyError, ValueError):
        continue

  coverage, w, h = coverage if coverage is not None else _coverage_from_png(fnt_path.parent / page_file)
  if not base_size:
    base_size = line_height or 1.0
  return BitmapFont(GlyphAtlas(coverage, w, h, glyphs), base_size, line_height or base_size, name)
