#!/usr/bin/env python3
from abc import abstractmethod
import threading
import urllib.request
from enum import IntEnum
from collections.abc import Callable

from iqpilot.system.ui.soft.install import install as _install_soft_ui
_install_soft_ui()

import raylib_nb as rl

from iqpilot.system.hardware import HARDWARE
from iqpilot.system.ui.lib import os_move
from iqpilot.system.ui.lib.setup_install import INSTALL_PATH, SetupDownload, leave_iqos5
from iqpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment, TextAlignmentVertical, FONT_SCALE
from iqpilot.system.network.client import NetworkClient
from iqpilot.system.ui.lib.scroll_panel import GuiScrollPanel2
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.widgets.button import (IconButton, SmallButton, WideRoundedButton, SmallerRoundedButton,
                                                SmallCircleIconButton, WidishRoundedButton, SmallRedPillButton,
                                                FullRoundedButton)
from iqpilot.system.ui.widgets.label import UnifiedLabel
from iqpilot.system.ui.widgets.slider import LargerSlider, SmallSlider
from iqpilot.talos.ui.mici.layouts.settings.network.wifi_ui import WifiUIMici
from iqpilot.talos.ui.mici.widgets.stock_dialog import BigInputDialog

try:
  from iqpilot.cereal import log
  NetworkType = log.DeviceState.NetworkType
except ImportError:
  NetworkType = None

NETWORK_CHECK_URL = "https://zeus.iqlvbs.com"
IQPILOT_INSTALLER_URL = "IQLvbs/release"
USER_AGENT = f"AGNOSSetup-{HARDWARE.get_os_version()}"



class NetworkConnectivityMonitor:
  def __init__(self, should_check: Callable[[], bool] | None = None, check_interval: float = 1.0):
    self.network_connected = threading.Event()
    self.wifi_connected = threading.Event()
    self._should_check = should_check or (lambda: True)
    self._check_interval = check_interval
    self._stop_event = threading.Event()
    self._thread: threading.Thread | None = None

  def start(self):
    self._stop_event.clear()
    if self._thread is None or not self._thread.is_alive():
      self._thread = threading.Thread(target=self._run, daemon=True)
      self._thread.start()

  def stop(self):
    if self._thread is not None:
      self._stop_event.set()
      self._thread.join()
      self._thread = None

  def reset(self):
    self.network_connected.clear()
    self.wifi_connected.clear()

  def _run(self):
    if self._stop_event.wait(timeout=2.0):
      return
    while not self._stop_event.is_set():
      if self._should_check():
        try:
          request = urllib.request.Request(NETWORK_CHECK_URL, method="HEAD")
          urllib.request.urlopen(request, timeout=1.0)
          self.network_connected.set()
          if NetworkType is not None and HARDWARE.get_network_type() == NetworkType.wifi:
            self.wifi_connected.set()
        except Exception:
          self.reset()
      else:
        self.reset()

      if self._stop_event.wait(timeout=self._check_interval):
        break


class SetupState(IntEnum):
  GETTING_STARTED = 0
  NETWORK_SETUP = 1
  NETWORK_SETUP_CUSTOM_SOFTWARE = 8
  SOFTWARE_SELECTION = 2
  DOWNLOADING = 4
  DOWNLOAD_FAILED = 5
  CUSTOM_SOFTWARE_WARNING = 6
  OS_UPDATE_CONFIRM = 9


def code_card(ble_setup) -> tuple[str, str, bool] | None:
  if ble_setup is None:
    return None
  if ble_setup.snapshot().get("phone_active"):
    return "PHONE CONNECTED", "use app", False
  card = ble_setup.card
  if not card:
    return None
  if card == "locked":
    return "FINISH ON SCREEN", "- - -", False
  code, _, notice = card.partition(" ")
  head = {"wait": "TOO MANY TRIES, WAIT", "new": "NEW SETUP CODE"}.get(notice, "KONN3KT SETUP CODE")
  return head, f"{code[:3]} {code[3:]}", True


