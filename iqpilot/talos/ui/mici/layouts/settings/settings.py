"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import raylib_nb as rl

from iqpilot.common.params import Params
from iqpilot.system.ui.widgets.scroller import NavScroller
from iqpilot.talos.ui.mici.widgets.stock_button import BigButton
from iqpilot.talos.ui.mici.layouts.settings.steering import SteeringLayoutMici
from iqpilot.talos.ui.mici.layouts.settings.models import ModelsLayoutMici
from iqpilot.talos.ui.mici.layouts.settings.vehicle import VehicleLayoutMici
from iqpilot.talos.ui.mici.layouts.settings.dashcam import DashcamLayoutMici
from iqpilot.talos.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
from iqpilot.talos.ui.mici.layouts.settings.device import DeviceLayoutMici, PairBigButton
from iqpilot.talos.ui.mici.layouts.settings.developer import DeveloperLayoutMici
from iqpilot.talos.ui.mici.layouts.settings.software import SoftwareLayoutMici
from iqpilot.system.ui.lib.application import gui_app, MousePos
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.common.ui_defaults import DISPLAY_BRIGHTNESS_VALUES, SLEEP_TIMER_VALUES
from iqpilot.talos.ui.mici.onroad.hud_renderer import BOTTOM_DISPLAY_PARAM, BottomDisplay
from iqpilot.talos.ui.mici.widgets.stock_button import BigParamControl
from iqpilot.talos.ui.ui_state import ui_state
from iqpilot.talos.ui.mici.layouts.settings.iq_widgets import FollowDistanceSelector, IQModeSelector, MappedParamToggle
from iqpilot.ui.optional_private import optional_private_ui


class CruiseLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._follow_dist = FollowDistanceSelector()
    self._mode = IQModeSelector(self._follow_dist.refresh)
    self._speed_limit = MappedParamToggle(tr("Speed Limit"), "IQSpeedAssistMode",
                                        [tr("visual"), tr("control")], [1, 3])
    self._main = [self._mode, self._follow_dist, self._speed_limit]
    self._scroller.add_widgets(self._main)

  def _refresh(self):
    for item in self._main:
      item.refresh()

  def show_event(self):
    super().show_event()
    self._refresh()


class DisplayLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    brightness = list(DISPLAY_BRIGHTNESS_VALUES.values())
    self._display_bright = MappedParamToggle(tr("display brightness"), "Brightness",
                                             [tr("default") if v == 0 else f"{v}%" for v in brightness], brightness)
    self._interact = MappedParamToggle(tr("sleep timer"), "InteractivityTimeout",
                                       [tr("default"), "30s", "1m", "2m"], list(SLEEP_TIMER_VALUES.values()))
    self._items = [self._display_bright, self._interact]
    self._scroller.add_widgets(self._items)

  def show_event(self):
    super().show_event()
    for item in self._items:
      item.refresh()


class VisualsLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._turn_signals = BigParamControl(tr("Turn Signals"), "IQBlinkerIndicators")
    self._bottom_display = MappedParamToggle(tr("Bottom UI Element"), BOTTOM_DISPLAY_PARAM,
                                             [tr("Off"), tr("Torque Bar"), tr("Lead Stats")],
                                             [mode.value for mode in BottomDisplay])

    self._toggles = [self._bottom_display, self._turn_signals]
    self._scroller.add_widgets(self._toggles)
    self._optional_attached = False
    self._attach_optional()

  def _attach_optional(self):
    if not self._optional_attached:
      self._optional_attached = optional_private_ui.attach(self._scroller)

  def _update_state(self):
    super()._update_state()
    self._attach_optional()

  def show_event(self):
    super().show_event()
    for w in self._toggles:
      w.refresh()


class TogglesLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    ui_state.params.put_bool("OpenpilotEnabledToggle", True)

    ldw = BigParamControl(tr("lane departure warnings"), "IsLdwEnabled")
    is_metric = BigParamControl(tr("use metric units"), "IsMetric")
    telemetry = BigParamControl(tr("share anonymous usage stats"), "IQTelemetryEnabled")

    self._scroller.add_widgets([ldw, is_metric, telemetry])

    self._refresh_toggles = (
      ("IsLdwEnabled", ldw),
      ("IsMetric", is_metric),
      ("IQTelemetryEnabled", telemetry),
    )

    if ui_state.params.get_bool("ShowDebugInfo"):
      gui_app.set_show_touches(True)
      gui_app.set_show_fps(True)

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()
    for key, item in self._refresh_toggles:
      item.set_checked(ui_state.params.get_bool(key))


class SettingsBigButton(BigButton):
  _ICON_SIZE = 72
  _icon_bounds = {}

  def __init__(self, text, value="", icon=None, *, icon_scale=1.0, icon_offset_y=0, icon_offset_x=0):
    super().__init__(text, value, icon)
    self._icon_scale = icon_scale
    self._icon_offset_y = icon_offset_y
    self._icon_offset_x = icon_offset_x
    self._measure_icons([icon])

  def _measure_icons(self, icons: list) -> None:
    pending = [icon for icon in icons if icon is not None and icon.id not in self._icon_bounds]
    if pending:
      gui_app.queue_render_job(self, lambda: [self._icon_source(icon) for icon in pending])

  @classmethod
  def _icon_source(cls, icon: rl.Texture) -> rl.Rectangle:
    if icon.id not in cls._icon_bounds:
      image = rl.load_image_from_texture(icon)
      cls._icon_bounds[icon.id] = rl.get_image_alpha_border(image, 0.05)
      rl.unload_image(image)
    return cls._icon_bounds[icon.id]

  def _draw_icon(self, btn_x: float, btn_y: float, btn_width: float):
    icon = self._txt_icon
    if icon is None:
      return
    source = self._icon_source(icon)
    if source.width <= 0 or source.height <= 0:
      return
    scale = min(68 / source.height, 90 / source.width) * self._icon_scale
    width, height = source.width * scale, source.height * scale
    center_x = btn_x + btn_width - 30 - SettingsBigButton._ICON_SIZE / 2 + self._icon_offset_x
    center_y = btn_y + 30 + SettingsBigButton._ICON_SIZE / 2 + self._icon_offset_y
    dest = rl.Rectangle(center_x - width / 2, center_y - height / 2, width, height)
    alpha = int(255 * (0.9 if self.enabled else 0.35))
    rl.draw_texture_pro(icon, source, dest, rl.Vector2(0, 0), 0, rl.Color(255, 255, 255, alpha))

  def _get_label_font_size(self):
    return 64


class CruiseModeButton(SettingsBigButton):
  _ICON_SIZE = 60
  _ICON_SCALES = (0.8, 1.0, 1.0)

  def __init__(self):
    super().__init__(tr("cruise"), "", gui_app.texture("icons_mici/speedometer.png", self._ICON_SIZE, self._ICON_SIZE))
    self._p = Params()
    self._icons = [
      gui_app.texture("icons_mici/speedometer.png", self._ICON_SIZE, self._ICON_SIZE),
      gui_app.texture("icons_mici/experimental_mode_mici.png", self._ICON_SIZE, self._ICON_SIZE),
    ]
    self._measure_icons(self._icons)

  def _mode_index(self) -> int:
    if not self._p.get_bool("AlphaLongitudinalEnabled"):
      return 0
    return 1

  def _update_state(self):
    super()._update_state()
    idx = self._mode_index()
    self.set_icon(self._icons[idx])
    self._icon_scale = self._ICON_SCALES[idx]


