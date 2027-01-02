#!/usr/bin/env python3
import os
import threading
import time
import urllib.request
from enum import IntEnum
import shutil

from iqpilot.system.ui.soft.install import install as _install_soft_ui
_install_soft_ui()

import raylib_nb as rl

from iqpilot.common.utils import run_cmd
from iqpilot.system.hardware import HARDWARE
from iqpilot.system.ui.lib import os_move
from iqpilot.system.ui.lib.setup_install import CONTINUE, CONTINUE_PATH, TMP_CONTINUE_PATH, INSTALL_PATH, VALID_CACHE_PATH
from iqpilot.system.ui.lib.setup_install import INSTALLER_DESTINATION_PATH, SetupDownload, leave_iqos5
from iqpilot.system.ui.lib.scroll_panel import GuiScrollPanel
from iqpilot.system.ui.lib.application import gui_app, FontWeight, FONT_SCALE, TextAlignment, TextAlignmentVertical
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.widgets.button import Button, ButtonStyle, ButtonRadio
from iqpilot.system.ui.widgets.keyboard import Keyboard
from iqpilot.system.ui.widgets.label import Label
from iqpilot.system.network.client import NetworkClient
from iqpilot.system.ui.widgets.network import WifiManagerUI

try:
  from iqpilot.cereal import log
  NetworkType = log.DeviceState.NetworkType
except ImportError:
  NetworkType = None

MARGIN = 50
TITLE_FONT_SIZE = 90
NEXT_BUTTON_WIDTH = 310
BODY_FONT_SIZE = 80
BUTTON_HEIGHT = 160
BUTTON_SPACING = 50

NETWORK_CHECK_URL = "https://zeus.iqlvbs.com"
IQPILOT_BETA_URL = "IQLvbs/beta"
IQPILOT_RELEASE_URL = "IQLvbs/release"
USER_AGENT = f"AGNOSSetup-{HARDWARE.get_os_version()}"


INSTALLER_SOURCE_PATH = "/usr/iq/installer" if os.path.isdir("/usr/iq") else "/usr/comma/installer"


class SetupState(IntEnum):
  LOW_VOLTAGE = 0
  GETTING_STARTED = 1
  NETWORK_SETUP = 2
  SOFTWARE_SELECTION = 3
  CUSTOM_SOFTWARE = 4
  DOWNLOADING = 5
  DOWNLOAD_FAILED = 6
  CUSTOM_SOFTWARE_WARNING = 7
  IQPILOT_BRANCH_SELECTION = 8
  OS_UPDATE_CONFIRM = 9


