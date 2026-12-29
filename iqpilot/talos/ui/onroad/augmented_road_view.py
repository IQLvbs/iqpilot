import time
import numpy as np
import raylib_nb as rl
from iqpilot.cereal import messaging
from iqpilot.cereal.visionipc import VisionStreamType
from iqpilot.talos.ui import UI_BORDER_SIZE

UI_DEBUG_INTERVAL_S = 0.2
from iqpilot.talos.ui.ui_state import ui_state, UIStatus
from iqpilot.talos.ui.lib.live_audio_badge import draw_live_audio_badge
from iqpilot.talos.ui.onroad.alert_renderer import AlertRenderer
from iqpilot.talos.ui.onroad.model_renderer import ModelRenderer
from iqpilot.talos.ui.onroad.environment_renderer import EnvironmentRenderer
from iqpilot.talos.ui.onroad.lfg_vis_renderer import LfgVisRenderer
from iqpilot.talos.ui.onroad.cameraview import CameraView
from iqpilot.talos.ui.onroad.native_onroad import NativeHandoff
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.common.issue_debug import log_issue_limited
from iqpilot.talos.ui.onroad.road_camera import ROAD_CAM, WIDE_CAM, RoadCamera, is_indigo_bundle, road_camera_stream

from iqpilot.ui.onroad.hud_renderer import IQHudRenderer
from iqpilot.ui.onroad.theme import draw_camera_corners
from iqpilot.talos.ui.ui_state import OnroadTimerStatus

BORDER_THICKNESS = 14

BORDER_COLORS = {
  UIStatus.DISENGAGED: rl.Color(0x12, 0x28, 0x39, 0xFF),
  UIStatus.OVERRIDE: rl.Color(0x89, 0x92, 0x8D, 0xFF),
  UIStatus.ENGAGED: rl.Color(0x0C, 0x94, 0x96, 0xFF),
  UIStatus.LAT_ONLY: rl.Color(0x0C, 0x94, 0x96, 0xFF),
  UIStatus.LONG_ONLY: rl.Color(0x96, 0x1C, 0xA8, 0xFF),
}