class StartPage(Widget):
  def __init__(self, ble_setup: Callable = lambda: None):
    super().__init__()
    self._ble_setup = ble_setup
    self._card_head = UnifiedLabel("", 28, text_color=rl.Color(255, 255, 255, 0x96), font_weight=FontWeight.DISPLAY,
                                   alignment=TextAlignment.CENTER, alignment_vertical=TextAlignmentVertical.MIDDLE)
    self._card_code = UnifiedLabel("", 72, text_color=rl.Color(255, 255, 255, int(255 * 0.9)), font_weight=FontWeight.DISPLAY,
                                   alignment=TextAlignment.CENTER, alignment_vertical=TextAlignmentVertical.MIDDLE)

    self._title = UnifiedLabel("start", 64, text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                               font_weight=FontWeight.DISPLAY, alignment=TextAlignment.CENTER,
                               alignment_vertical=TextAlignmentVertical.MIDDLE)

    self._start_bg_txt = gui_app.texture("icons_mici/setup/green_button.png", 520, 224)
    self._start_bg_pressed_txt = gui_app.texture("icons_mici/setup/green_button_pressed.png", 520, 224)

  def _render(self, rect: rl.Rectangle):
    draw_x = rect.x + (rect.width - self._start_bg_txt.width) / 2
    draw_y = rect.y + (rect.height - self._start_bg_txt.height) / 2
    texture = self._start_bg_pressed_txt if self.is_pressed else self._start_bg_txt
    rl.draw_texture(texture, int(draw_x), int(draw_y), rl.WHITE)

    ble_setup = self._ble_setup()
    card = code_card(ble_setup)
    if card is None:
      self._title.render(rect)
      return
    head, code, shows_code = card
    self._card_head.set_text(head)
    self._card_code.set_text(code)
    self._title.render(rl.Rectangle(rect.x, rect.y + 8, rect.width, 90))
    self._card_head.render(rl.Rectangle(rect.x, rect.y + 104, rect.width, 36))
    self._card_code.render(rl.Rectangle(rect.x, rect.y + 140, rect.width, 84))
    if shows_code:
      ble_setup.code_is_shown()


class SoftwareSelectionPage(Widget):
  def __init__(self, use_openpilot_callback: Callable,
               use_custom_software_callback: Callable):
    super().__init__()

    self._openpilot_slider = LargerSlider("slide to install\nIQ.Pilot", use_openpilot_callback)
    self._openpilot_slider.set_enabled(lambda: self.enabled)
    self._custom_software_slider = LargerSlider("slide to use\ncustom software", use_custom_software_callback, green=False)
    self._custom_software_slider.set_enabled(lambda: self.enabled)

  def reset(self):
    self._openpilot_slider.reset()
    self._custom_software_slider.reset()

  def _render(self, rect: rl.Rectangle):
    self._openpilot_slider.set_opacity(1.0 - self._custom_software_slider.slider_percentage)
    self._custom_software_slider.set_opacity(1.0 - self._openpilot_slider.slider_percentage)

    openpilot_rect = rl.Rectangle(
      rect.x + (rect.width - self._openpilot_slider.rect.width) / 2,
      rect.y,
      self._openpilot_slider.rect.width,
      rect.height / 2,
    )
    self._openpilot_slider.render(openpilot_rect)

    custom_software_rect = rl.Rectangle(
      rect.x + (rect.width - self._custom_software_slider.rect.width) / 2,
      rect.y + rect.height / 2,
      self._custom_software_slider.rect.width,
      rect.height / 2,
    )
    self._custom_software_slider.render(custom_software_rect)


def fit_title(label: UnifiedLabel, text: str, room: int, small: int) -> bool:
  label.set_text(text)
  label.set_font_size(64)
  if label.get_content_height(room) <= 64 * FONT_SCALE:
    return False
  label.set_font_size(small)
  return True


