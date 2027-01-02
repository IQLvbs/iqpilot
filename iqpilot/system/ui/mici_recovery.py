# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
from iqpilot.system.ui.soft.install import install as _install_soft_ui
_install_soft_ui()

import raylib_nb as rl

from iqpilot.system.hardware import HARDWARE
from iqpilot.system.network.client import NetworkClient
from iqpilot.system.ui.lib import recovery
from iqpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignmentVertical
from iqpilot.system.ui.lib.recovery import RecoveryController, RecoveryState
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.widgets.button import SmallCircleIconButton, SmallerRoundedButton, WidishRoundedButton
from iqpilot.system.ui.widgets.label import UnifiedLabel
from iqpilot.talos.ui.mici.layouts.settings.network.wifi_ui import WifiUIMici

WHITE = rl.Color(255, 255, 255, int(255 * 0.9))
DIM = rl.Color(255, 255, 255, int(255 * 0.9 * 0.65))
GAP = 8


class RecoveryScreen(Widget):
  def __init__(self, controller: RecoveryController, wifi_manager):
    super().__init__()
    self._controller = controller
    self._wifi_ui = WifiUIMici(wifi_manager)
    self._title = UnifiedLabel("recovery", 64, text_color=WHITE, font_weight=FontWeight.DISPLAY)
    self._reason = UnifiedLabel("", 36, text_color=DIM, font_weight=FontWeight.ROMAN)
    self._status = UnifiedLabel("", 30, text_color=DIM, font_weight=FontWeight.ROMAN, alignment_vertical=TextAlignmentVertical.MIDDLE)
    self._progress = UnifiedLabel("", 96, text_color=DIM, font_weight=FontWeight.ROMAN, alignment_vertical=TextAlignmentVertical.BOTTOM)

    wifi_icon = gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 58, 50)
    self._wifi_button = SmallCircleIconButton(wifi_icon)
    self._wifi_button.set_click_callback(lambda: gui_app.push_widget(self._wifi_ui))
    self._retry_button = SmallerRoundedButton("retry boot")
    self._retry_button.set_click_callback(controller.retry_boot)
    self._restore_button = SmallerRoundedButton("restore")
    self._restore_button.set_click_callback(controller.restore_previous)
    self._reinstall_button = WidishRoundedButton("reinstall")
    self._reinstall_button.set_click_callback(controller.reinstall)
    for button in (self._wifi_button, self._retry_button, self._restore_button, self._reinstall_button):
      button.set_enabled(lambda: self.enabled and self._controller.state in (RecoveryState.HOME, RecoveryState.FAILED))

  def _render(self, rect: rl.Rectangle):
    c = self._controller
    self._title.render(rl.Rectangle(rect.x + 20, rect.y + 10, rect.width - 40, 64))
    if c.state == RecoveryState.WORKING:
      self._reason.set_text(c.working_text.lower())
      self._reason.render(rl.Rectangle(rect.x + 20, rect.y + 74, rect.width - 40, 36))
      self._progress.set_text(f"{c.progress}%")
      self._progress.render(rl.Rectangle(rect.x + 20, rect.y + 20, rect.width - 40, rect.height - 20))
      return
    failed = c.state == RecoveryState.FAILED
    self._reason.set_text(c.error.lower() if failed else c.reason.lower())
    self._reason.render(rl.Rectangle(rect.x + 20, rect.y + 74, rect.width - 40, 36))
    status = c.network_text.lower()
    if c.tunnel_text and not failed:
      status += f"  {c.tunnel_text.lower()}"
    self._status.set_text(status)
    self._status.render(rl.Rectangle(rect.x + 20, rect.y + 112, rect.width - 40, 30))
    self._reinstall_button.set_text("try again" if failed else "reinstall")
    row_y = rect.y + rect.height - 100
    x = rect.x + GAP
    second = self._restore_button if c.restore_available and not failed else self._retry_button
    for button in (self._wifi_button, second, self._reinstall_button):
      button.render(rl.Rectangle(x, row_y, button.rect.width, button.rect.height))
      x += button.rect.width + GAP


def main():
  controller = None
  try:
    gui_app.init_window("Recovery")
    wifi_manager = NetworkClient()
    wifi_manager.set_active(True)
    controller = RecoveryController(recovery.Paths(), HARDWARE.get_device_type(), HARDWARE.reboot)
    controller.start()
    screen = RecoveryScreen(controller, wifi_manager)
    gui_app.push_widget(screen)
    for _ in gui_app.render():
      wifi_manager.process_callbacks()
  except Exception as e:
    print(f"Recovery error: {e}")
  finally:
    if controller is not None:
      controller.close()
    gui_app.close()


if __name__ == "__main__":
  main()
