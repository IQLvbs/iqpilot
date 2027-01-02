# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
from iqpilot.system.ui.soft.install import install as _install_soft_ui
_install_soft_ui()

import raylib_nb as rl

from iqpilot.system.hardware import HARDWARE
from iqpilot.system.network.client import NetworkClient
from iqpilot.system.ui.lib import recovery
from iqpilot.system.ui.lib.application import gui_app, FontWeight, FONT_SCALE, TextAlignment
from iqpilot.system.ui.lib.recovery import RecoveryController, RecoveryState
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.widgets.button import Button, ButtonStyle
from iqpilot.system.ui.widgets.label import Label
from iqpilot.system.ui.widgets.network import WifiManagerUI

MARGIN = 50
TITLE_FONT_SIZE = 90
BODY_FONT_SIZE = 60
STATUS_FONT_SIZE = 44
BUTTON_HEIGHT = 160
BUTTON_SPACING = 50


class RecoveryScreen(Widget):
  def __init__(self, controller: RecoveryController, wifi_manager):
    super().__init__()
    self._controller = controller
    self._wifi_manager = wifi_manager
    self._wifi_ui = WifiManagerUI(wifi_manager)
    self._title = Label("IQ.Pilot cannot start", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT, text_padding=20)
    self._reason = Label("", BODY_FONT_SIZE, text_alignment=TextAlignment.LEFT, text_padding=20)
    self._status = Label("", STATUS_FONT_SIZE, text_alignment=TextAlignment.LEFT, text_padding=20)
    self._working = Label("", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT, text_padding=20)
    self._wifi_title = Label("Wi-Fi settings", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT, text_padding=20)
    self._reinstall_button = Button("Reinstall IQ.Pilot", controller.reinstall, button_style=ButtonStyle.PRIMARY)
    self._wifi_button = Button("Wi-Fi settings", controller.open_wifi)
    self._retry_button = Button("Retry boot", controller.retry_boot)
    self._restore_button = Button("Restore previous version", controller.restore_previous)
    self._back_button = Button("Back", controller.back)

  def _button_row(self, rect: rl.Rectangle, buttons: list[Button]):
    width = (rect.width - MARGIN * 2 - BUTTON_SPACING * (len(buttons) - 1)) / len(buttons)
    y = rect.y + rect.height - BUTTON_HEIGHT - MARGIN
    for i, button in enumerate(buttons):
      button.render(rl.Rectangle(rect.x + MARGIN + i * (width + BUTTON_SPACING), y, width, BUTTON_HEIGHT))

  def _render(self, rect: rl.Rectangle):
    c = self._controller
    self._wifi_manager.process_callbacks()
    title_h = TITLE_FONT_SIZE * FONT_SCALE
    if c.state == RecoveryState.WIFI:
      self._wifi_title.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - MARGIN * 2, title_h))
      wifi_rect = rl.Rectangle(rect.x + MARGIN, rect.y + title_h + MARGIN + 25, rect.width - MARGIN * 2,
                               rect.height - title_h - 25 - BUTTON_HEIGHT - MARGIN * 3)
      rl.draw_rectangle_rounded(wifi_rect, 0.05, 10, rl.Color(51, 51, 51, 255))
      wifi_content = rl.Rectangle(wifi_rect.x + MARGIN, wifi_rect.y, wifi_rect.width - MARGIN * 2, wifi_rect.height)
      self._wifi_ui.render(wifi_content)
      self._status.set_text(c.network_text)
      self._back_button.set_text("Back")
      self._button_row(rect, [self._back_button])
      return
    self._title.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN + 60, rect.width - MARGIN * 2, title_h))
    if c.state == RecoveryState.WORKING:
      self._working.set_text(f"{c.working_text}... {c.progress}%")
      self._working.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN + 60 + title_h + 60, rect.width - MARGIN * 2, title_h))
      return
    failed = c.state == RecoveryState.FAILED
    self._reason.set_text(c.error if failed else c.reason)
    self._reason.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN + 60 + title_h + 20, rect.width - MARGIN * 2, BODY_FONT_SIZE * FONT_SCALE))
    status = c.network_text
    if c.tunnel_text and not failed:
      status += f"    {c.tunnel_text}"
    self._status.set_text(status)
    self._status.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN + 60 + title_h + 140, rect.width - MARGIN * 2, STATUS_FONT_SIZE * FONT_SCALE))
    self._reinstall_button.set_text("Try again" if failed else "Reinstall IQ.Pilot")
    buttons = [self._wifi_button, self._retry_button, self._reinstall_button]
    if c.restore_available and not failed:
      buttons.insert(2, self._restore_button)
    self._button_row(rect, buttons)


def main():
  controller = None
  try:
    gui_app.init_window("Recovery", 20)
    wifi_manager = NetworkClient()
    wifi_manager.set_active(True)
    controller = RecoveryController(recovery.Paths(), HARDWARE.get_device_type(), HARDWARE.reboot)
    controller.start()
    screen = RecoveryScreen(controller, wifi_manager)
    for should_render in gui_app.render():
      if should_render:
        screen.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
  except Exception as e:
    print(f"Recovery error: {e}")
  finally:
    if controller is not None:
      controller.close()
    gui_app.close()


if __name__ == "__main__":
  main()