class TermsHeader(Widget):
  def __init__(self, text: str, icon_texture: rl.Texture):
    super().__init__()

    self._title = UnifiedLabel(text, 36, text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                               font_weight=FontWeight.BOLD, alignment_vertical=TextAlignmentVertical.MIDDLE,
                               line_height=1.1)
    self._icon_texture = icon_texture

    self.set_rect(rl.Rectangle(0, 0, gui_app.width - 16 * 2, self._icon_texture.height))

  def set_title(self, text: str):
    self._title.set_text(text)

  def set_icon(self, icon_texture: rl.Texture):
    self._icon_texture = icon_texture

  def _render(self, _):
    rl.draw_texture_ex(self._icon_texture, rl.Vector2(self._rect.x, self._rect.y),
                       0.0, 1.0, rl.WHITE)

    title_content_height = self._title.get_content_height(int(self._rect.width - self._icon_texture.width - 16))
    wrapped = title_content_height > 36 * FONT_SCALE
    self._rect.height = max(self._icon_texture.height, title_content_height) if wrapped else self._icon_texture.height
    title_rect = rl.Rectangle(
      self._rect.x + self._icon_texture.width + 16,
      self._rect.y + (self._rect.height - title_content_height) / 2,
      self._rect.width - self._icon_texture.width - 16,
      title_content_height,
    )
    self._title.render(title_rect)


class TermsPage(Widget):
  ITEM_SPACING = 20

  def __init__(self, continue_callback: Callable, back_callback: Callable | None = None,
               back_text: str = "back", continue_text: str = "accept"):
    super().__init__()

    self._scroll_panel = GuiScrollPanel2(horizontal=False)

    self._continue_text = continue_text
    self._continue_slider: bool = continue_text in ("reboot", "power off")
    self._continue_button: WideRoundedButton | FullRoundedButton | SmallSlider
    if self._continue_slider:
      self._continue_button = SmallSlider(continue_text, confirm_callback=continue_callback)
      self._scroll_panel.set_enabled(lambda: not self._continue_button.is_pressed)
    elif back_callback is not None:
      self._continue_button = WideRoundedButton(continue_text)
    else:
      self._continue_button = FullRoundedButton(continue_text)
    self._continue_button.set_enabled(False)
    self._continue_button.set_opacity(0.0)
    self._continue_button.set_touch_valid_callback(self._scroll_panel.is_touch_valid)
    if not self._continue_slider:
      self._continue_button.set_click_callback(continue_callback)

    self._enable_back = back_callback is not None
    self._back_button = SmallButton(back_text)
    self._back_button.set_opacity(0.0)
    self._back_button.set_touch_valid_callback(self._scroll_panel.is_touch_valid)
    self._back_button.set_click_callback(back_callback)

    self._scroll_down_indicator = IconButton(gui_app.texture("icons_mici/setup/scroll_down_indicator.png", 64, 78))
    self._scroll_down_indicator.set_enabled(False)

  def reset(self):
    self._scroll_panel.set_offset(0)
    self._continue_button.set_enabled(False)
    self._continue_button.set_opacity(0.0)
    self._back_button.set_enabled(False)
    self._back_button.set_opacity(0.0)
    self._scroll_down_indicator.set_opacity(1.0)

  def show_event(self):
    super().show_event()
    self.reset()

  @property
  @abstractmethod
  def _content_height(self):
    pass

  @property
  def _scrolled_down_offset(self):
    return -self._content_height + (self._continue_button.rect.height + 16 + 30)

  @abstractmethod
  def _render_content(self, scroll_offset):
    pass

  def _render(self, _):
    scroll_offset = round(self._scroll_panel.update(self._rect, self._content_height + self._continue_button.rect.height + 16))

    if scroll_offset <= self._scrolled_down_offset:
      if self._enable_back:
        self._back_button.set_enabled(True)
        self._back_button.set_opacity(1.0, smooth=True)
      self._continue_button.set_enabled(True)
      self._continue_button.set_opacity(1.0, smooth=True)
      self._scroll_down_indicator.set_opacity(0.0, smooth=True)
    else:
      self._back_button.set_enabled(False)
      self._back_button.set_opacity(0.0, smooth=True)
      self._continue_button.set_enabled(False)
      self._continue_button.set_opacity(0.0, smooth=True)
      self._scroll_down_indicator.set_opacity(1.0, smooth=True)

    self._render_content(scroll_offset)

    rl.draw_rectangle_gradient_v(int(self._rect.x), int(self._rect.y),
                                 int(self._rect.width), 20, rl.BLACK, rl.BLANK)
    rl.draw_rectangle_gradient_v(int(self._rect.x), int(self._rect.y + self._rect.height - 20),
                                 int(self._rect.width), 20, rl.BLANK, rl.BLACK)

    if self._continue_slider and scroll_offset <= self._scrolled_down_offset:
      self._back_button.set_opacity(1.0 - self._continue_button.slider_percentage)
      self._back_button.set_visible(self._continue_button.slider_percentage < 0.99)

    self._back_button.render(rl.Rectangle(
      self._rect.x + 8,
      self._rect.y + self._rect.height - self._back_button.rect.height,
      self._back_button.rect.width,
      self._back_button.rect.height,
    ))

    continue_x = self._rect.x + 8
    if self._enable_back:
      continue_x = self._rect.x + self._rect.width - self._continue_button.rect.width - 8
    if self._continue_slider:
      continue_x += 8
    self._continue_button.render(rl.Rectangle(
      continue_x,
      self._rect.y + self._rect.height - self._continue_button.rect.height,
      self._continue_button.rect.width,
      self._continue_button.rect.height,
    ))

    self._scroll_down_indicator.render(rl.Rectangle(
      self._rect.x + self._rect.width - self._scroll_down_indicator.rect.width - 8,
      self._rect.y + self._rect.height - self._scroll_down_indicator.rect.height - 8,
      self._scroll_down_indicator.rect.width,
      self._scroll_down_indicator.rect.height,
    ))