class AugmentedRoadView(CameraView):
  def __init__(self, stream_type: VisionStreamType = ROAD_CAM):
    CameraView.__init__(self, "camerad", stream_type)
    self._set_placeholder_color(rl.Color(18, 24, 28, 255))

    self._camera = RoadCamera()
    self._matrix_cache_key = None
    self._cached_matrix = None

    self.model_renderer = ModelRenderer()
    self.environment_renderer = EnvironmentRenderer()
    self.lfg_vis_renderer = LfgVisRenderer()
    self.alert_renderer = AlertRenderer()
    self._hud_renderer = IQHudRenderer()
    self._native = NativeHandoff()

    self._pm = messaging.PubMaster(['uiDebug'])
    self._last_ui_debug = 0.0

  def _offroad_transition(self):
    super()._offroad_transition()
    self._camera.indigo.reset()
    if not ui_state.is_onroad():
      self._hud_renderer.nav_map_panel._release_providers()
      self._native.release_nav()

  def _render(self, rect):
    start_draw = time.monotonic()
    if not ui_state.started:
      return

    indigo = self._camera.indigo_latch(is_indigo_bundle(ui_state.active_bundle))
    self.guard_streams = indigo is not None
    self.switch_stream(road_camera_stream(ui_state.sm, self.available_streams, self.stream_type, indigo))

    self._update_calibration()

    full_content_rect = rl.Rectangle(rect.x + UI_BORDER_SIZE, rect.y + UI_BORDER_SIZE,
                                     rect.width - 2 * UI_BORDER_SIZE, rect.height - 2 * UI_BORDER_SIZE)
    camera_rect = full_content_rect

    rl.begin_scissor_mode(
      int(camera_rect.x),
      int(camera_rect.y),
      int(camera_rect.width),
      int(camera_rect.height)
    )

    super()._render(camera_rect)

    native = self._native.begin(start_draw, self._hud_renderer._exp_button.is_pressed)
    if native and self._native.nav:
      maps_visible = self._native.maps_visible()
    else:
      maps_visible = self._hud_renderer.nav_map_panel.maps_enabled()
    if native:
      self._native.set_maps_visible(maps_visible)
    else:
      self.alert_renderer.set_maps_visible(maps_visible)
      self._hud_renderer.set_event_tile_visible(self.alert_renderer.has_tile(ui_state.sm))

    if native and self._native.lfg:
      self._native.draw_lfg(camera_rect)
    if native:
      self._native.draw_model(self.model_renderer, camera_rect)
      self._native.draw_env(camera_rect)
    else:
      self.model_renderer.render(camera_rect)
      self.environment_renderer.render(camera_rect)
    if native:
      self._hud_renderer.render_native(camera_rect, self._native)
    else:
      self._hud_renderer.render(camera_rect)

    rl.end_scissor_mode()

    if native and self._native.nav:
      self._native.draw_nav(full_content_rect)
    else:
      self._hud_renderer.render_navigation(full_content_rect)

    if native:
      self._native.draw("badge", full_content_rect)
      self._native.draw("alert", full_content_rect)
      self._native.draw("border", rect)
    else:
      draw_live_audio_badge(full_content_rect, ui_state.remote_listening, ui_state.remote_talking)
      self.alert_renderer.render(full_content_rect)
      self._draw_border(rect)

    draw_time_ms = (time.monotonic() - start_draw) * 1000
    if draw_time_ms > 40.0:
      log_issue_limited(
        "ui_draw_slow",
        "ui",
        f"onroad draw slow drawTimeMillis={draw_time_ms:.2f} navActive={getattr(ui_state.sm['iqNavState'], 'active', False)}",
        interval_sec=1.0,
      )
    now = time.monotonic()
    if now - self._last_ui_debug > UI_DEBUG_INTERVAL_S:
      self._last_ui_debug = now
      msg = messaging.new_message('uiDebug')
      msg.uiDebug.drawTimeMillis = draw_time_ms
      self._pm.send('uiDebug', msg)

  def _draw_border(self, rect: rl.Rectangle):
    aol_only = ui_state.sm["iqState"].aol.active and not ui_state.sm["talosState"].enabled
    self._retain("border", (rect.x, rect.y, rect.width, rect.height, ui_state.status, aol_only),
                 lambda: self._draw_border_calls(rect))

  def _draw_border_calls(self, rect: rl.Rectangle):
    rl.draw_rectangle_lines_ex(rect, UI_BORDER_SIZE, rl.BLACK)
    border_roundness = 0.12
    border_color = BORDER_COLORS.get(ui_state.status, BORDER_COLORS[UIStatus.DISENGAGED])
    border_rect = rl.Rectangle(rect.x + UI_BORDER_SIZE, rect.y + UI_BORDER_SIZE,
                               rect.width - 2 * UI_BORDER_SIZE, rect.height - 2 * UI_BORDER_SIZE)
    draw_camera_corners(border_rect, min(border_rect.width, border_rect.height) * border_roundness / 2)
    aol = ui_state.sm["iqState"].aol
    if aol.active and not ui_state.sm["talosState"].enabled:
      bottom_only_height = max(int(UI_BORDER_SIZE * 4), 60)
      clip_y = int(rect.y + rect.height - bottom_only_height)
      rl.begin_scissor_mode(int(rect.x), clip_y, int(rect.width), bottom_only_height)
      rl.draw_rectangle_rounded_lines_ex(border_rect, border_roundness, 10, BORDER_THICKNESS, border_color)
      rl.end_scissor_mode()
    else:
      rl.draw_rectangle_rounded_lines_ex(border_rect, border_roundness, 10, BORDER_THICKNESS, border_color)

  def _handle_mouse_press(self, mouse_pos):
    if not self._hud_renderer.user_interacting() and self._click_callback is not None:
      self._click_callback()

  def _handle_mouse_release(self, _):
    pass

  def _update_calibration(self):
    self._camera.update(ui_state.sm)

  def _calc_frame_matrix(self, rect: rl.Rectangle) -> np.ndarray:
    wide = self.geometry_stream == WIDE_CAM
    full_view = is_indigo_bundle(ui_state.active_bundle)
    key = (self._camera.calibration_frame, self._camera.device is not None, rect.x, rect.y, rect.width, rect.height, wide, full_view)
    if key != self._matrix_cache_key:
      zoom = self._camera.full_view_zoom(rect.width, rect.height, wide) if full_view else (2.0 if wide else 1.1)
      self._cached_matrix, video, overlay = self._camera.transforms(wide, zoom, rect.width, rect.height, x=rect.x, y=rect.y)
      self.model_renderer.set_transform(overlay)
      self.model_renderer.set_frame_transform(video, wide)
      self.environment_renderer.set_transform(overlay)
      self._native.set_transforms(self.model_renderer._car_space_transform, self.model_renderer._frame_transform, wide)
      self._matrix_cache_key = key
    return self._cached_matrix

  def show_event(self):
    if gui_app.iqpilot_ui():
      ui_state.reset_onroad_sleep_timer(OnroadTimerStatus.RESUME)

  def hide_event(self):
    if gui_app.iqpilot_ui():
      ui_state.reset_onroad_sleep_timer(OnroadTimerStatus.PAUSE)


if __name__ == "__main__":
  gui_app.init_window("OnRoad Camera View")
  road_camera_view = AugmentedRoadView(ROAD_CAM)
  print("***press space to switch camera view***")
  try:
    for _ in gui_app.render():
      ui_state.update()
      if rl.is_key_released(rl.KeyboardKey.KEY_SPACE):
        if WIDE_CAM in road_camera_view.available_streams:
          stream = ROAD_CAM if road_camera_view.stream_type == WIDE_CAM else WIDE_CAM
          road_camera_view.switch_stream(stream)
      road_camera_view.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
  finally:
    road_camera_view.close()
