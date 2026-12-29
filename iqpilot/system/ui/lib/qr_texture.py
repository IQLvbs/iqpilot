"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import raylib_nb as rl

from iqpilot.common.swaglog import cloudlog


class QrTexture:
  def __init__(self, dark: bool = True, border: int = 0):
    self._dark = dark
    self._border = border
    self._data = ""
    self.texture: rl.Texture | None = None

  def update(self, data: str) -> rl.Texture | None:
    if data == self._data:
      return self.texture
    self.release()
    self._data = data
    if not data:
      return None
    try:
      import numpy as np
      import qrcode
      qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=10, border=self._border)
      qr.add_data(data)
      qr.make(fit=True)
      fill, back = ("white", "black") if self._dark else ("black", "white")
      pil_img = qr.make_image(fill_color=fill, back_color=back).convert("RGBA")
      pixels = np.array(pil_img, dtype=np.uint8)
      image = rl.Image(pixels, pil_img.width, pil_img.height, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
      self.texture = rl.load_texture_from_image(image)
    except Exception:
      cloudlog.exception("QR code generation failed")
      self.texture = None
    return self.texture

  def draw(self, rect: rl.Rectangle) -> bool:
    if not self.texture:
      return False
    scale = min(rect.width, rect.height) / self.texture.height
    rl.draw_texture_ex(self.texture, rl.Vector2(round(rect.x), round(rect.y)), 0.0, scale, rl.WHITE)
    return True

  def release(self) -> None:
    if self.texture and self.texture.id != 0:
      rl.unload_texture(self.texture)
    self.texture = None
    self._data = ""

  def __del__(self):
    self.release()
