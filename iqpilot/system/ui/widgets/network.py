"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from enum import IntEnum
from functools import partial
from collections.abc import Callable
from typing import cast
import threading

import raylib_nb as rl
from iqpilot.system.ui.lib.application import gui_app, TextAlignment
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.scroll_panel import GuiScrollPanel
from iqpilot.system.network.client import NetworkClient, SecurityType, Network, MeteredType
from iqpilot.system.network.hotspot import normalize_hotspot_ssid
from iqpilot.system.modem.line_status import line_active, metered_locked
from iqpilot.system.wireguard import tunnel as wireguard
from iqpilot.system.tailscale import tailnet
from iqpilot.system.tailscale.tailnet import Action, TailState
from iqpilot.system.tailscale.tailnet import TailStatus, describe
from iqpilot.system.ui.lib.application import FontWeight
from iqpilot.system.ui.lib.qr_texture import QrTexture
from iqpilot.system.ui.lib.text_measure import wrap_text
from iqpilot.system.ui.widgets.button import IconButton
from iqpilot.system.ui.widgets import DialogResult, Widget
from iqpilot.system.ui.widgets.button import ButtonStyle, Button
from iqpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from iqpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from iqpilot.system.network import minimal_activity
from iqpilot.system.ui.widgets.keyboard import Keyboard
from iqpilot.system.ui.widgets.label import gui_label
from iqpilot.system.ui.widgets.scroller_tici import Scroller
from iqpilot.system.ui.widgets.list_view import ButtonAction, ListItem, ToggleAction, button_item, text_item

if gui_app.iqpilot_ui():
  from iqpilot.system.ui.iqwidgets.widgets.list_view import button_item
  from iqpilot.system.ui.iqwidgets.widgets.list_view import IQListItem as ListItem
  from iqpilot.system.ui.iqwidgets.widgets.list_view import IQToggleAction as ToggleAction

try:
  from iqpilot.common.params import Params
  from iqpilot.talos.ui.ui_state import ui_state
except Exception:
  Params = None
  ui_state = None

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 64
ITEM_HEIGHT = 160
ICON_SIZE = 50

STRENGTH_ICONS = [
  "icons/wifi_strength_low.png",
  "icons/wifi_strength_medium.png",
  "icons/wifi_strength_high.png",
  "icons/wifi_strength_full.png",
]

TEAL = rl.Color(16, 185, 169, 255)


GREY = rl.Color(160, 166, 174, 255)