class CustomSoftwareWarningPage(TermsPage):
  def __init__(self, continue_callback: Callable, back_callback: Callable):
    super().__init__(continue_callback, back_callback)

    self._title_header = TermsHeader("use caution installing\n3rd party software",
                                     gui_app.texture("icons_mici/setup/warning.png", 66, 60))
    self._body = UnifiedLabel("• It has not been tested by IQ.Lvbs.\n" +
                              "• It may not comply with relevant safety standards.\n" +
                              "• It may cause damage to your device and/or vehicle.\n", 36, text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                              font_weight=FontWeight.ROMAN)

    self._restore_header = TermsHeader("how to backup &\nrestore", gui_app.texture("icons_mici/setup/restore.png", 60, 60))
    self._restore_body = UnifiedLabel("To restore your device to a factory state later, use https://zeus.iqlvbs.com",
                                      36, text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                                      font_weight=FontWeight.ROMAN)

  @property
  def _content_height(self):
    return self._restore_body.rect.y + self._restore_body.rect.height - self._scroll_panel.get_offset()

  def _render_content(self, scroll_offset):
    self._title_header.set_position(self._rect.x + 16, self._rect.y + 8 + scroll_offset)
    self._title_header.render()

    body_rect = rl.Rectangle(
      self._rect.x + 8,
      self._title_header.rect.y + self._title_header.rect.height + self.ITEM_SPACING,
      self._rect.width - 50,
      self._body.get_content_height(int(self._rect.width - 50)),
    )
    self._body.render(body_rect)

    self._restore_header.set_position(self._rect.x + 16, self._body.rect.y + self._body.rect.height + self.ITEM_SPACING)
    self._restore_header.render()

    self._restore_body.render(rl.Rectangle(
      self._rect.x + 8,
      self._restore_header.rect.y + self._restore_header.rect.height + self.ITEM_SPACING,
      self._rect.width - 50,
      self._restore_body.get_content_height(int(self._rect.width - 50)),
    ))


