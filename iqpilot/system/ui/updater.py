#!/usr/bin/env python3
import os
import subprocess
import sys

NATIVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "talos", "ui", "onroad", "native", "iqonroad")
NATIVE_FALLBACK_CODES = (3, 5, 127)
NATIVE_WIFI_CODE = 6


def run_native(argv) -> int | None:
  if len(argv) < 3 or not os.access(NATIVE, os.X_OK):
    return None
  assets = os.path.join(os.path.dirname(NATIVE), "..", "..", "..", "assets")
  auto = "--auto" in argv[3:]
  try:
    code = subprocess.run([NATIVE, "--updater", argv[1], "--manifest", argv[2], "--auto", "1" if auto else "0", "--assets", assets],
                          check=False).returncode
  except OSError:
    return None
  if code == NATIVE_WIFI_CODE:
    argv.append("--wifi")
    return None
  return None if code in NATIVE_FALLBACK_CODES else code


if __name__ == "__main__":
  native_code = run_native(sys.argv)
  if native_code is not None:
    sys.exit(native_code)

from iqpilot.system.ui.soft.install import install as _install_soft_ui
_install_soft_ui()

import threading
import raylib_nb as rl
from enum import IntEnum
from iqpilot.system.hardware import HARDWARE
from iqpilot.system.ui.lib.application import gui_app, FontWeight, FONT_SCALE
from iqpilot.system.ui.lib.os_update import run_updater
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.network.client import NetworkClient
from iqpilot.system.ui.widgets.button import Button, ButtonStyle, FullRoundedButton
from iqpilot.system.ui.widgets.label import gui_text_box, gui_label, UnifiedLabel
from iqpilot.system.ui.widgets.network import WifiManagerUI
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.system.ui.mici_setup import NetworkSetupPage, FailedPage, NetworkConnectivityMonitor


class Screen(IntEnum):
  PROMPT = 0
  WIFI = 1
  PROGRESS = 2
  FAILED = 3


class UpdaterScreen(Widget):
  def __init__(self, updater, manifest, loading_text, downloading_text):
    super().__init__()
    self.updater = updater
    self.manifest = manifest
    self.current_screen = Screen.PROMPT
    self.progress_value = 0
    self.progress_text = loading_text
    self.downloading_text = downloading_text
    self.failure_reason: str | None = None
    self.update_thread: threading.Thread | None = None

  def set_current_screen(self, screen: Screen):
    self.current_screen = screen

  def install_update(self):
    self.set_current_screen(Screen.PROGRESS)
    self.progress_value = 0
    self.progress_text = self.downloading_text
    self.failure_reason = None
    self.update_thread = threading.Thread(target=self._run_update_process, daemon=True)
    self.update_thread.start()

  def _run_update_process(self):
    try:
      self.failure_reason = run_updater([self.updater, "--swap", self.manifest], self._update_progress)
    except OSError as e:
      self.failure_reason = str(e)
    if self.failure_reason is None:
      HARDWARE.reboot()
    else:
      self._update_failed(self.failure_reason)

  def _update_progress(self, text, percent):
    self.progress_text = text
    if percent is not None:
      self.progress_value = percent

  def _update_failed(self, reason):
    raise NotImplementedError

  def close(self):
    pass


def run_updater_window(screen):
  if len(sys.argv) < 3:
    print("Usage: updater.py <updater_path> <manifest_path>")
    sys.exit(1)

  try:
    gui_app.init_window("System Update")
    updater = screen(sys.argv[1], sys.argv[2])
    try:
      auto = "--auto" in sys.argv[3:]
      if auto:
        updater.install_update()
      elif "--wifi" in sys.argv[3:]:
        updater.set_current_screen(Screen.WIFI)
      for should_render in gui_app.render():
        if should_render:
          updater.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
        if auto and updater.update_thread is not None and not updater.update_thread.is_alive() and updater.failure_reason is not None:
          sys.exit(1)
    finally:
      updater.close()
  finally:
    gui_app.close()


MARGIN = 50


BUTTON_HEIGHT = 160


BUTTON_WIDTH = 400


PROGRESS_BAR_HEIGHT = 72


TITLE_FONT_SIZE = 80


BODY_FONT_SIZE = 65


PROGRESS_BG_COLOR = rl.Color(41, 41, 41, 255)


PROGRESS_COLOR = rl.Color(54, 77, 239, 255)


