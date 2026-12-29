"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import raylib_nb as rl
import time

from iqpilot.common.swaglog import cloudlog
from iqpilot.common.params import Params
from iqpilot.system.ui.lib.qr_texture import QrTexture
from iqpilot.konn3kt import pairing
from iqpilot.talos.ui.ui_state import ui_state
from iqpilot.system.ui.widgets.nav_widget import NavWidget
from iqpilot.system.ui.lib.application import FontWeight, gui_app
from iqpilot.system.ui.widgets.label import UnifiedLabel
from iqpilot.system.ui.lib.multilang import tr


class PairingDialog(NavWidget):

  QR_REFRESH_INTERVAL = 300

  def __init__(self):
    super().__init__()
    self._params = Params()
    self._qr = QrTexture(dark=True, border=0)
    self._qr_texture: rl.Texture | None = None
    self._last_qr_generation = float("-inf")

    self._txt_pair = gui_app.texture("icons_mici/settings/device/pair.png", 33, 60)
    self._pair_label = UnifiedLabel(tr("pair with Konn3kt"), font_size=48, font_weight=FontWeight.BOLD, line_height=0.8)

  def _get_pairing_url(self) -> str:
    return pairing.pairing_url(self._params)

  def _generate_qr_code(self) -> None:
    try:
      url = self._get_pairing_url()
      if url.startswith("error://"):
        cloudlog.warning(f"Cannot generate QR code: {url}")
        url = ""
    except Exception:
      cloudlog.exception("QR code generation failed")
      url = ""
    self._qr_texture = self._qr.update(url)

  def _check_qr_refresh(self) -> None:
    current_time = time.monotonic()
    if current_time - self._last_qr_generation >= self.QR_REFRESH_INTERVAL:
      self._generate_qr_code()
      self._last_qr_generation = current_time

  def _update_state(self):
    super()._update_state()
    if ui_state.pairing_state.is_paired() and not self.is_dismissing:
      self.dismiss()

  def _render(self, rect: rl.Rectangle):
    self._check_qr_refresh()

    self._render_qr_code()

    label_x = self._rect.x + 8 + self._rect.height + 24
    self._pair_label.set_max_width(int(self._rect.width - label_x))
    self._pair_label.set_position(label_x, self._rect.y + 16)
    self._pair_label.render()

    rl.draw_texture_ex(self._txt_pair, rl.Vector2(label_x, self._rect.y + self._rect.height - self._txt_pair.height - 16),
                       0.0, 1.0, rl.Color(255, 255, 255, int(255 * 0.35)))

  def _render_qr_code(self) -> None:
    if not self._qr_texture:
      error_font = gui_app.font(FontWeight.BOLD)
      rl.draw_text_ex(
        error_font, "QR Code Error", rl.Vector2(self._rect.x + 20, self._rect.y + self._rect.height // 2 - 15), 30, 0.0, rl.RED
      )
      return

    scale = self._rect.height / self._qr_texture.height
    pos = rl.Vector2(round(self._rect.x + 8), round(self._rect.y))
    rl.draw_texture_ex(self._qr_texture, pos, 0.0, scale, rl.WHITE)



if __name__ == "__main__":
  gui_app.init_window("pairing device")
  pairing = PairingDialog()
  gui_app.push_widget(pairing)
  try:
    for _ in gui_app.render():
      pass
  finally:
    del pairing