class DownloadingPage(Widget):
  def __init__(self):
    super().__init__()

    self._title_label = UnifiedLabel("downloading", 64, text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                                     font_weight=FontWeight.DISPLAY)
    self._title_height = 64
    self._progress_label = UnifiedLabel("", 128, text_color=rl.Color(255, 255, 255, int(255 * 0.9 * 0.35)),
                                        font_weight=FontWeight.ROMAN, alignment_vertical=TextAlignmentVertical.BOTTOM)

  def set_progress(self, progress: int):
    self._progress_label.set_text(f"{progress}%")

  def set_title(self, title: str):
    self._title_height = 120 if fit_title(self._title_label, title, gui_app.width - 20, 48) else 64

  def _render(self, rect: rl.Rectangle):
    self._title_label.render(rl.Rectangle(
      rect.x + 20,
      rect.y + 10,
      rect.width - 20,
      self._title_height,
    ))

    self._progress_label.render(rl.Rectangle(
      rect.x + 20,
      rect.y + 20,
      rect.width,
      rect.height,
    ))


class FailedPage(Widget):
  def __init__(self, reboot_callback: Callable, retry_callback: Callable, title: str = "download failed"):
    super().__init__()

    self._title_label = UnifiedLabel(title, 64, text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                                     font_weight=FontWeight.DISPLAY)
    self._reason_label = UnifiedLabel("", 36, text_color=rl.Color(255, 255, 255, int(255 * 0.9 * 0.65)),
                                      font_weight=FontWeight.ROMAN)

    self._reboot_button = SmallRedPillButton("reboot")
    self._reboot_button.set_click_callback(reboot_callback)
    self._reboot_button.set_enabled(lambda: self.enabled)

    self._retry_button = WideRoundedButton("retry")
    self._retry_button.set_click_callback(retry_callback)
    self._retry_button.set_enabled(lambda: self.enabled)
    self.set_title(title)

  def set_reason(self, reason: str):
    self._reason_label.set_text(reason)

  def set_title(self, title: str):
    fit_title(self._title_label, title, gui_app.width - 8, 60)

  def set_retry_text(self, text: str):
    self._retry_button.set_text(text)

  def _render(self, rect: rl.Rectangle):
    self._title_label.render(rl.Rectangle(
      rect.x + 8,
      rect.y + 10,
      rect.width,
      64,
    ))

    self._reason_label.render(rl.Rectangle(
      rect.x + 8,
      rect.y + 10 + 64,
      rect.width,
      36,
    ))

    self._reboot_button.render(rl.Rectangle(
      rect.x + 8,
      rect.y + rect.height - self._reboot_button.rect.height,
      self._reboot_button.rect.width,
      self._reboot_button.rect.height,
    ))

    self._retry_button.render(rl.Rectangle(
      rect.x + 8 + self._reboot_button.rect.width + 8,
      rect.y + rect.height - self._retry_button.rect.height,
      self._retry_button.rect.width,
      self._retry_button.rect.height,
    ))


class OsUpdatePage(Widget):
  def __init__(self, decline_callback: Callable, confirm_callback: Callable):
    super().__init__()

    self._title_label = UnifiedLabel("update IQ.OS", 64, text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                                     font_weight=FontWeight.DISPLAY)
    self._body_label = UnifiedLabel("", 36, text_color=rl.Color(255, 255, 255, int(255 * 0.9 * 0.65)),
                                    font_weight=FontWeight.ROMAN)

    self._decline_button = SmallRedPillButton("cancel")
    self._decline_button.set_click_callback(decline_callback)
    self._decline_button.set_enabled(lambda: self.enabled)

    self._confirm_button = WideRoundedButton("update")
    self._confirm_button.set_click_callback(confirm_callback)
    self._confirm_button.set_enabled(lambda: self.enabled)

  def set_versions(self, current: str, required: str, moving_back: bool = False):
    if moving_back:
      family = os_move.os_family(required)
      fit_title(self._title_label, f"move to {family}", gui_app.width - 8, 60)
      self._confirm_button.set_text("move")
      self._body_label.set_text(f"This software needs {required}. This device runs {current}. "
                                + f"Moving installs {family} on the other slot, keeps your Wi-Fi, then reboots into it.")
      return
    fit_title(self._title_label, "update IQ.OS", gui_app.width - 8, 60)
    self._confirm_button.set_text("update")
    self._body_label.set_text(f"This software needs {required}. This device runs {current}. Updating flashes the OS, then reboots.")

  def _render(self, rect: rl.Rectangle):
    self._title_label.render(rl.Rectangle(
      rect.x + 8,
      rect.y + 10,
      rect.width,
      64,
    ))

    self._body_label.render(rl.Rectangle(
      rect.x + 8,
      rect.y + 10 + 64,
      rect.width - 16,
      self._body_label.get_content_height(int(rect.width - 16)),
    ))

    self._decline_button.render(rl.Rectangle(
      rect.x + 8,
      rect.y + rect.height - self._decline_button.rect.height,
      self._decline_button.rect.width,
      self._decline_button.rect.height,
    ))

    self._confirm_button.render(rl.Rectangle(
      rect.x + 8 + self._decline_button.rect.width + 8,
      rect.y + rect.height - self._confirm_button.rect.height,
      self._confirm_button.rect.width,
      self._confirm_button.rect.height,
    ))


