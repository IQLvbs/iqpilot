"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from iqpilot.system.ui.soft.canvas import Texture

CACHE_DIR = Path(os.environ.get("IQ_UI_IMAGE_CACHE", "/data/iq-cache/ui-images-soft"))


def _cache_path(path: Path, width: int, height: int) -> Path:
  try:
    stamp = f"{path}:{path.stat().st_mtime_ns}:{width}x{height}"
  except OSError:
    stamp = f"{path}:{width}x{height}"
  return CACHE_DIR / f"{hashlib.sha1(stamp.encode()).hexdigest()}.rgba"


def load_raw(path: str | Path, width: int | None = None, height: int | None = None) -> tuple[bytes, int, int]:
  path = Path(path)
  from PIL import Image

  if width is None or height is None:
    with Image.open(path) as probe:
      width = width or probe.width
      height = height or probe.height

  cached = _cache_path(path, width, height)
  if cached.is_file():
    raw = cached.read_bytes()
    if len(raw) == width * height * 4:
      return raw, width, height

  with Image.open(path) as im:
    im = im.convert("RGBA")
    if (im.width, im.height) != (width, height):
      im = im.resize((width, height), Image.LANCZOS)
    b, g, r, a = im.getchannel("B"), im.getchannel("G"), im.getchannel("R"), im.getchannel("A")
    raw = Image.merge("RGBA", (b, g, r, a)).tobytes()

  try:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CACHE_DIR)
    try:
      with os.fdopen(fd, "wb") as f:
        f.write(raw)
      os.replace(tmp, cached)
    finally:
      Path(tmp).unlink(missing_ok=True)
  except OSError:
    pass
  return raw, width, height


def load_texture(path: str | Path, width: int | None = None, height: int | None = None,
                 rot: int = 0) -> Texture:
  raw, width, height = load_raw(path, width, height)
  return Texture(raw, width, height, rot=rot)