class SettingsLayout(NavScroller):
  def __init__(self):
    super().__init__()

    toggles_panel = TogglesLayoutMici()
    toggles_btn = SettingsBigButton(tr("toggles"), "", gui_app.texture("offroad/icon_toggle.png", 64, 64, keep_aspect_ratio=True), icon_scale=0.92)
    toggles_btn.set_click_callback(lambda: gui_app.push_widget(toggles_panel))

    steering_panel = SteeringLayoutMici()
    steering_btn = SettingsBigButton(tr("steering"), "", gui_app.texture("icons_mici/wheel.png", 64, 64))
    steering_btn.set_click_callback(lambda: gui_app.push_widget(steering_panel))

    cruise_panel = CruiseLayoutMici()
    cruise_btn = CruiseModeButton()
    cruise_btn.set_click_callback(lambda: gui_app.push_widget(cruise_panel))

    visuals_panel = VisualsLayoutMici()
    visuals_btn = SettingsBigButton(tr("visuals"), "", gui_app.texture("offroad/icon_visuals.png", 64, 64, keep_aspect_ratio=True))
    visuals_btn.set_click_callback(lambda: gui_app.push_widget(visuals_panel))

    models_panel = ModelsLayoutMici()
    models_btn = SettingsBigButton(tr("models"), "", gui_app.texture("offroad/icon_models.png", 64, 64, keep_aspect_ratio=True))
    models_btn.set_click_callback(lambda: gui_app.push_widget(models_panel))

    display_panel = DisplayLayoutMici()
    display_btn = SettingsBigButton(tr("display"), "", gui_app.texture("icons_mici/settings/brightness.png", 62, 62))
    display_btn.set_click_callback(lambda: gui_app.push_widget(display_panel))

    vehicle_panel = VehicleLayoutMici()
    vehicle_btn = SettingsBigButton(tr("vehicle"), "", gui_app.texture("offroad/icon_vehicle.png", 64, 64, keep_aspect_ratio=True), icon_scale=0.92)
    vehicle_btn.set_click_callback(lambda: gui_app.push_widget(vehicle_panel))

    dashcam_panel = DashcamLayoutMici()
    dashcam_btn = SettingsBigButton(tr("dashcam"), "", gui_app.texture("icons_mici/settings/camera.png", 64, 56), icon_scale=0.72, icon_offset_y=-6)
    dashcam_btn.set_click_callback(lambda: gui_app.push_widget(dashcam_panel))

    network_panel = NetworkLayoutMici()
    network_btn = SettingsBigButton(tr("network"), "", gui_app.texture("icons/network.png", 64, 64, keep_aspect_ratio=True), icon_scale=0.85)
    network_btn.set_click_callback(lambda: gui_app.push_widget(network_panel))


    device_panel = DeviceLayoutMici()
    device_btn = SettingsBigButton(tr("device"), "", gui_app.texture("icons_mici/settings/device_icon.png", 72, 58, keep_aspect_ratio=True), icon_scale=0.9)
    device_btn.set_click_callback(lambda: gui_app.push_widget(device_panel))

    software_panel = SoftwareLayoutMici()
    software_btn = SettingsBigButton(tr("software"), "", gui_app.texture("offroad/icon_software.png", 64, 64, keep_aspect_ratio=True), icon_scale=0.85)
    software_btn.set_click_callback(lambda: gui_app.push_widget(software_panel))

    developer_panel = DeveloperLayoutMici()
    developer_btn = SettingsBigButton(tr("developer"), "", gui_app.texture("icons/shell.png", 64, 64, keep_aspect_ratio=True),
                                      icon_scale=0.62, icon_offset_y=-4, icon_offset_x=2)
    developer_btn.set_click_callback(lambda: gui_app.push_widget(developer_panel))

    self._panels = {
      "device": device_panel, "network": network_panel, "models": models_panel, "software": software_panel, "steering": steering_panel,
      "cruise": cruise_panel, "visuals": visuals_panel, "display": display_panel, "dashcam": dashcam_panel, "vehicle": vehicle_panel,
      "toggles": toggles_panel, "developer": developer_panel,
    }

    self._scroller.add_widgets([
      device_btn,
      network_btn,
      PairBigButton(),
      models_btn,
      software_btn,
      steering_btn,
      cruise_btn,
      visuals_btn,
      display_btn,
      dashcam_btn,
      vehicle_btn,
      toggles_btn,
      developer_btn,
    ])

  def open_panel(self, name: str, item: int | None = None) -> None:
    panel = self._panels.get(name)
    if panel is None:
      return
    gui_app.push_widget(panel)
    if item is not None:
      items = getattr(getattr(panel, "_scroller", None), "items", ())
      if 0 <= item < len(items):
        items[item]._handle_mouse_release(MousePos(0, 0))