class Setup(SetupDownload, Widget):
  installer_user_agent = USER_AGENT
  install_error_message = "Ensure the entered URL is valid, and the device's internet connection is good."

  def __init__(self, os_move_only: bool = False):
    super().__init__()
    self.os_move_only = os_move_only
    self.state = SetupState.GETTING_STARTED
    self.network_check_thread = None
    self.network_connected = threading.Event()
    self.wifi_connected = threading.Event()
    self.stop_network_check_thread = threading.Event()
    self.failed_url = ""
    self.failed_reason = ""
    self.download_url = ""
    self.download_progress = 0
    self.download_thread = None
    self.wifi_manager = NetworkClient()
    self.wifi_manager.set_active(True)
    self.wifi_ui = WifiManagerUI(self.wifi_manager)
    self.keyboard = Keyboard()

    self.ble_setup = None
    self._ble_pending_install_url = None
    if not os_move_only:
      self._init_ble_setup(HARDWARE, self.wifi_manager)
    self.warning = gui_app.texture("icons/warning.png", 150, 150)
    self.checkmark = gui_app.texture("icons/circled_check.png", 100, 100)

    self._low_voltage_title_label = Label("WARNING: Low Voltage", TITLE_FONT_SIZE, FontWeight.MEDIUM, TextAlignment.LEFT,
                                          text_color=rl.Color(255, 89, 79, 255), text_padding=20)
    self._low_voltage_body_label = Label("Power your device in a car with a harness or proceed at your own risk.", BODY_FONT_SIZE,
                                         text_alignment=TextAlignment.LEFT, text_padding=20)
    self._low_voltage_continue_button = Button("Continue", self._low_voltage_continue_button_callback)
    self._low_voltage_poweroff_button = Button("Power Off", HARDWARE.shutdown)

    self._getting_started_button = Button("", self._getting_started_button_callback, button_style=ButtonStyle.PRIMARY, border_radius=0)
    self._getting_started_title_label = Label("Getting Started", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT, text_padding=20)
    self._getting_started_body_label = Label("Before we get on the road, let's finish installation and cover some details.",
                                             BODY_FONT_SIZE, text_alignment=TextAlignment.LEFT, text_padding=20)

    self.iqpilot_url = IQPILOT_RELEASE_URL

    self._software_selection_iqpilot_button = ButtonRadio("IQ.Pilot", self.checkmark, font_size=BODY_FONT_SIZE, text_padding=80)
    self._software_selection_openpilot_button = ButtonRadio("Upstream openpilot", self.checkmark, font_size=BODY_FONT_SIZE, text_padding=80)
    self._software_selection_custom_software_button = ButtonRadio("Custom Software", self.checkmark, font_size=BODY_FONT_SIZE, text_padding=80)
    self._software_selection_continue_button = Button("Continue", self._software_selection_continue_button_callback,
                                                      button_style=ButtonStyle.PRIMARY)
    self._software_selection_continue_button.set_enabled(False)
    self._software_selection_back_button = Button("Back", self._software_selection_back_button_callback)
    self._software_selection_title_label = Label("Choose Software to Use", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT,
                                                 text_padding=20)

    self._iqpilot_branch_beta_button = ButtonRadio("Beta", self.checkmark, font_size=BODY_FONT_SIZE, text_padding=80)
    self._iqpilot_branch_release_button = ButtonRadio("Release", self.checkmark, font_size=BODY_FONT_SIZE, text_padding=80)
    self._iqpilot_branch_continue_button = Button("Continue", self._iqpilot_branch_continue_button_callback,
                                                  button_style=ButtonStyle.PRIMARY)
    self._iqpilot_branch_continue_button.set_enabled(False)
    self._iqpilot_branch_back_button = Button("Back", self._iqpilot_branch_back_button_callback)
    self._iqpilot_branch_title_label = Label("Branch:", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT,
                                             text_padding=20)

    self._download_failed_reboot_button = Button("Reboot device", HARDWARE.reboot)
    self._download_failed_startover_button = Button("Start over", self._download_failed_startover_button_callback, button_style=ButtonStyle.PRIMARY)
    self._download_failed_title_label = Label("Download Failed", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT, text_padding=20)
    self._download_failed_url_label = Label("", 52, FontWeight.NORMAL, TextAlignment.LEFT, text_padding=20)
    self._download_failed_body_label = Label("", BODY_FONT_SIZE, text_alignment=TextAlignment.LEFT, text_padding=20)

    self._network_setup_back_button = Button("Back", self._network_setup_back_button_callback)
    self._network_setup_continue_button = Button("Waiting for internet", self._network_setup_continue_button_callback,
                                                 button_style=ButtonStyle.PRIMARY)
    self._network_setup_continue_button.set_enabled(False)
    self._network_setup_title_label = Label("Connect to Wi-Fi", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT, text_padding=20)

    self._custom_software_warning_continue_button = Button("Scroll to continue", self._custom_software_warning_continue_button_callback,
                                                           button_style=ButtonStyle.PRIMARY)
    self._custom_software_warning_continue_button.set_enabled(False)
    self._custom_software_warning_back_button = Button("Back", self._custom_software_warning_back_button_callback)
    self._custom_software_warning_title_label = Label("WARNING: Custom Software", 81, FontWeight.BOLD, TextAlignment.LEFT,
                                                      text_color=rl.Color(255, 89, 79, 255),
                                                      text_padding=60)
    self._custom_software_warning_body_label = Label("Use caution when installing third-party software.\n\n"
                                                     + "⚠️ It has not been tested by IQ.Lvbs.\n\n"
                                                     + "⚠️ It may not comply with relevant safety standards.\n\n"
                                                     + "⚠️ It may cause damage to your device and/or vehicle.\n\n"
                                                     + "If you'd like to proceed, use https://zeus.iqlvbs.com "
                                                     + "to restore your device to a factory state later.",
                                                     68, text_alignment=TextAlignment.LEFT,
                                                     text_alignment_vertical=TextAlignmentVertical.TOP, text_padding=60)
    self._custom_software_warning_body_scroll_panel = GuiScrollPanel()

    self._os_update_coordinator = None
    self._os_update_title_label = Label("Update IQ.OS", TITLE_FONT_SIZE, FontWeight.BOLD, TextAlignment.LEFT, text_padding=20)
    self._os_update_body_label = Label("", BODY_FONT_SIZE, text_alignment=TextAlignment.LEFT, text_padding=20)
    self._os_update_decline_button = Button("Cancel", self._os_update_decline)
    self._os_update_confirm_button = Button("Update", self._os_update_confirm, button_style=ButtonStyle.PRIMARY)

    self._downloading_body_label = Label("Downloading...", TITLE_FONT_SIZE, FontWeight.MEDIUM, text_padding=20)
    self._ble_eyebrow_label = Label("KONN3KT SETUP CODE", 26, FontWeight.BOLD, TextAlignment.CENTER,
                                    text_color=rl.Color(255, 255, 255, 150))
    self._ble_locked_label = Label("FINISH ON SCREEN", 26, FontWeight.BOLD, TextAlignment.CENTER,
                                   text_color=rl.Color(255, 255, 255, 150))
    self._ble_code_label = Label("", 56, FontWeight.BOLD, TextAlignment.CENTER,
                                 text_color=rl.Color(255, 255, 255, 240))
    self._ble_connected_label = Label("Phone connected - continue in app", 28, FontWeight.MEDIUM,
                                      TextAlignment.CENTER, text_color=rl.Color(16, 185, 129, 255))

    try:
      with open("/sys/class/hwmon/hwmon1/in1_input") as f:
        voltage = float(f.read().strip()) / 1000.0
        if voltage < 7:
          self.state = SetupState.LOW_VOLTAGE
    except (FileNotFoundError, ValueError):
      self.state = SetupState.LOW_VOLTAGE

    if os_move_only:
      self._download_failed_title_label.set_text("Cannot Start Software")
      self._downloading_body_label.set_text("Checking software...")
      self.state = SetupState.DOWNLOADING
      threading.Thread(target=self._os_move_thread, daemon=True).start()

  def _ble_sync(self):
    if self.ble_setup is None:
      return
    if self._ble_pending_install_url is not None:
      url = self._ble_pending_install_url
      self._ble_pending_install_url = None
      self.iqpilot_url = url
      if self.state not in (SetupState.DOWNLOADING, SetupState.DOWNLOAD_FAILED, SetupState.OS_UPDATE_CONFIRM):
        self.download(url)
    if self.state == SetupState.DOWNLOAD_FAILED:
      self.ble_setup.set_install_progress("failed", 0, self.failed_reason)

  def _render_ble_overlay(self, rect: rl.Rectangle):
    if self.ble_setup is None or self.state in (SetupState.DOWNLOADING, SetupState.LOW_VOLTAGE):
      return
    snap = self.ble_setup.snapshot()

    margin = 24
    if snap.get("phone_active"):
      chip_w, chip_h = 700, 64
      chip_x = int(rect.x + rect.width - chip_w - margin)
      chip_y = int(rect.y + margin)
      chip = rl.Rectangle(chip_x, chip_y, chip_w, chip_h)
      rl.draw_rectangle_rounded(chip, 0.5, 12, rl.Color(12, 12, 14, 225))
      rl.draw_circle(chip_x + 42, chip_y + chip_h // 2, 8, rl.Color(16, 185, 129, 255))
      self._ble_connected_label.render(rl.Rectangle(chip_x + 60, chip_y + (chip_h - 32) / 2, chip_w - 90, 36))
    else:
      chip_w, chip_h = 430, 132
      chip_x = int(rect.x + rect.width - chip_w - margin)
      chip_y = int(rect.y + margin)
      chip = rl.Rectangle(chip_x, chip_y, chip_w, chip_h)
      rl.draw_rectangle_rounded(chip, 0.3, 12, rl.Color(12, 12, 14, 225))
      rl.draw_rectangle(chip_x, chip_y + chip_h - 3, chip_w, 3, rl.Color(16, 185, 129, 255))
      code = self.ble_setup.code
      locked = code == "locked"
      spaced = "  ".join(code) if code and not locked else "- - -"
      self._ble_code_label.set_text(spaced)
      (self._ble_locked_label if locked else self._ble_eyebrow_label).render(rl.Rectangle(chip_x, chip_y + 18, chip_w, 30))
      self._ble_code_label.render(rl.Rectangle(chip_x, chip_y + 54, chip_w, 62))
      if code and not locked:
        self.ble_setup.code_is_shown()

  def _render(self, rect: rl.Rectangle):
    self._ble_sync()
    self.wifi_manager.process_callbacks()
    if self.state == SetupState.LOW_VOLTAGE:
      self.render_low_voltage(rect)
    elif self.state == SetupState.GETTING_STARTED:
      self.render_getting_started(rect)
    elif self.state == SetupState.NETWORK_SETUP:
      self.render_network_setup(rect)
    elif self.state == SetupState.SOFTWARE_SELECTION:
      self.render_software_selection(rect)
    elif self.state == SetupState.CUSTOM_SOFTWARE_WARNING:
      self.render_custom_software_warning(rect)
    elif self.state == SetupState.IQPILOT_BRANCH_SELECTION:
      self.render_iqpilot_branch_selection(rect)
    elif self.state == SetupState.CUSTOM_SOFTWARE:
      self.render_custom_software()
    elif self.state == SetupState.DOWNLOADING:
      self.render_downloading(rect)
    elif self.state == SetupState.DOWNLOAD_FAILED:
      self.render_download_failed(rect)
    elif self.state == SetupState.OS_UPDATE_CONFIRM:
      self.render_os_update_confirm(rect)
    self._render_ble_overlay(rect)

  def _low_voltage_continue_button_callback(self):
    self.state = SetupState.GETTING_STARTED

  def _custom_software_warning_back_button_callback(self):
    self.state = SetupState.SOFTWARE_SELECTION

  def _custom_software_warning_continue_button_callback(self):
    self.state = SetupState.NETWORK_SETUP
    self.stop_network_check_thread.clear()
    self.start_network_check()

  def _getting_started_button_callback(self):
    self.state = SetupState.SOFTWARE_SELECTION

  def _software_selection_back_button_callback(self):
    self.state = SetupState.GETTING_STARTED

  def _software_selection_continue_button_callback(self):
    if self._software_selection_iqpilot_button.selected:
      self.state = SetupState.IQPILOT_BRANCH_SELECTION
    elif self._software_selection_openpilot_button.selected:
      self.use_openpilot()
    else:
      self.state = SetupState.CUSTOM_SOFTWARE_WARNING

  def _iqpilot_branch_back_button_callback(self):
    self.state = SetupState.SOFTWARE_SELECTION

  def _iqpilot_branch_continue_button_callback(self):
    self.iqpilot_url = IQPILOT_BETA_URL if self._iqpilot_branch_beta_button.selected else IQPILOT_RELEASE_URL
    self.state = SetupState.NETWORK_SETUP
    self.stop_network_check_thread.clear()
    self.start_network_check()

  def _download_failed_startover_button_callback(self):
    if self.os_move_only:
      os_move.abandon()
      gui_app.request_close()
      return
    self.state = SetupState.GETTING_STARTED

  def _network_setup_back_button_callback(self):
    self.state = SetupState.SOFTWARE_SELECTION

  def _network_setup_continue_button_callback(self):
    self.stop_network_check_thread.set()
    if self._software_selection_iqpilot_button.selected:
      self.download(self.iqpilot_url)
    elif self._software_selection_openpilot_button.selected:
      self.use_baked_installer()
    else:
      self.state = SetupState.CUSTOM_SOFTWARE

  def render_low_voltage(self, rect: rl.Rectangle):
    rl.draw_texture(self.warning, int(rect.x + 150), int(rect.y + 110), rl.WHITE)

    self._low_voltage_title_label.render(rl.Rectangle(rect.x + 150, rect.y + 110 + 150 + 100, rect.width - 500 - 150, TITLE_FONT_SIZE * FONT_SCALE))
    self._low_voltage_body_label.render(rl.Rectangle(rect.x + 150, rect.y + 110 + 150 + 150, rect.width - 500, BODY_FONT_SIZE * FONT_SCALE * 3))

    button_width = (rect.width - MARGIN * 3) / 2
    button_y = rect.height - MARGIN - BUTTON_HEIGHT
    self._low_voltage_poweroff_button.render(rl.Rectangle(rect.x + MARGIN, button_y, button_width, BUTTON_HEIGHT))
    self._low_voltage_continue_button.render(rl.Rectangle(rect.x + MARGIN * 2 + button_width, button_y, button_width, BUTTON_HEIGHT))

  def render_getting_started(self, rect: rl.Rectangle):
    self._getting_started_title_label.render(rl.Rectangle(rect.x + 165, rect.y + 280, rect.width - 265, TITLE_FONT_SIZE * FONT_SCALE))
    self._getting_started_body_label.render(rl.Rectangle(rect.x + 165, rect.y + 280 + TITLE_FONT_SIZE * FONT_SCALE, rect.width - 500,
                                                         BODY_FONT_SIZE * FONT_SCALE * 3))

    btn_rect = rl.Rectangle(rect.width - NEXT_BUTTON_WIDTH, 0, NEXT_BUTTON_WIDTH, rect.height)
    self._getting_started_button.render(btn_rect)
    triangle = gui_app.texture("images/button_continue_triangle.png", 54, int(btn_rect.height))
    rl.draw_texture_v(triangle, rl.Vector2(btn_rect.x + btn_rect.width / 2 - triangle.width / 2, btn_rect.height / 2 - triangle.height / 2), rl.WHITE)

  def check_network_connectivity(self):
    self.stop_network_check_thread.wait(2.0)
    while not self.stop_network_check_thread.is_set():
      if self.state == SetupState.NETWORK_SETUP:
        try:
          urllib.request.urlopen(NETWORK_CHECK_URL, timeout=2)
          self.network_connected.set()
          if NetworkType is not None and HARDWARE.get_network_type() == NetworkType.wifi:
            self.wifi_connected.set()
          else:
            self.wifi_connected.clear()
        except Exception:
          self.network_connected.clear()
      self.stop_network_check_thread.wait(1)

  def start_network_check(self):
    if self.network_check_thread is None or not self.network_check_thread.is_alive():
      self.network_check_thread = threading.Thread(target=self.check_network_connectivity, daemon=True)
      self.network_check_thread.start()

  def close(self):
    if self.network_check_thread is not None:
      self.stop_network_check_thread.set()
      self.network_check_thread.join()

  def render_network_setup(self, rect: rl.Rectangle):
    self._network_setup_title_label.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - MARGIN * 2, TITLE_FONT_SIZE * FONT_SCALE))

    wifi_rect = rl.Rectangle(rect.x + MARGIN, rect.y + TITLE_FONT_SIZE * FONT_SCALE + MARGIN + 25, rect.width - MARGIN * 2,
                             rect.height - TITLE_FONT_SIZE * FONT_SCALE - 25 - BUTTON_HEIGHT - MARGIN * 3)
    rl.draw_rectangle_rounded(wifi_rect, 0.05, 10, rl.Color(51, 51, 51, 255))
    wifi_content_rect = rl.Rectangle(wifi_rect.x + MARGIN, wifi_rect.y, wifi_rect.width - MARGIN * 2, wifi_rect.height)
    self.wifi_ui.render(wifi_content_rect)

    button_width = (rect.width - BUTTON_SPACING - MARGIN * 2) / 2
    button_y = rect.height - BUTTON_HEIGHT - MARGIN

    self._network_setup_back_button.render(rl.Rectangle(rect.x + MARGIN, button_y, button_width, BUTTON_HEIGHT))

    continue_enabled = self.network_connected.is_set()
    self._network_setup_continue_button.set_enabled(continue_enabled)
    continue_text = ("Continue" if self.wifi_connected.is_set() else "Continue without Wi-Fi") if continue_enabled else "Waiting for internet"
    self._network_setup_continue_button.set_text(continue_text)
    self._network_setup_continue_button.render(rl.Rectangle(rect.x + MARGIN + button_width + BUTTON_SPACING, button_y, button_width, BUTTON_HEIGHT))

  def render_software_selection(self, rect: rl.Rectangle):
    self._software_selection_title_label.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - MARGIN * 2, TITLE_FONT_SIZE * FONT_SCALE))

    radio_height = 185
    radio_spacing = 25

    self._software_selection_continue_button.set_enabled(False)

    base_y = rect.y + TITLE_FONT_SIZE * FONT_SCALE + MARGIN * 2

    iqpilot_rect = rl.Rectangle(rect.x + MARGIN, base_y, rect.width - MARGIN * 2, radio_height)
    self._software_selection_iqpilot_button.render(iqpilot_rect)
    if self._software_selection_iqpilot_button.selected:
      self._software_selection_continue_button.set_enabled(True)
      self._software_selection_openpilot_button.selected = False
      self._software_selection_custom_software_button.selected = False

    openpilot_rect = rl.Rectangle(rect.x + MARGIN, base_y + (radio_height + radio_spacing), rect.width - MARGIN * 2, radio_height)
    self._software_selection_openpilot_button.render(openpilot_rect)
    if self._software_selection_openpilot_button.selected:
      self._software_selection_continue_button.set_enabled(True)
      self._software_selection_iqpilot_button.selected = False
      self._software_selection_custom_software_button.selected = False

    custom_rect = rl.Rectangle(rect.x + MARGIN, base_y + 2 * (radio_height + radio_spacing), rect.width - MARGIN * 2, radio_height)
    self._software_selection_custom_software_button.render(custom_rect)
    if self._software_selection_custom_software_button.selected:
      self._software_selection_continue_button.set_enabled(True)
      self._software_selection_iqpilot_button.selected = False
      self._software_selection_openpilot_button.selected = False

    button_width = (rect.width - BUTTON_SPACING - MARGIN * 2) / 2
    button_y = rect.height - BUTTON_HEIGHT - MARGIN

    self._software_selection_back_button.render(rl.Rectangle(rect.x + MARGIN, button_y, button_width, BUTTON_HEIGHT))
    self._software_selection_continue_button.render(rl.Rectangle(rect.x + MARGIN + button_width + BUTTON_SPACING, button_y, button_width, BUTTON_HEIGHT))

  def render_iqpilot_branch_selection(self, rect: rl.Rectangle):
    self._iqpilot_branch_title_label.render(rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - MARGIN * 2, TITLE_FONT_SIZE * FONT_SCALE))

    radio_height = 230
    radio_spacing = 30

    self._iqpilot_branch_continue_button.set_enabled(False)

    base_y = rect.y + TITLE_FONT_SIZE * FONT_SCALE + MARGIN * 2

    beta_rect = rl.Rectangle(rect.x + MARGIN, base_y, rect.width - MARGIN * 2, radio_height)
    self._iqpilot_branch_beta_button.render(beta_rect)
    if self._iqpilot_branch_beta_button.selected:
      self._iqpilot_branch_continue_button.set_enabled(True)
      self._iqpilot_branch_release_button.selected = False

    release_rect = rl.Rectangle(rect.x + MARGIN, base_y + (radio_height + radio_spacing), rect.width - MARGIN * 2, radio_height)
    self._iqpilot_branch_release_button.render(release_rect)
    if self._iqpilot_branch_release_button.selected:
      self._iqpilot_branch_continue_button.set_enabled(True)
      self._iqpilot_branch_beta_button.selected = False

    button_width = (rect.width - BUTTON_SPACING - MARGIN * 2) / 2
    button_y = rect.height - BUTTON_HEIGHT - MARGIN

    self._iqpilot_branch_back_button.render(rl.Rectangle(rect.x + MARGIN, button_y, button_width, BUTTON_HEIGHT))
    self._iqpilot_branch_continue_button.render(rl.Rectangle(rect.x + MARGIN + button_width + BUTTON_SPACING, button_y, button_width, BUTTON_HEIGHT))

  def render_downloading(self, rect: rl.Rectangle):
    self._downloading_body_label.render(rl.Rectangle(rect.x, rect.y + rect.height / 2 - TITLE_FONT_SIZE * FONT_SCALE / 2, rect.width,
                                                     TITLE_FONT_SIZE * FONT_SCALE))

  def render_download_failed(self, rect: rl.Rectangle):
    self._download_failed_title_label.render(rl.Rectangle(rect.x + 117, rect.y + 185, rect.width - 117, TITLE_FONT_SIZE * FONT_SCALE))
    self._download_failed_url_label.set_text(self.failed_url)
    self._download_failed_url_label.render(rl.Rectangle(rect.x + 117, rect.y + 185 + TITLE_FONT_SIZE * FONT_SCALE + 67, rect.width - 117 - 100, 64))

    self._download_failed_body_label.set_text(self.failed_reason)
    self._download_failed_body_label.render(rl.Rectangle(rect.x + 117, rect.y, rect.width - 117 - 100, rect.height))

    button_width = (rect.width - BUTTON_SPACING - MARGIN * 2) / 2
    button_y = rect.height - BUTTON_HEIGHT - MARGIN
    self._download_failed_reboot_button.render(rl.Rectangle(rect.x + MARGIN, button_y, button_width, BUTTON_HEIGHT))
    self._download_failed_startover_button.render(rl.Rectangle(rect.x + MARGIN + button_width + BUTTON_SPACING, button_y, button_width, BUTTON_HEIGHT))

  def render_os_update_confirm(self, rect: rl.Rectangle):
    self._os_update_title_label.render(rl.Rectangle(rect.x + 117, rect.y + 185, rect.width - 117, TITLE_FONT_SIZE * FONT_SCALE))
    self._os_update_body_label.render(rl.Rectangle(rect.x + 117, rect.y, rect.width - 117 - 100, rect.height))

    button_width = (rect.width - BUTTON_SPACING - MARGIN * 2) / 2
    button_y = rect.height - BUTTON_HEIGHT - MARGIN
    self._os_update_decline_button.render(rl.Rectangle(rect.x + MARGIN, button_y, button_width, BUTTON_HEIGHT))
    self._os_update_confirm_button.render(rl.Rectangle(rect.x + MARGIN + button_width + BUTTON_SPACING, button_y, button_width, BUTTON_HEIGHT))

  def render_custom_software_warning(self, rect: rl.Rectangle):
    warn_rect = rl.Rectangle(rect.x, rect.y, rect.width, 1500)
    offset = self._custom_software_warning_body_scroll_panel.update(rect, warn_rect)

    button_width = (rect.width - MARGIN * 3) / 2
    button_y = rect.height - MARGIN - BUTTON_HEIGHT

    rl.begin_scissor_mode(int(rect.x), int(rect.y), int(rect.width), int(button_y - BODY_FONT_SIZE * FONT_SCALE))
    y_offset = rect.y + offset
    self._custom_software_warning_title_label.render(rl.Rectangle(rect.x + 50, y_offset + MARGIN, rect.width - 265, TITLE_FONT_SIZE * FONT_SCALE))
    body_y = y_offset + TITLE_FONT_SIZE * FONT_SCALE + MARGIN * 2
    self._custom_software_warning_body_label.render(rl.Rectangle(rect.x + 50, body_y, rect.width - 50, BODY_FONT_SIZE * FONT_SCALE * 3))
    rl.end_scissor_mode()

    self._custom_software_warning_back_button.render(rl.Rectangle(rect.x + MARGIN, button_y, button_width, BUTTON_HEIGHT))
    self._custom_software_warning_continue_button.render(rl.Rectangle(rect.x + MARGIN * 2 + button_width, button_y, button_width, BUTTON_HEIGHT))
    if offset < (rect.height - warn_rect.height):
      self._custom_software_warning_continue_button.set_enabled(True)
      self._custom_software_warning_continue_button.set_text("Continue")

  def render_custom_software(self):
    def handle_keyboard_result(result):
      if result == 1:
        url = self.keyboard.text
        self.keyboard.clear()
        if url:
          self.download(url)

      elif result == 0:
        self.state = SetupState.SOFTWARE_SELECTION

    self.keyboard.reset(min_text_size=1)
    self.keyboard.set_title("Enter URL", "for Custom Software")
    gui_app.set_modal_overlay(self.keyboard, callback=handle_keyboard_result)

  def use_openpilot(self):
    if os.path.isdir(INSTALL_PATH) and os.path.isfile(VALID_CACHE_PATH):
      os.remove(VALID_CACHE_PATH)
      with open(TMP_CONTINUE_PATH, "w") as f:
        f.write(CONTINUE)
      run_cmd(["chmod", "+x", TMP_CONTINUE_PATH])
      os.sync()
      shutil.move(TMP_CONTINUE_PATH, CONTINUE_PATH)
      self.use_baked_installer()
    else:
      self.state = SetupState.NETWORK_SETUP
      self.stop_network_check_thread.clear()
      self.start_network_check()

  def use_baked_installer(self):
    shutil.copyfile(INSTALLER_SOURCE_PATH, INSTALLER_DESTINATION_PATH)

    time.sleep(0.1)
    gui_app.request_close()

  def download(self, url: str):
    self.state = SetupState.DOWNLOADING

    self.start_download(url)

  def _prompt_os_update(self, coordinator):
    if coordinator is None:
      moving_back = self._os_update_coordinator is not None and self._os_update_coordinator.moving_back
      if moving_back:
        self._downloading_body_label.set_text(f"Installing {os_move.os_family(self._os_update_coordinator.required)}...")
      self._os_update_coordinator = coordinator
      self.state = SetupState.DOWNLOADING
      return
    self._os_update_coordinator = coordinator
    if coordinator.moving_back:
      family = os_move.os_family(coordinator.required)
      self._os_update_title_label.set_text(f"Move to {family}")
      self._os_update_confirm_button.set_text("Move")
      self._os_update_body_label.set_text(f"This software needs {coordinator.required}. This device runs {coordinator.current}.\n\n"
                                          + f"Moving installs {family} on the other slot, keeps your Wi-Fi networks, then reboots into it.")
    else:
      self._os_update_title_label.set_text("Update IQ.OS")
      self._os_update_confirm_button.set_text("Update")
      self._os_update_body_label.set_text(f"This software needs {coordinator.required}. This device runs {coordinator.current}.\n\n"
                                          + "Updating flashes the OS, then reboots.")
    self.state = SetupState.OS_UPDATE_CONFIRM

  def _set_download_progress(self, percent):
    self.download_progress = percent

  @staticmethod
  def _incompatible_version_message(error):
    return error.read().decode("utf-8")

  def download_failed(self, url: str, reason: str):
    self.failed_url = url
    self.failed_reason = reason
    self.state = SetupState.DOWNLOAD_FAILED

  def _os_move_thread(self):
    label = self._os_move_label()
    move = os_move.plan_move(INSTALL_PATH, HARDWARE.get_device_type())
    if move is None:
      gui_app.request_close()
      return
    family = os_move.os_family(move.required)
    step = os_move.stage(move)
    if step == os_move.BOOTGUARD:
      self._downloading_body_label.set_text(f"{family} did not start. Restoring the previous software...")
      return
    if step == os_move.RETURNED:
      self.download_failed(label, f"{family} did not start on this device, so it came back to {move.current}. "
                           + "Start over to choose other software.")
      return
    if step == os_move.CONFIRM:
      os_move.hold_bootguard()
      if not leave_iqos5(move, None, self.download_failed, label, self._prompt_os_update,
                         lambda percent, note: self._downloading_body_label.set_text(f"Installing {family}... {percent}%")):
        os_move.release_bootguard()
        return
    self._downloading_body_label.set_text(f"Rebooting into {family}...")
    try:
      HARDWARE.reboot()
    except Exception:
      self.download_failed(label, f"{family} is installed, but the device did not reboot. Reboot it to continue.")


def main(os_move_only: bool = False):
  try:
    gui_app.init_window("Setup", 20)
    setup = Setup(os_move_only)
    for should_render in gui_app.render():
      if should_render:
        setup.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    setup.close()
  except Exception as e:
    print(f"Setup error: {e}")
  finally:
    gui_app.close()


if __name__ == "__main__":
  main()
