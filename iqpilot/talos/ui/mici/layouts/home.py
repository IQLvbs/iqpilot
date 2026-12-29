"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""


from iqpilot.cereal import log
import raylib_nb as rl
from collections.abc import Callable
from iqpilot.system.ui.widgets.label import UnifiedLabel
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.lib.application import gui_app, FontWeight, MousePos
from iqpilot.talos.ui.ui_state import ui_state
from iqpilot.ui.onroad.big_model_status import DockStatus, egpu_dock_status

_DOCK_ICON_STATES = {
  DockStatus.HIDDEN: None,
  DockStatus.READY: "green",
  DockStatus.DEGRADED: "grey",
  DockStatus.SETUP: "compiling",
  DockStatus.FAULT: "orange",
}

HOME_PADDING = 18
STATUS_BOTTOM = 24
STATUS_SPACING = 14
STATUS_COLOR = rl.Color(255, 255, 255, 210)

NetworkType = log.DeviceState.NetworkType

class MiciHomeLayout(Widget):
  def __init__(self):
    super().__init__()
    self._on_settings_click: Callable | None = None

    self._last_refresh = 0

    self._settings_txt = gui_app.texture("icons_mici/settings.png", 34, 34)
    self._experimental_txt = gui_app.texture("icons_mici/experimental_mode_mici.png", 30, 30)
    self._mode_txt = None
    self._mic_txt = gui_app.texture("icons_mici/microphone.png", 21, 30)
    self._egpu_txt = gui_app.texture("icons_mici/egpu.png", 40, 30)
    self._egpu_green_txt = gui_app.texture("icons_mici/egpu_green.png", 40, 30)
    self._egpu_orange_txt = gui_app.texture("icons_mici/egpu_orange.png", 50, 30)
    self._mac_txt = gui_app.texture("icons_mici/mac.png", 40, 30)
    self._mac_green_txt = gui_app.texture("icons_mici/mac_green.png", 40, 30)
    self._mac_orange_txt = gui_app.texture("icons_mici/mac_orange.png", 50, 30)
    self._egpu_state: str | None = None
    self._mac_state: str | None = None
    self._egpu_progress = 0.0
    self._mac_progress = 0.0

    self._net_type = "Offline"
    self._net_strength = 0

    self._wifi_none_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_none.png", 31, 23)
    self._wifi_low_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_low.png", 31, 23)
    self._wifi_medium_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_medium.png", 31, 23)
    self._wifi_full_txt = gui_app.texture("icons_mici/settings/network/wifi_strength_full.png", 31, 23)

    self._cell_none_txt = gui_app.texture("icons_mici/settings/network/cell_strength_none.png", 33, 22)
    self._cell_low_txt = gui_app.texture("icons_mici/settings/network/cell_strength_low.png", 33, 22)
    self._cell_medium_txt = gui_app.texture("icons_mici/settings/network/cell_strength_medium.png", 33, 22)
    self._cell_high_txt = gui_app.texture("icons_mici/settings/network/cell_strength_high.png", 33, 22)
    self._cell_full_txt = gui_app.texture("icons_mici/settings/network/cell_strength_full.png", 33, 22)
    self._lte_label = UnifiedLabel("LTE", font_size=14, text_color=STATUS_COLOR, font_weight=FontWeight.SEMI_BOLD)

    self._wordmark = gui_app.texture("icons_mici/iqpilot-wordmark.png", 350, 82)
  def show_event(self):
    self._update_network_status(ui_state.sm['deviceState'])
    self._update_params()

  def _update_params(self):
    p = ui_state.params
    self._mode_txt = self._experimental_txt if p.get_bool("AlphaLongitudinalEnabled") else None

  def _update_state(self):
    if rl.get_time() - self._last_refresh > 5.0:
      device_state = ui_state.sm['deviceState']
      self._update_network_status(device_state)

      self._last_refresh = rl.get_time()
      self._update_params()
      self._update_dock_status()

  def _update_dock_status(self):
    p = ui_state.params
    status, self._egpu_progress = egpu_dock_status(p, ui_state.sm['deviceState'])
    self._egpu_state = _DOCK_ICON_STATES[status]

    mac_present = p.get_bool("MacModelPresent") or p.get_bool("MacModelReachable")
    if not mac_present:
      self._mac_state = None
    elif p.get_bool("MacModelActive"):
      self._mac_state = "green"
    elif p.get_bool("MacModelFailed"):
      self._mac_state = "orange"
    else:
      self._mac_state = "green" if p.get_bool("MacModelReady") else "grey"

  def _update_network_status(self, device_state):
    self._net_type = device_state.networkType
    strength = device_state.networkStrength
    self._net_strength = max(0, min(5, strength.raw + 1)) if strength.raw > 0 else 0

  def set_callbacks(self, on_settings: Callable | None = None):
    self._on_settings_click = on_settings

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if self._on_settings_click:
      self._on_settings_click()

  def _render(self, rect):
    rl.draw_rectangle_rec(rect, rl.BLACK)
    wordmark = self._wordmark
    scale = min(1.0, max(0.0, rect.width - 2 * HOME_PADDING) / wordmark.width)
    width, height = wordmark.width * scale, wordmark.height * scale
    x = rect.x + (rect.width - width) / 2
    y = rect.y + (rect.height - height) / 2 - 8
    source = rl.Rectangle(0, 0, wordmark.width, wordmark.height)
    dest = rl.Rectangle(x, y, width, height)
    rl.draw_texture_pro(wordmark, source, dest, rl.Vector2(0, 0), 0, rl.WHITE)

    self._render_status(rect)

  def _render_status(self, rect):
    y = rect.y + rect.height - STATUS_BOTTOM
    rl.draw_texture(self._settings_txt, int(rect.x + HOME_PADDING), int(y - self._settings_txt.height / 2), STATUS_COLOR)
    right = rect.x + rect.width - HOME_PADDING

    def draw(texture, tint=STATUS_COLOR):
      nonlocal right
      rl.draw_texture(texture, int(right - texture.width), int(y - texture.height / 2), tint)
      right -= texture.width + STATUS_SPACING

    if self._net_type == NetworkType.wifi:
      wifi = {
        0: self._wifi_none_txt, 2: self._wifi_low_txt, 3: self._wifi_medium_txt,
        4: self._wifi_full_txt, 5: self._wifi_full_txt,
      }
      draw(wifi.get(self._net_strength, self._wifi_low_txt))
    else:
      connected = self._net_type in (NetworkType.cell2G, NetworkType.cell3G, NetworkType.cell4G, NetworkType.cell5G)
      right = self._draw_cellular_cluster(right, y, connected) - STATUS_SPACING

    if self._mode_txt is not None:
      draw(self._mode_txt, rl.WHITE)
    if ui_state.recording_audio:
      draw(self._mic_txt, rl.WHITE)
    if ui_state.remote_listening or ui_state.remote_talking:
      draw(self._mic_txt, rl.Color(239, 68, 68, 255))

    for state, base, green, orange, progress in (
      (self._egpu_state, self._egpu_txt, self._egpu_green_txt, self._egpu_orange_txt, self._egpu_progress),
      (self._mac_state, self._mac_txt, self._mac_green_txt, self._mac_orange_txt, self._mac_progress),
    ):
      if state == "compiling":
        self._draw_compile_gauge(int(right - base.width), int(y - base.height / 2), base, green, progress)
        right -= base.width + STATUS_SPACING
      elif state == "green":
        draw(green, rl.WHITE)
      elif state == "orange":
        draw(orange, rl.WHITE)
      elif state is not None:
        draw(base, rl.Color(165, 165, 170, 235))

  def _draw_compile_gauge(self, x: int, y_top: int, base, fill, progress: float):
    rl.draw_texture(base, x, y_top, rl.Color(165, 165, 170, 235))
    fill_h = int(base.height * max(0.0, min(1.0, progress)))
    if fill_h > 0:
      rl.begin_scissor_mode(x, y_top + base.height - fill_h, base.width, fill_h)
      rl.draw_texture(fill, x, y_top, rl.Color(255, 255, 255, 255))
      rl.end_scissor_mode()

  def _draw_cellular_cluster(self, right: float, y: float, connected: bool) -> float:
    cell = {
      0: self._cell_none_txt, 2: self._cell_low_txt, 3: self._cell_medium_txt,
      4: self._cell_high_txt, 5: self._cell_full_txt,
    }
    texture = cell.get(self._net_strength, self._cell_none_txt)
    if connected:
      self._lte_label.render(rl.Rectangle(right - 28, y - 9, 28, 18))
      right -= 33

    x, top = int(right - texture.width), int(y - texture.height / 2)
    rl.draw_texture(texture, x, top, STATUS_COLOR)
    if not connected:
      start = rl.Vector2(x + 4, top + texture.height - 2)
      end = rl.Vector2(x + texture.width - 2, top + 2)
      rl.draw_line_ex(start, end, 5, rl.Color(255, 255, 255, 56))
      rl.draw_line_ex(start, end, 3, STATUS_COLOR)
    return x
