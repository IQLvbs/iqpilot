"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from collections.abc import Callable

import raylib_nb as rl

from iqpilot.talos.ui.mici.widgets.stock_button import BigButton, BigToggle
from iqpilot.talos.ui.mici.widgets.stock_dialog import BigConfirmationDialog
from iqpilot.system.tailscale import tailnet
from iqpilot.system.tailscale.tailnet import Action, TailState, TailStatus
from iqpilot.system.ui.lib.application import FontWeight, gui_app
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.qr_texture import QrTexture
from iqpilot.system.ui.lib.text_measure import wrap_text
from iqpilot.system.ui.widgets.nav_widget import NavWidget
from iqpilot.system.ui.widgets.scroller import Scroller, draw_scroller_edge_fades, draw_scroller_page_slider

REFRESH_FRAMES = 15
GREY = rl.Color(160, 166, 174, 255)
WHITE = rl.Color(244, 246, 248, 255)


def login_hint(status: TailStatus) -> str:
  if status.state == TailState.NEEDS_LOGIN and status.auth_url:
    return tr("scan to sign in to Tailscale")
  if status.state == TailState.NEEDS_APPROVAL:
    return tr("approve this device in the Tailscale admin console")
  if status.state == TailState.CONNECTED:
    return tr("signed in")
  return tailnet.describe(status)


class TailscaleLoginMici(NavWidget):
  def __init__(self, status: Callable[[], TailStatus]):
    super().__init__()
    self._status = status
    self._qr = QrTexture(dark=True)

  def _update_state(self):
    super()._update_state()
    if self._status().state == TailState.CONNECTED and not self.is_dismissing:
      self.dismiss()

  def _render(self, rect: rl.Rectangle):
    rl.draw_rectangle_rec(rect, rl.BLACK)
    status = self._status()
    self._qr.update(status.auth_url if status.state == TailState.NEEDS_LOGIN else "")
    qr_size = rect.height - 32
    left = rect.x + 16
    if self._qr.draw(rl.Rectangle(left, rect.y + 16, qr_size, qr_size)):
      left += qr_size + 24
    width = rect.x + rect.width - left - 16
    font = gui_app.font(FontWeight.BOLD)
    y = rect.y + 20
    for line in wrap_text(font, login_hint(status), 36, int(width)):
      rl.draw_text_ex(font, line, rl.Vector2(left, y), 36, 0, WHITE)
      y += 40
    if status.auth_url:
      small = gui_app.font(FontWeight.ROMAN)
      for line in wrap_text(small, status.auth_url, 22, int(width))[:4]:
        rl.draw_text_ex(small, line, rl.Vector2(left, y + 8), 22, 0, GREY)
        y += 26

  def hide_event(self):
    super().hide_event()
    self._qr.release()


class TailscaleMici(NavWidget):
  def __init__(self, back_callback: Callable[[], None] | None = None):
    super().__init__()
    self._status = tailnet.read_status()
    self._frame = 0

    self._enable_btn = BigToggle(tr("tailscale"), "", initial_state=tailnet.enabled(), toggle_callback=self._toggle_enabled)
    self._login_btn = BigButton(tr("sign in"), "")
    self._login_btn.set_click_callback(self._open_login)
    self._login_btn.set_visible(lambda: self._status.state in (TailState.NEEDS_LOGIN, TailState.NEEDS_APPROVAL))
    self._tailnet_btn = BigButton(tr("tailnet"), "")
    self._address_btn = BigButton(tr("tailscale IP"), "")
    self._hostname_btn = BigButton(tr("hostname"), "")
    for btn in (self._tailnet_btn, self._address_btn, self._hostname_btn):
      btn.set_visible(lambda: self._status.state == TailState.CONNECTED)
    self._logout_btn = BigButton(tr("sign out"), "")
    self._logout_btn.set_click_callback(lambda: tailnet.request(Action.LOGOUT))
    self._logout_btn.set_visible(lambda: self._status.state in (TailState.CONNECTED, TailState.NEEDS_APPROVAL))
    self._remove_icon = gui_app.texture("icons_mici/settings/developer_icon.png", 56, 56)
    self._remove_btn = BigButton(tr("remove tailscale"), tr("binaries and sign-in"))
    self._remove_btn.set_click_callback(self._confirm_remove)
    self._remove_btn.set_visible(lambda: self._status.state != TailState.NOT_INSTALLED)

    self._scroller = Scroller([
      self._enable_btn, self._login_btn, self._tailnet_btn, self._address_btn, self._hostname_btn,
      self._logout_btn, self._remove_btn,
    ], snap_items=False)
    self.set_back_callback(back_callback)

  def status(self) -> TailStatus:
    return self._status

  def _toggle_enabled(self, on: bool):
    tailnet.set_enabled(on)
    self._refresh()

  def _open_login(self):
    if self._status.state == TailState.NEEDS_LOGIN and not self._status.auth_url:
      tailnet.request(Action.LOGIN)
    gui_app.push_widget(TailscaleLoginMici(self.status))

  def _confirm_remove(self):
    def remove():
      tailnet.set_enabled(False)
      tailnet.request(Action.UNINSTALL)
      self._refresh()
    gui_app.push_widget(BigConfirmationDialog(tr("slide to\nremove tailscale"), self._remove_icon, remove, red=True))

  def _refresh(self):
    self._status = tailnet.read_status()
    self._enable_btn.set_checked(tailnet.enabled())
    self._set_value(self._enable_btn, tailnet.describe_compact(self._status))
    self._set_value(self._login_btn, login_hint(self._status))
    self._set_value(self._tailnet_btn, self._status.tailnet)
    self._set_value(self._address_btn, self._status.ipv4)
    self._set_value(self._hostname_btn, self._status.dns_name or self._status.hostname)

  @staticmethod
  def _set_value(button: BigButton, value: str) -> None:
    if button.get_value() != value:
      button.set_value(value)

  def _update_state(self):
    super()._update_state()
    if self._frame % REFRESH_FRAMES == 0:
      self._refresh()
    self._frame += 1

  def show_event(self):
    super().show_event()
    self._frame = 0
    self._scroller.show_event()

  def _render(self, rect: rl.Rectangle):
    rl.draw_rectangle_rec(rect, rl.BLACK)
    self._scroller.render(rect)
    draw_scroller_edge_fades(rect)
    draw_scroller_page_slider(self._scroller, rect)