class TiciUpdater(UpdaterScreen):
  def __init__(self, updater_path, manifest_path):
    super().__init__(updater_path, manifest_path, "Loading...", "Downloading...")
    self.wifi_manager_ui = WifiManagerUI(NetworkClient())

    self._wifi_button = Button("Connect to Wi-Fi", click_callback=lambda: self.set_current_screen(Screen.WIFI))
    self._install_button = Button("Install", click_callback=self.install_update, button_style=ButtonStyle.PRIMARY)
    self._back_button = Button("Back", click_callback=lambda: self.set_current_screen(Screen.PROMPT))
    self._reboot_button = Button("Reboot", click_callback=lambda: HARDWARE.reboot())

  def _update_failed(self, reason):
    self.progress_text = "Update failed"

  def render_prompt_screen(self, rect: rl.Rectangle):
    title_rect = rl.Rectangle(MARGIN + 50, 250, rect.width - MARGIN * 2 - 100, TITLE_FONT_SIZE * FONT_SCALE)
    gui_label(title_rect, "Update Required", TITLE_FONT_SIZE, font_weight=FontWeight.BOLD)

    desc_text = ("An operating system update is required. Connect your device to Wi-Fi for the fastest update experience. " +
                 "The download size is approximately 1GB.")

    desc_rect = rl.Rectangle(MARGIN + 50, 250 + TITLE_FONT_SIZE * FONT_SCALE + 75, rect.width - MARGIN * 2 - 100, BODY_FONT_SIZE * FONT_SCALE * 4)
    gui_text_box(desc_rect, desc_text, BODY_FONT_SIZE)

    button_y = rect.height - MARGIN - BUTTON_HEIGHT
    button_width = (rect.width - MARGIN * 3) // 2

    wifi_button_rect = rl.Rectangle(MARGIN, button_y, button_width, BUTTON_HEIGHT)
    self._wifi_button.render(wifi_button_rect)

    install_button_rect = rl.Rectangle(MARGIN * 2 + button_width, button_y, button_width, BUTTON_HEIGHT)
    self._install_button.render(install_button_rect)

  def render_wifi_screen(self, rect: rl.Rectangle):
    wifi_rect = rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - MARGIN * 2,
                             rect.height - BUTTON_HEIGHT - MARGIN * 3)
    rl.draw_rectangle_rounded(wifi_rect, 0.035, 10, rl.Color(51, 51, 51, 255))
    wifi_content_rect = rl.Rectangle(wifi_rect.x + 50, wifi_rect.y, wifi_rect.width - 100, wifi_rect.height)
    self.wifi_manager_ui.render(wifi_content_rect)

    back_button_rect = rl.Rectangle(MARGIN, rect.height - MARGIN - BUTTON_HEIGHT, BUTTON_WIDTH, BUTTON_HEIGHT)
    self._back_button.render(back_button_rect)

  def render_progress_screen(self, rect: rl.Rectangle):
    title_rect = rl.Rectangle(MARGIN + 100, 330, rect.width - MARGIN * 2 - 200, 100)
    gui_label(title_rect, self.progress_text, 90, font_weight=FontWeight.SEMI_BOLD)

    bar_rect = rl.Rectangle(MARGIN + 100, 330 + 100 + 100, rect.width - MARGIN * 2 - 200, PROGRESS_BAR_HEIGHT)
    rl.draw_rectangle_rounded(bar_rect, 0.5, 10, PROGRESS_BG_COLOR)

    progress_width = (bar_rect.width * self.progress_value) / 100
    if progress_width > 0:
      progress_rect = rl.Rectangle(bar_rect.x, bar_rect.y, progress_width, bar_rect.height)
      rl.draw_rectangle_rounded(progress_rect, 0.5, 10, PROGRESS_COLOR)

    if self.failure_reason:
      reason_rect = rl.Rectangle(bar_rect.x, bar_rect.y + PROGRESS_BAR_HEIGHT + 50, bar_rect.width, BODY_FONT_SIZE * FONT_SCALE * 4)
      gui_text_box(reason_rect, self.failure_reason, BODY_FONT_SIZE)

      reboot_rect = rl.Rectangle(MARGIN + 100, rect.height - MARGIN - BUTTON_HEIGHT, BUTTON_WIDTH, BUTTON_HEIGHT)
      self._reboot_button.render(reboot_rect)

  def _render(self, rect: rl.Rectangle):
    if self.current_screen == Screen.PROMPT:
      self.render_prompt_screen(rect)
    elif self.current_screen == Screen.WIFI:
      self.render_wifi_screen(rect)
    elif self.current_screen == Screen.PROGRESS:
      self.render_progress_screen(rect)