class NetworkSetupPage(Widget):
  def __init__(self, wifi_manager, continue_callback: Callable, back_callback: Callable):
    super().__init__()
    self._wifi_ui = WifiUIMici(wifi_manager)

    self._no_wifi_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_slash.png", 58, 50)
    self._wifi_full_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 58, 50)
    self._waiting_text = "waiting for internet..."
    self._network_header = TermsHeader(self._waiting_text, self._no_wifi_txt)

    back_txt = gui_app.texture("icons_mici/setup/back_new.png", 37, 32)
    self._back_button = SmallCircleIconButton(back_txt)
    self._back_button.set_click_callback(back_callback)
    self._back_button.set_enabled(lambda: self.enabled)

    self._wifi_button = SmallerRoundedButton("wifi")
    self._wifi_button.set_click_callback(lambda: gui_app.push_widget(self._wifi_ui))
    self._wifi_button.set_enabled(lambda: self.enabled)

    self._continue_button = WidishRoundedButton("continue")
    self._continue_button.set_enabled(False)
    self._continue_button.set_click_callback(continue_callback)

  def set_has_internet(self, has_internet: bool):
    if has_internet:
      self._network_header.set_title("connected to internet")
      self._network_header.set_icon(self._wifi_full_txt)
      self._continue_button.set_enabled(self.enabled)
    else:
      self._network_header.set_title(self._waiting_text)
      self._network_header.set_icon(self._no_wifi_txt)
      self._continue_button.set_enabled(False)

  def _render(self, _):
    self._network_header.render(rl.Rectangle(
      self._rect.x + 16,
      self._rect.y + 16,
      self._rect.width - 32,
      self._network_header.rect.height,
    ))

    self._back_button.render(rl.Rectangle(
      self._rect.x + 8,
      self._rect.y + self._rect.height - self._back_button.rect.height,
      self._back_button.rect.width,
      self._back_button.rect.height,
    ))

    self._wifi_button.render(rl.Rectangle(
      self._rect.x + 8 + self._back_button.rect.width + 10,
      self._rect.y + self._rect.height - self._wifi_button.rect.height,
      self._wifi_button.rect.width,
      self._wifi_button.rect.height,
    ))

    self._continue_button.render(rl.Rectangle(
      self._rect.x + self._rect.width - self._continue_button.rect.width - 8,
      self._rect.y + self._rect.height - self._continue_button.rect.height,
      self._continue_button.rect.width,
      self._continue_button.rect.height,
    ))