class TailscaleLoginDialog(Widget):
  def __init__(self, status: Callable[[], TailStatus]):
    super().__init__()
    self._status = status
    self._qr = QrTexture(dark=False, border=4)
    self._close_btn = IconButton(gui_app.texture("icons/iq/close.png", 80, 80))
    self._close_btn.set_click_callback(self.close)

  def close(self):
    self._qr.release()
    gui_app.set_modal_overlay(None)

  def _update_state(self):
    if self._status().state == TailState.CONNECTED:
      self.close()

  def _render(self, rect: rl.Rectangle) -> int:
    rl.clear_background(rl.Color(20, 21, 24, 255))
    status = self._status()
    margin = 70
    content = rl.Rectangle(rect.x + margin, rect.y + margin, rect.width - 2 * margin, rect.height - 2 * margin)
    self._close_btn.render(rl.Rectangle(content.x - 20, content.y - 20, 120, 120))
    left_width = int(content.width * 0.5 - 15)
    y = content.y + 120

    title_font = gui_app.font(FontWeight.NORMAL)
    for line in wrap_text(title_font, tr("Sign in to Tailscale"), 75, left_width):
      rl.draw_text_ex(title_font, line, rl.Vector2(content.x, y), 75, 0.0, rl.WHITE)
      y += 75
    y += 40

    if status.state == TailState.NEEDS_LOGIN and status.auth_url:
      steps = [tr("Scan the QR code with your phone"), tr("Sign in with your Tailscale account"),
               tr("This device joins your tailnet automatically")]
    else:
      steps = [describe(status)]
    body = gui_app.font(FontWeight.BOLD)
    for step in steps:
      for line in wrap_text(body, step, 45, left_width):
        rl.draw_text_ex(body, line, rl.Vector2(content.x, y), 45, 0.0, rl.WHITE)
        y += 52
      y += 20
    if status.auth_url:
      small = gui_app.font(FontWeight.NORMAL)
      for line in wrap_text(small, status.auth_url, 34, left_width)[:3]:
        rl.draw_text_ex(small, line, rl.Vector2(content.x, y), 34, 0.0, GREY)
        y += 40

    self._qr.update(status.auth_url if status.state == TailState.NEEDS_LOGIN else "")
    right_width = content.width // 2 - 20
    qr_size = min(right_width, content.height) - 40
    self._qr.draw(rl.Rectangle(content.x + left_width + 40 + (right_width - qr_size) // 2, content.y, qr_size, qr_size))
    return -1


def draw_spinner(cx: float, cy: float, radius: float, color: rl.Color = TEAL):
  ang = (rl.get_time() * 280) % 360
  inner = radius * 0.72
  rl.draw_ring(rl.Vector2(cx, cy), inner, radius, 0, 360, 48, rl.Color(255, 255, 255, 26))
  rl.draw_ring(rl.Vector2(cx, cy), inner, radius, ang, ang + 100, 32, color)


class PanelType(IntEnum):
  WIFI = 0
  ADVANCED = 1
  ESIM = 2


FAILURE_TEXT = {
  "no_ip": "NO IP ADDRESS",
  "no_internet": "NO INTERNET",
  "bad_password": "INVALID PASSWORD",
  "auth_failed": "COULDN'T JOIN",
  "not_in_range": "NOT IN RANGE",
}


class UIState(IntEnum):
  IDLE = 0
  CONNECTING = 1
  NEEDS_AUTH = 2
  SHOW_FORGET_CONFIRM = 3
  FORGETTING = 4
  DISCONNECTING = 5


class NavButton(Widget):
  def __init__(self, text: str | Callable[[], str]):
    super().__init__()
    self.text = text
    self.set_rect(rl.Rectangle(0, 0, 400, 100))

  def _render(self, _):
    color = rl.Color(70, 74, 82, 255) if self.is_pressed else rl.Color(52, 55, 62, 255)
    rl.draw_rectangle_rounded(self._rect, 0.6, 10, color)
    text = self.text() if callable(self.text) else self.text
    gui_label(self.rect, text, font_size=60, alignment=TextAlignment.CENTER)


class NetworkUI(Widget):
  def __init__(self, wifi_manager: NetworkClient):
    super().__init__()
    self._wifi_manager = wifi_manager
    self._current_panel: PanelType = PanelType.WIFI
    self._wifi_panel = WifiManagerUI(wifi_manager)
    self._advanced_panel = AdvancedNetworkSettings(wifi_manager)
    from iqpilot.system.ui.widgets.esim import EsimPanel
    self._esim_panel = EsimPanel()
    self._back_button = NavButton(lambda: tr("Back"))
    self._back_button.set_click_callback(lambda: self._set_current_panel(PanelType.WIFI))
    self._advanced_button = NavButton(lambda: tr("Advanced"))
    self._advanced_button.set_click_callback(lambda: self._set_current_panel(PanelType.ADVANCED))
    self._esim_button = NavButton(lambda: tr("eSIM"))
    self._esim_button.set_click_callback(lambda: self._set_current_panel(PanelType.ESIM))
    self._esim_supported = False
    threading.Thread(target=self._detect_esim_support, daemon=True).start()

  def _detect_esim_support(self):
    try:
      self._esim_supported = self._esim_panel.is_supported()
    except Exception:
      self._esim_supported = False

  def show_event(self):
    if self._current_panel != PanelType.WIFI:
      self._set_current_panel(PanelType.WIFI)
    else:
      self._wifi_panel.show_event()

  def hide_event(self):
    if self._current_panel == PanelType.WIFI:
      self._wifi_panel.hide_event()
    elif self._current_panel == PanelType.ESIM:
      self._esim_panel.hide_event()

  def _render(self, _):
    content_rect = rl.Rectangle(self._rect.x, self._rect.y + self._back_button.rect.height + 40,
                                self._rect.width, self._rect.height - self._back_button.rect.height - 40)
    if self._current_panel == PanelType.WIFI:
      self._wifi_panel.render(content_rect)
      right_x = self._rect.x + self._rect.width - self._advanced_button.rect.width
      self._advanced_button.set_position(right_x, self._rect.y + 20)
      self._advanced_button.render()
      if self._esim_supported:
        esim_x = right_x - self._esim_button.rect.width - 20
        self._esim_button.set_position(esim_x, self._rect.y + 20)
        self._esim_button.render()
    elif self._current_panel == PanelType.ESIM:
      self._back_button.set_position(self._rect.x, self._rect.y + 20)
      self._back_button.render()
      self._esim_panel.render(content_rect)
    else:
      self._back_button.set_position(self._rect.x, self._rect.y + 20)
      self._back_button.render()
      self._advanced_panel.render(content_rect)

  def _set_current_panel(self, panel: PanelType):
    if panel == self._current_panel:
      return

    if self._current_panel == PanelType.WIFI:
      self._wifi_panel.hide_event()
    elif self._current_panel == PanelType.ESIM:
      self._esim_panel.hide_event()

    self._current_panel = panel

    if self._current_panel == PanelType.WIFI:
      self._wifi_panel.show_event()
    elif self._current_panel == PanelType.ESIM:
      self._esim_panel.show_event()


class AdvancedNetworkSettings(Widget):
  def __init__(self, wifi_manager: NetworkClient):
    super().__init__()
    self._wifi_manager = wifi_manager
    self._wifi_manager.add_callbacks(networks_updated=self._on_network_updated)
    self._params = Params()

    self._keyboard = Keyboard(max_text_size=MAX_PASSWORD_LENGTH, min_text_size=MIN_PASSWORD_LENGTH, show_password_toggle=True)

    self._tethering_action, tethering_btn = self._toggle_row(lambda: tr("Enable Tethering"), False, self._toggle_tethering)

    self._tethering_password_action = ButtonAction(lambda: tr("EDIT"))
    tethering_password_btn = ListItem(lambda: tr("Tethering Password"), action_item=self._tethering_password_action, callback=self._edit_tethering_password)

    hotspot_name_btn = button_item(lambda: tr("Hotspot Name"), lambda: tr("EDIT"), callback=self._edit_hotspot_name)
    hotspot_name_btn.action_item.set_value(lambda: self._wifi_manager.tethering_ssid)

    roaming_enabled = self._params.get_bool("GsmRoaming")
    self._roaming_action, self._roaming_btn = self._toggle_row(lambda: tr("Enable Roaming"), roaming_enabled, self._toggle_roaming)

    cellular_metered = self._params.get_bool("GsmMetered")
    self._cellular_metered_action, self._cellular_metered_btn = self._toggle_row(
      lambda: tr("Cellular Metered"), cellular_metered, self._toggle_cellular_metered,
      description=lambda: tr("Prevent large data uploads when on a metered cellular connection"))

    self._apn_btn = button_item(lambda: tr("APN Setting"), lambda: tr("EDIT"), callback=self._edit_apn)

    self._wifi_metered_action, wifi_metered_btn = self._toggle_row(lambda: tr("Wi-Fi Metered"), False, self._toggle_wifi_metered)

    minimal_enabled, _ssids = minimal_activity.read_settings(self._params)
    self._minimal_action, self._minimal_btn = self._toggle_row(
      lambda: tr("Minimal Network Activity"), minimal_enabled, self._toggle_minimal_network,
      description=lambda: tr("Upload no logs, routes or camera files on any network. Settings, notifications, updates and error reports still work."))
    self._bypass_dialog: MultiOptionDialog | None = None
    self._bypass_btn = button_item(lambda: tr("Home Network Bypass"), lambda: tr("EDIT"),
                                   description=self._bypass_description, callback=self._edit_bypass_networks)

    self._speedtest_result = ""
    self._speedtest_running = False
    self._wireguard_installed = wireguard.installed()
    self._wireguard_status = wireguard.read_status()
    self._wireguard_action, self._wireguard_btn = self._toggle_row(lambda: tr("WireGuard"), wireguard.enabled(), self._toggle_wireguard,
                                                                   description=lambda: wireguard.details(self._wireguard_status))
    self._wireguard_status_item = text_item(lambda: tr("WireGuard Status"), lambda: wireguard.describe(self._wireguard_status))
    self._wireguard_btn.set_visible(lambda: self._wireguard_installed)
    self._wireguard_status_item.set_visible(lambda: self._wireguard_installed)
    self._wireguard_frame = 0
    self._tailscale_status = tailnet.read_status()
    self._tailscale_action, self._tailscale_btn = self._toggle_row(lambda: tr("Tailscale"), tailnet.enabled(), self._toggle_tailscale,
                                                                   description=lambda: tailnet.details(self._tailscale_status))
    self._tailscale_status_item = text_item(lambda: tr("Tailscale Status"), lambda: tailnet.describe(self._tailscale_status))
    self._tailscale_login_btn = button_item(lambda: tr("Tailscale Sign In"), lambda: tr("SIGN IN"), callback=self._tailscale_login)
    self._tailscale_login_btn.set_visible(lambda: self._tailscale_status.state in (TailState.NEEDS_LOGIN, TailState.NEEDS_APPROVAL))
    self._tailscale_logout_btn = button_item(lambda: tr("Tailscale Sign Out"), lambda: tr("SIGN OUT"),
                                             callback=lambda: tailnet.request(Action.LOGOUT))
    self._tailscale_logout_btn.set_visible(lambda: self._tailscale_status.state in (TailState.CONNECTED, TailState.NEEDS_APPROVAL))
    self._tailscale_remove_btn = button_item(lambda: tr("Remove Tailscale"), lambda: tr("REMOVE"), callback=self._tailscale_remove)
    self._tailscale_remove_btn.set_visible(lambda: self._tailscale_status.state != TailState.NOT_INSTALLED)
    items: list[Widget] = [
      tethering_btn,
      hotspot_name_btn,
      tethering_password_btn,
      text_item(lambda: tr("IP Address"), lambda: self._wifi_manager.ipv4_address),
      text_item(lambda: tr("Cellular Carrier"), lambda: self._modem_field("carrier")),
      text_item(lambda: tr("Cellular IPv4"), lambda: self._modem_field("ipv4")),
      text_item(lambda: tr("Cellular IPv6"), lambda: self._modem_field("ipv6")),
      button_item(lambda: tr("Speed Test"), lambda: tr("RUNNING") if self._speedtest_running else tr("RUN"),
                  description=lambda: tr("Measures ping, download and upload on the active connection"),
                  callback=self._run_speedtest),
      text_item(lambda: tr("Speed Test Result"), lambda: self._speedtest_result or (tr("running...") if self._speedtest_running else "")),
      self._wireguard_btn,
      self._wireguard_status_item,
      self._tailscale_btn,
      self._tailscale_status_item,
      self._tailscale_login_btn,
      self._tailscale_logout_btn,
      self._tailscale_remove_btn,
      self._roaming_btn,
      self._apn_btn,
      self._cellular_metered_btn,
      wifi_metered_btn,
      self._minimal_btn,
      self._bypass_btn,
      button_item(lambda: tr("Hidden Network"), lambda: tr("CONNECT"), callback=self._connect_to_hidden_network),
    ]

    self._scroller = Scroller(items, line_separator=True, spacing=0)

    metered = self._params.get_bool("GsmMetered")
    self._wifi_manager.update_gsm_settings(roaming_enabled, self._params.get("GsmApn") or "", metered)

  @staticmethod
  def _toggle_row(title, initial_state: bool, handler: Callable[[], None], description=None):
    if gui_app.iqpilot_ui():
      action = ToggleAction(initial_state=initial_state, callback=lambda _state: handler())
      return action, ListItem(title, description=description, action_item=action)
    action = ToggleAction(initial_state=initial_state)
    return action, ListItem(title, description=description, action_item=action, callback=handler)

  def _modem_field(self, what: str) -> str:
    try:
      import json
      with open("/run/iq-modem/state.json") as f:
        st = json.load(f)
    except (OSError, ValueError):
      return ""
    reg = st.get("registration") or {}
    ip = st.get("ip") or {}
    if what == "carrier":
      name = reg.get("operator") or ""
      tech = (st.get("access_technology") or "").upper()
      return f"{name} ({tech})" if name and tech and tech != "NONE" else name
    if what == "ipv4":
      return ip.get("ip") or ""
    return (st.get("ip6") or {}).get("ip") or ""

  def _run_speedtest(self):
    if self._speedtest_running:
      return
    self._speedtest_running = True
    self._speedtest_result = ""

    def work():
      import shutil
      import subprocess
      exe = shutil.which("speedtest-cli") or "/usr/bin/speedtest-cli"
      try:
        out = subprocess.run([exe, "--simple", "--secure"], capture_output=True, text=True, timeout=120)
        lines = [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
        self._speedtest_result = "  ".join(lines) if out.returncode == 0 and lines else tr("Speed test failed")
      except (OSError, subprocess.TimeoutExpired):
        self._speedtest_result = tr("Speed test failed")
      self._speedtest_running = False

    threading.Thread(target=work, daemon=True).start()

  def _on_network_updated(self, networks: list[Network]):
    self._tethering_action.set_enabled(True)
    self._tethering_action.set_state(self._wifi_manager.is_tethering_active())
    self._tethering_password_action.set_enabled(True)

    if self._wifi_manager.is_tethering_active() or self._wifi_manager.ipv4_address == "":
      self._wifi_metered_action.set_enabled(False)
      self._wifi_metered_action.set_state(False)
    elif self._wifi_manager.ipv4_address != "":
      metered = self._wifi_manager.current_network_metered
      self._wifi_metered_action.set_enabled(True)
      self._wifi_metered_action.set_state(metered == MeteredType.YES)

  def _toggle_wireguard(self):
    wireguard.set_enabled(self._wireguard_action.get_state())
    self._wireguard_status = wireguard.read_status()

  def _toggle_tailscale(self):
    tailnet.set_enabled(self._tailscale_action.get_state())
    self._tailscale_status = tailnet.read_status()

  def _tailscale_login(self):
    if self._tailscale_status.state == TailState.NEEDS_LOGIN and not self._tailscale_status.auth_url:
      tailnet.request(Action.LOGIN)
    gui_app.set_modal_overlay(TailscaleLoginDialog(lambda: self._tailscale_status))

  def _tailscale_remove(self):
    def confirmed(result):
      if result == DialogResult.CONFIRM:
        tailnet.set_enabled(False)
        tailnet.request(Action.UNINSTALL)
        self._tailscale_action.set_state(False)
        self._tailscale_status = tailnet.read_status()

    dialog = ConfirmDialog(tr("Remove Tailscale and sign this device out of your tailnet?"), tr("Remove"), tr("Cancel"))
    dialog.reset()
    gui_app.set_modal_overlay(dialog, callback=confirmed)

  def _toggle_tethering(self):
    checked = self._tethering_action.get_state()
    self._tethering_action.set_enabled(False)
    if checked:
      self._wifi_metered_action.set_enabled(False)
    self._wifi_manager.set_tethering_active(checked)

  def _toggle_roaming(self):
    roaming_state = self._roaming_action.get_state()
    self._params.put_bool("GsmRoaming", roaming_state)
    self._wifi_manager.update_gsm_settings(roaming_state, self._params.get("GsmApn") or "", self._params.get_bool("GsmMetered"))

  def _edit_apn(self):
    def update_apn(result):
      if result != 1:
        return

      apn = self._keyboard.text.strip()
      if apn == "":
        self._params.remove("GsmApn")
      else:
        self._params.put("GsmApn", apn)

      self._wifi_manager.update_gsm_settings(self._params.get_bool("GsmRoaming"), apn, self._params.get_bool("GsmMetered"))

    current_apn = self._params.get("GsmApn") or ""
    self._keyboard.reset(min_text_size=0)
    self._keyboard.set_title(tr("Enter APN"), tr("leave blank for automatic configuration"))
    self._keyboard.set_text(current_apn)
    gui_app.set_modal_overlay(self._keyboard, update_apn)

  def _toggle_cellular_metered(self):
    metered = self._cellular_metered_action.get_state()
    self._params.put_bool("GsmMetered", metered)
    self._wifi_manager.update_gsm_settings(self._params.get_bool("GsmRoaming"), self._params.get("GsmApn") or "", metered)

  def _toggle_minimal_network(self):
    minimal_activity.write_settings(self._params, enabled=self._minimal_action.get_state())

  def _bypass_description(self) -> str:
    ssids = minimal_activity.read_settings(self._params)[1]
    if not ssids:
      return tr("Pick saved Wi-Fi networks where Minimal Network Activity is paused and uploads follow your other settings.")
    return tr("Paused on: {}").format(", ".join(ssids))

  def _edit_bypass_networks(self):
    bypassed = minimal_activity.read_settings(self._params)[1]
    ssids = list(dict.fromkeys([*minimal_activity.saved_ssids(), *bypassed]))
    if not ssids:
      return
    labels = {(f"{ssid}  ({tr('bypassed')})" if ssid in bypassed else ssid): ssid for ssid in ssids}

    def handle_selection(result):
      dialog = self._bypass_dialog
      self._bypass_dialog = None
      if result == 1 and dialog is not None and dialog.selection in labels:
        minimal_activity.toggle_bypass(self._params, labels[dialog.selection])

    self._bypass_dialog = MultiOptionDialog(tr("Toggle a home network"), list(labels))
    gui_app.set_modal_overlay(self._bypass_dialog, callback=handle_selection)

  def _toggle_wifi_metered(self):
    metered_type = MeteredType.YES if self._wifi_metered_action.get_state() else MeteredType.NO
    self._wifi_metered_action.set_enabled(False)
    self._wifi_manager.set_current_network_metered(metered_type)

  def _connect_to_hidden_network(self):
    def connect_hidden(result):
      if result != 1:
        return

      ssid = self._keyboard.text
      if not ssid:
        return

      def enter_password(result):
        password = self._keyboard.text
        if password == "":
          self._wifi_manager.connect_to_network(ssid, "", hidden=True)
          return

        self._wifi_manager.connect_to_network(ssid, password, hidden=True)

      self._keyboard.reset(min_text_size=0)
      self._keyboard.set_title(tr("Enter password"), tr("for \"{}\"").format(ssid))
      gui_app.set_modal_overlay(self._keyboard, enter_password)

    self._keyboard.reset(min_text_size=1)
    self._keyboard.set_title(tr("Enter SSID"), "")
    gui_app.set_modal_overlay(self._keyboard, connect_hidden)

  def _edit_tethering_password(self):
    def update_password(result):
      if result != 1:
        return

      password = self._keyboard.text
      self._wifi_manager.set_tethering_password(password)
      self._tethering_password_action.set_enabled(False)

    self._keyboard.reset(min_text_size=MIN_PASSWORD_LENGTH)
    self._keyboard.set_title(tr("Enter new tethering password"), "")
    self._keyboard.set_text(self._wifi_manager.tethering_password)
    gui_app.set_modal_overlay(self._keyboard, update_password)

  def _edit_hotspot_name(self, error: str = ""):
    def update_name(result):
      if result != 1:
        return
      text = self._keyboard.text
      if normalize_hotspot_ssid(text) is None:
        self._edit_hotspot_name(tr("Use 1-32 characters with no control characters"))
        self._keyboard.set_text(text)
        return
      self._wifi_manager.set_tethering_ssid(text)

    default = self._wifi_manager.default_tethering_ssid
    self._keyboard.reset(min_text_size=0)
    self._keyboard.set_title(tr("Enter hotspot name"), error or tr("leave blank for default: {}").format(default))
    self._keyboard.set_text(self._wifi_manager.tethering_ssid_setting)
    gui_app.set_modal_overlay(self._keyboard, update_name)

  def _update_state(self):
    self._wifi_manager.process_callbacks()
    if self._wireguard_frame % 30 == 0:
      self._wireguard_installed = wireguard.installed()
      if self._wireguard_installed:
        self._wireguard_status = wireguard.read_status()
        self._wireguard_action.set_state(wireguard.enabled())
    if self._wireguard_frame % 15 == 0:
      self._tailscale_status = tailnet.read_status()
      self._tailscale_action.set_state(tailnet.enabled())
    self._wireguard_frame += 1

    self._update_cellular_controls(True)

  def _update_cellular_controls(self, show_cell_settings: bool):
    user_managed = show_cell_settings and not line_active()
    self._roaming_btn.set_visible(user_managed)
    self._apn_btn.set_visible(user_managed)
    self._cellular_metered_btn.set_visible(show_cell_settings and not metered_locked())

  def _render(self, _):
    self._scroller.render(self._rect)


class WifiManagerUI(Widget):
  def __init__(self, wifi_manager: NetworkClient):
    super().__init__()
    self._wifi_manager = wifi_manager
    self.state: UIState = UIState.IDLE
    self._state_network: Network | None = None
    self._failed_ssid = ""
    self._failed_reason = ""
    self._password_retry: bool = False
    self.btn_width: int = 200
    self.disconnect_btn_width: int = 300
    self.scroll_panel = GuiScrollPanel()
    self.keyboard = Keyboard(max_text_size=MAX_PASSWORD_LENGTH, min_text_size=MIN_PASSWORD_LENGTH, show_password_toggle=True)
    self._load_icons()

    self._networks: list[Network] = []
    self._networks_buttons: dict[str, Button] = {}
    self._forget_networks_buttons: dict[str, Button] = {}
    self._disconnect_networks_buttons: dict[str, Button] = {}

    self._wifi_manager.add_callbacks(need_auth=self._on_need_auth,
                                     activated=self._on_activated,
                                     forgotten=self._on_forgotten,
                                     networks_updated=self._on_network_updated,
                                     disconnected=self._on_disconnected,
                                     connect_failed=self._on_connect_failed)

  def show_event(self):
    self._wifi_manager.set_active(True)

  def hide_event(self):
    self._wifi_manager.set_active(False)

  def _load_icons(self):
    for icon in STRENGTH_ICONS + ["icons/checkmark.png", "icons/circled_slash.png", "icons/lock_closed.png"]:
      gui_app.texture(icon, ICON_SIZE, ICON_SIZE)

  def _update_state(self):
    self._wifi_manager.process_callbacks()

  def _render(self, rect: rl.Rectangle):
    if not self._networks:
      cx = rect.x + rect.width / 2
      cy = rect.y + rect.height / 2
      if self._wifi_manager.is_scanning:
        draw_spinner(cx, cy - 50, 46)
        gui_label(rl.Rectangle(rect.x, cy + 2, rect.width, 90), tr("Scanning Wi-Fi networks..."), 60,
                  color=rl.Color(190, 190, 195, 255), alignment=TextAlignment.CENTER)
      else:
        gui_label(rl.Rectangle(rect.x, cy - 45, rect.width, 90), tr("No Wi-Fi networks found"), 60,
                  color=rl.Color(150, 150, 155, 255), alignment=TextAlignment.CENTER)
      return

    if self.state == UIState.NEEDS_AUTH and self._state_network:
      self.keyboard.set_title(tr("Wrong password") if self._password_retry else tr("Enter password"), tr("for \"{}\"").format(self._state_network.ssid))
      self.keyboard.reset(min_text_size=MIN_PASSWORD_LENGTH)
      gui_app.set_modal_overlay(self.keyboard, lambda result: self._on_password_entered(cast(Network, self._state_network), result))
    elif self.state == UIState.SHOW_FORGET_CONFIRM and self._state_network:
      confirm_dialog = ConfirmDialog("", tr("Forget"), tr("Cancel"))
      confirm_dialog.set_text(tr("Forget Wi-Fi Network \"{}\"?").format(self._state_network.ssid))
      confirm_dialog.reset()
      gui_app.set_modal_overlay(confirm_dialog, callback=lambda result: self.on_forgot_confirm_finished(self._state_network, result))
    else:
      self._draw_network_list(rect)

  def _on_password_entered(self, network: Network, result: int):
    if result == 1:
      password = self.keyboard.text
      self.keyboard.clear()

      if len(password) >= MIN_PASSWORD_LENGTH:
        self.connect_to_network(network, password)
    elif result == 0:
      self.state = UIState.IDLE

  def on_forgot_confirm_finished(self, network, result: int):
    if result == 1:
      self.forget_network(network)
    elif result == 0:
      self.state = UIState.IDLE

  def _draw_network_list(self, rect: rl.Rectangle):
    content_rect = rl.Rectangle(rect.x, rect.y, rect.width, len(self._networks) * ITEM_HEIGHT)
    offset = self.scroll_panel.update(rect, content_rect)

    rl.begin_scissor_mode(int(rect.x), int(rect.y), int(rect.width), int(rect.height))
    for i, network in enumerate(self._networks):
      y_offset = rect.y + i * ITEM_HEIGHT + offset
      item_rect = rl.Rectangle(rect.x, y_offset, rect.width, ITEM_HEIGHT)
      if not rl.check_collision_recs(item_rect, rect):
        continue

      self._draw_network_item(item_rect, network)
      if i < len(self._networks) - 1:
        line_y = int(item_rect.y + item_rect.height - 1)
        rl.draw_line(int(item_rect.x), int(line_y), int(item_rect.x + item_rect.width), line_y, rl.LIGHTGRAY)

    rl.end_scissor_mode()

  def _draw_network_item(self, rect, network: Network):
    spacing = 50
    show_disconnect = network.is_connected and self.state not in (UIState.CONNECTING, UIState.DISCONNECTING)
    reserved = self.btn_width * 2 + (self.disconnect_btn_width + spacing if show_disconnect else 0)
    ssid_rect = rl.Rectangle(rect.x, rect.y, rect.width - reserved, ITEM_HEIGHT)
    signal_icon_rect = rl.Rectangle(rect.x + rect.width - ICON_SIZE, rect.y + (ITEM_HEIGHT - ICON_SIZE) / 2, ICON_SIZE, ICON_SIZE)
    security_icon_rect = rl.Rectangle(signal_icon_rect.x - spacing - ICON_SIZE, rect.y + (ITEM_HEIGHT - ICON_SIZE) / 2, ICON_SIZE, ICON_SIZE)

    status_text = ""
    if self.state == UIState.IDLE and self._failed_ssid == network.ssid:
      status_text = tr(FAILURE_TEXT.get(self._failed_reason, "COULDN'T CONNECT"))
    if self.state == UIState.CONNECTING and self._state_network:
      if self._state_network.ssid == network.ssid:
        self._networks_buttons[network.ssid].set_enabled(False)
        status_text = tr("CONNECTING...")
    elif self.state == UIState.FORGETTING and self._state_network:
      if self._state_network.ssid == network.ssid:
        self._networks_buttons[network.ssid].set_enabled(False)
        status_text = tr("FORGETTING...")
    elif self.state == UIState.DISCONNECTING and self._state_network:
      if self._state_network.ssid == network.ssid:
        self._networks_buttons[network.ssid].set_enabled(False)
        status_text = tr("DISCONNECTING...")
    elif network.security_type == SecurityType.UNSUPPORTED:
      self._networks_buttons[network.ssid].set_enabled(False)
    else:
      self._networks_buttons[network.ssid].set_enabled(True)

    self._networks_buttons[network.ssid].render(ssid_rect)

    if status_text:
      status_text_rect = rl.Rectangle(security_icon_rect.x - 410, rect.y, 410, ITEM_HEIGHT)
      gui_label(status_text_rect, status_text, font_size=48, alignment=TextAlignment.CENTER)
    else:
      if network.is_saved:
        forget_btn_rect = rl.Rectangle(
          security_icon_rect.x - self.btn_width - spacing,
          rect.y + (ITEM_HEIGHT - 80) / 2,
          self.btn_width,
          80,
        )
        self._forget_networks_buttons[network.ssid].render(forget_btn_rect)

        if show_disconnect:
          disconnect_btn_rect = rl.Rectangle(
            forget_btn_rect.x - self.disconnect_btn_width - spacing,
            forget_btn_rect.y,
            self.disconnect_btn_width,
            80,
          )
          self._disconnect_networks_buttons[network.ssid].render(disconnect_btn_rect)

    self._draw_status_icon(security_icon_rect, network)
    self._draw_signal_strength_icon(signal_icon_rect, network)

  def _networks_buttons_callback(self, network):
    if not network.is_saved and network.security_type != SecurityType.OPEN:
      self.state = UIState.NEEDS_AUTH
      self._state_network = network
      self._password_retry = False
    elif not network.is_connected:
      self.connect_to_network(network)

  def _forget_networks_buttons_callback(self, network):
    self.state = UIState.SHOW_FORGET_CONFIRM
    self._state_network = network

  def _disconnect_networks_buttons_callback(self, network):
    self.disconnect_network(network)

  def _draw_status_icon(self, rect, network: Network):
    icon_file = None
    if network.is_connected and self.state != UIState.CONNECTING:
      icon_file = "icons/checkmark.png"
    elif network.security_type == SecurityType.UNSUPPORTED:
      icon_file = "icons/circled_slash.png"
    elif network.security_type != SecurityType.OPEN:
      icon_file = "icons/lock_closed.png"

    if not icon_file:
      return

    texture = gui_app.texture(icon_file, ICON_SIZE, ICON_SIZE)
    icon_rect = rl.Vector2(rect.x, rect.y + (ICON_SIZE - texture.height) / 2)
    tint = TEAL if (network.is_connected and self.state != UIState.CONNECTING) else rl.WHITE
    rl.draw_texture_v(texture, icon_rect, tint)

  def _draw_signal_strength_icon(self, rect: rl.Rectangle, network: Network):
    strength_level = max(0, min(3, round(network.strength / 33.0)))
    rl.draw_texture_v(gui_app.texture(STRENGTH_ICONS[strength_level], ICON_SIZE, ICON_SIZE), rl.Vector2(rect.x, rect.y), rl.WHITE)

  def connect_to_network(self, network: Network, password=''):
    self.state = UIState.CONNECTING
    self._failed_ssid = ""
    self._state_network = network
    if network.is_saved and not password:
      self._wifi_manager.activate_connection(network.ssid)
    else:
      self._wifi_manager.connect_to_network(network.ssid, password, security_type=network.security_type)

  def forget_network(self, network: Network):
    self.state = UIState.FORGETTING
    self._state_network = network
    self._wifi_manager.forget_connection(network.ssid)

  def disconnect_network(self, network: Network):
    self.state = UIState.DISCONNECTING
    self._state_network = network
    self._wifi_manager.disconnect_connection(network.ssid)

  def _on_network_updated(self, networks: list[Network]):
    self._networks = [n for n in networks if n.in_range or n.is_connected]
    for n in self._networks:
      self._networks_buttons[n.ssid] = Button(n.ssid, partial(self._networks_buttons_callback, n), font_size=55,
                                              text_alignment=TextAlignment.LEFT, button_style=ButtonStyle.TRANSPARENT_WHITE_TEXT)
      self._networks_buttons[n.ssid].set_touch_valid_callback(lambda: self.scroll_panel.is_touch_valid())
      self._forget_networks_buttons[n.ssid] = Button(tr("Forget"), partial(self._forget_networks_buttons_callback, n), button_style=ButtonStyle.FORGET_WIFI,
                                                     font_size=45)
      self._forget_networks_buttons[n.ssid].set_touch_valid_callback(lambda: self.scroll_panel.is_touch_valid())
      self._disconnect_networks_buttons[n.ssid] = Button(tr("Disconnect"), partial(self._disconnect_networks_buttons_callback, n),
                                                         button_style=ButtonStyle.FORGET_WIFI, font_size=45)
      self._disconnect_networks_buttons[n.ssid].set_touch_valid_callback(lambda: self.scroll_panel.is_touch_valid())

  def _on_need_auth(self, ssid):
    network = next((n for n in self._networks if n.ssid == ssid), None)
    if network:
      self.state = UIState.NEEDS_AUTH
      self._state_network = network
      self._password_retry = True

  def _on_activated(self):
    self._failed_ssid = ""
    if self.state == UIState.CONNECTING:
      self.state = UIState.IDLE

  def _on_connect_failed(self, ssid: str):
    if self.state == UIState.CONNECTING:
      self.state = UIState.IDLE
      self._failed_ssid = ssid
      reason = getattr(self._wifi_manager, "connect_error", None)
      self._failed_reason = reason(ssid) if callable(reason) else ""

  def _on_forgotten(self):
    if self.state == UIState.FORGETTING:
      self.state = UIState.IDLE

  def _on_disconnected(self):
    if self.state in (UIState.CONNECTING, UIState.DISCONNECTING):
      self.state = UIState.IDLE


def main():
  gui_app.init_window("Wi-Fi Manager")
  wifi_ui = WifiManagerUI(NetworkClient())

  for _ in gui_app.render():
    wifi_ui.render(rl.Rectangle(50, 50, gui_app.width - 100, gui_app.height - 100))

  gui_app.close()


if __name__ == "__main__":
  main()