class MiciUpdater(UpdaterScreen):
  def __init__(self, updater_path, manifest_path):
    super().__init__(updater_path, manifest_path, "loading", "downloading")
    self._wifi_manager = NetworkClient()
    self._wifi_manager.set_active(True)

    self._network_setup_page = NetworkSetupPage(self._wifi_manager, self.install_update, self.show_prompt)

    self._network_monitor = NetworkConnectivityMonitor()
    self._network_monitor.start()

    self._continue_button = FullRoundedButton("continue")
    self._continue_button.set_click_callback(lambda: self.set_current_screen(Screen.WIFI))

    self._title_label = UnifiedLabel("update required", 48, text_color=rl.Color(255, 115, 0, 255),
                                     font_weight=FontWeight.DISPLAY)
    self._subtitle_label = UnifiedLabel("The download size is approximately 1GB.", 36,
                                        text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                                        font_weight=FontWeight.ROMAN)

    self._update_failed_page = FailedPage(HARDWARE.reboot, self.show_prompt,
                                          title="update failed")

  def show_prompt(self):
    self.set_current_screen(Screen.PROMPT)

  def set_current_screen(self, screen: Screen):
    if self.current_screen != screen:
      if screen == Screen.WIFI:
        self._network_setup_page.show_event()
      else:
        self._network_setup_page.hide_event()
    super().set_current_screen(screen)

  def _update_progress(self, text, percent):
    super()._update_progress(text.lower(), percent)

  def _update_failed(self, reason):
    self._update_failed_page.set_reason(reason)
    self.set_current_screen(Screen.FAILED)

  def render_prompt_screen(self, rect: rl.Rectangle):
    self._title_label.render(rl.Rectangle(
      rect.x + 8,
      rect.y - 5,
      rect.width,
      48,
    ))

    subtitle_width = rect.width - 16
    subtitle_height = self._subtitle_label.get_content_height(int(subtitle_width))
    self._subtitle_label.render(rl.Rectangle(
      rect.x + 8,
      rect.y + 48,
      subtitle_width,
      subtitle_height,
    ))

    self._continue_button.render(rl.Rectangle(
      rect.x + 8,
      rect.y + rect.height - self._continue_button.rect.height,
      self._continue_button.rect.width,
      self._continue_button.rect.height,
    ))

  def render_progress_screen(self, rect: rl.Rectangle):
    title_rect = rl.Rectangle(self._rect.x + 6, self._rect.y - 5, self._rect.width - 12, self._rect.height - 8)
    if ' ' in self.progress_text:
      font_size = 62
    else:
      font_size = 82
    gui_text_box(title_rect, self.progress_text, font_size, font_weight=FontWeight.DISPLAY,
                 color=rl.Color(255, 255, 255, int(255 * 0.9)))

    progress_value = f"{self.progress_value}%"
    text_height = measure_text_cached(gui_app.font(FontWeight.ROMAN), progress_value, 128).y
    progress_rect = rl.Rectangle(self._rect.x + 6, self._rect.y + self._rect.height - text_height + 18,
                                 self._rect.width - 12, text_height)
    gui_label(progress_rect, progress_value, 128, font_weight=FontWeight.ROMAN,
              color=rl.Color(255, 255, 255, int(255 * 0.9 * 0.35)))

  def _update_state(self):
    self._wifi_manager.process_callbacks()

  def _render(self, rect: rl.Rectangle):
    if self.current_screen == Screen.PROMPT:
      self.render_prompt_screen(rect)
    elif self.current_screen == Screen.WIFI:
      self._network_setup_page.set_has_internet(self._network_monitor.network_connected.is_set())
      self._network_setup_page.render(rect)
    elif self.current_screen == Screen.PROGRESS:
      self.render_progress_screen(rect)
    elif self.current_screen == Screen.FAILED:
      self._update_failed_page.render(rect)

  def close(self):
    self._network_monitor.stop()


def main():
  if gui_app.big_ui():
    run_updater_window(TiciUpdater)
  else:
    try:
      run_updater_window(MiciUpdater)
    except Exception as e:
      print(f"Updater error: {e}")


if __name__ == "__main__":
  main()