class Setup(SetupDownload, Widget):
  installer_user_agent = USER_AGENT
  install_error_message = "Invalid URL"

  def __init__(self, os_move_only: bool = False):
    super().__init__()
    self.os_move_only = os_move_only
    self.state = SetupState.GETTING_STARTED
    self.failed_url = ""
    self.failed_reason = ""
    self.download_url = ""
    self.download_progress = 0
    self.download_thread = None
    self._wifi_manager = NetworkClient()
    self._wifi_manager.set_active(True)
    self.ble_setup = None
    self._ble_pending_install_url = None
    if not os_move_only:
      self._init_ble_setup(HARDWARE, self._wifi_manager)
    self._network_monitor = NetworkConnectivityMonitor()
    self._network_monitor.start()
    self._prev_has_internet = False
    gui_app.add_nav_stack_tick(self._nav_stack_tick)

    self._start_page = StartPage(lambda: self.ble_setup)
    self._start_page.set_click_callback(self._getting_started_button_callback)

    self._network_setup_page = NetworkSetupPage(self._wifi_manager, self._network_setup_continue_button_callback,
                                                self._network_setup_back_button_callback)
    self._network_setup_page.set_enabled(lambda: self.enabled)

    self._software_selection_page = SoftwareSelectionPage(self._software_selection_continue_button_callback,
                                                          self._software_selection_custom_software_button_callback)
    self._software_selection_page.set_enabled(lambda: self.enabled)

    self._download_failed_page = FailedPage(HARDWARE.reboot, self._download_failed_startover_button_callback)
    self._download_failed_page.set_enabled(lambda: self.enabled)

    self._custom_software_warning_page = CustomSoftwareWarningPage(self._software_selection_custom_software_continue,
                                                                   self._custom_software_warning_back_button_callback)
    self._custom_software_warning_page.set_enabled(lambda: self.enabled)

    self._downloading_page = DownloadingPage()

    self._os_update_coordinator = None
    self._os_update_page = OsUpdatePage(self._os_update_decline, self._os_update_confirm)
    self._os_update_page.set_enabled(lambda: self.enabled)

    if os_move_only:
      self._download_failed_page.set_title("cannot start")
      self._download_failed_page.set_retry_text("start over")
      self._downloading_page.set_title("checking")
      self._set_state(SetupState.DOWNLOADING)
      threading.Thread(target=self._os_move_thread, daemon=True).start()

  def _nav_stack_tick(self):
    has_internet = self._network_monitor.network_connected.is_set()
    if has_internet and not self._prev_has_internet:
      gui_app.pop_widgets_to(self)
    self._prev_has_internet = has_internet

  def _ble_sync(self):
    if self.ble_setup is None:
      return
    if self._ble_pending_install_url is not None:
      url = self._ble_pending_install_url
      self._ble_pending_install_url = None
      if self.state not in (SetupState.DOWNLOADING, SetupState.DOWNLOAD_FAILED, SetupState.OS_UPDATE_CONFIRM):
        self.download(url)
    if self.state == SetupState.DOWNLOAD_FAILED:
      self.ble_setup.set_install_progress("failed", 0, self.failed_reason)

  def _update_state(self):
    self._ble_sync()
    self._wifi_manager.process_callbacks()

  def _set_state(self, state: SetupState):
    self.state = state
    if self.state == SetupState.SOFTWARE_SELECTION:
      self._software_selection_page.reset()
    elif self.state == SetupState.CUSTOM_SOFTWARE_WARNING:
      self._custom_software_warning_page.reset()

    if self.state in (SetupState.NETWORK_SETUP, SetupState.NETWORK_SETUP_CUSTOM_SOFTWARE):
      self._network_setup_page.show_event()
      self._network_monitor.reset()
    else:
      self._network_setup_page.hide_event()

  def _render(self, rect: rl.Rectangle):
    if self.state == SetupState.GETTING_STARTED:
      self._start_page.render(rect)
    elif self.state in (SetupState.NETWORK_SETUP, SetupState.NETWORK_SETUP_CUSTOM_SOFTWARE):
      self.render_network_setup(rect)
    elif self.state == SetupState.SOFTWARE_SELECTION:
      self._software_selection_page.render(rect)
    elif self.state == SetupState.CUSTOM_SOFTWARE_WARNING:
      self._custom_software_warning_page.render(rect)
    elif self.state == SetupState.DOWNLOADING:
      self.render_downloading(rect)
    elif self.state == SetupState.DOWNLOAD_FAILED:
      self._download_failed_page.render(rect)
    elif self.state == SetupState.OS_UPDATE_CONFIRM:
      self._os_update_page.render(rect)

  def _custom_software_warning_back_button_callback(self):
    self._set_state(SetupState.SOFTWARE_SELECTION)

  def _getting_started_button_callback(self):
    self._set_state(SetupState.SOFTWARE_SELECTION)

  def _software_selection_continue_button_callback(self):
    self.use_iqpilot()

  def _software_selection_custom_software_button_callback(self):
    self._set_state(SetupState.CUSTOM_SOFTWARE_WARNING)

  def _software_selection_custom_software_continue(self):
    self._set_state(SetupState.NETWORK_SETUP_CUSTOM_SOFTWARE)

  def _download_failed_startover_button_callback(self):
    if self.os_move_only:
      os_move.abandon()
      gui_app.request_close()
      return
    self._set_state(SetupState.GETTING_STARTED)

  def _network_setup_back_button_callback(self):
    self._set_state(SetupState.SOFTWARE_SELECTION)

  def _network_setup_continue_button_callback(self):
    if self.state == SetupState.NETWORK_SETUP:
      self.download(IQPILOT_INSTALLER_URL)
    elif self.state == SetupState.NETWORK_SETUP_CUSTOM_SOFTWARE:
      def handle_keyboard_result(text):
        url = text.strip()
        if url:
          self.download(url)

      keyboard = BigInputDialog("custom software URL", confirm_callback=handle_keyboard_result)
      gui_app.push_widget(keyboard)

  def close(self):
    self._network_monitor.stop()

  def render_network_setup(self, rect: rl.Rectangle):
    has_internet = self._network_monitor.network_connected.is_set()
    self._network_setup_page.set_has_internet(has_internet)
    self._network_setup_page.render(rect)

  def render_downloading(self, rect: rl.Rectangle):
    self._downloading_page.set_progress(self.download_progress)
    self._downloading_page.render(rect)

  def use_iqpilot(self):
    self._set_state(SetupState.NETWORK_SETUP)

  def download(self, url: str):
    self._set_state(SetupState.DOWNLOADING)

    self.start_download(url)

  def _prompt_os_update(self, coordinator):
    if coordinator is None:
      if self._os_update_coordinator is not None and self._os_update_coordinator.moving_back:
        self._downloading_page.set_title(f"installing {os_move.os_family(self._os_update_coordinator.required)}")
      self._os_update_coordinator = coordinator
      self._set_state(SetupState.DOWNLOADING)
      return
    self._os_update_coordinator = coordinator
    self._os_update_page.set_versions(coordinator.current, coordinator.required, coordinator.moving_back)
    self._set_state(SetupState.OS_UPDATE_CONFIRM)

  def _set_download_progress(self, percent, _note=None):
    self.download_progress = percent
    self._downloading_page.set_progress(percent)

  @staticmethod
  def _incompatible_version_message(error):
    return "Incompatible IQ.Pilot version"

  def download_failed(self, url: str, reason: str):
    self.failed_url = url
    self.failed_reason = reason
    self._download_failed_page.set_reason(reason)
    self._set_state(SetupState.DOWNLOAD_FAILED)

  def _os_move_thread(self):
    label = self._os_move_label()
    move = os_move.plan_move(INSTALL_PATH, HARDWARE.get_device_type())
    if move is None:
      gui_app.request_close()
      return
    family = os_move.os_family(move.required)
    step = os_move.stage(move)
    if step == os_move.BOOTGUARD:
      self._downloading_page.set_title(f"restoring {os_move.os_family(move.current)}")
      return
    if step == os_move.RETURNED:
      self.download_failed(label, f"{family} did not start, so the device came back to {move.current}.")
      return
    if step == os_move.CONFIRM:
      os_move.hold_bootguard()
      if not leave_iqos5(move, None, self.download_failed, label, self._prompt_os_update, self._set_download_progress):
        os_move.release_bootguard()
        return
    self._downloading_page.set_title(f"rebooting into {family}")
    try:
      HARDWARE.reboot()
    except Exception:
      self.download_failed(label, f"{family} is installed. Reboot to continue.")


def main(os_move_only: bool = False):
  try:
    gui_app.init_window("Setup")
    setup = Setup(os_move_only)
    gui_app.push_widget(setup)
    for _ in gui_app.render():
      pass
    setup.close()
  except Exception as e:
    print(f"Setup error: {e}")
  finally:
    gui_app.close()


if __name__ == "__main__":
  main()
