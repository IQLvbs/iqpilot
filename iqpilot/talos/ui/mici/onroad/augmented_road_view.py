"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import time
import numpy as np
import raylib_nb as rl
from iqpilot.cereal import messaging, log
from iqpilot.cereal.visionipc import VisionStreamType
from iqpilot.talos.ui.ui_state import ui_state
from iqpilot.talos.ui.lib.live_audio_badge import draw_live_audio_badge
from iqpilot.talos.ui.mici.onroad.alert_renderer import AlertRenderer
from iqpilot.talos.ui.mici.onroad.hud_renderer import HudRenderer
from iqpilot.talos.ui.mici.onroad.model_renderer import ModelRenderer
from iqpilot.talos.ui.mici.onroad.cameraview import CameraView
from iqpilot.talos.ui.mici.onroad.native_mici import MiciHandoff
from iqpilot.system.ui.lib.application import FontWeight, gui_app, MousePos, MouseEvent, TextAlignment, TextAlignmentVertical
from iqpilot.system.ui.widgets.label import UnifiedLabel
from iqpilot.system.ui.widgets import Widget
from iqpilot.common.issue_debug import log_issue_limited
from iqpilot.common.filter_simple import BounceFilter, FirstOrderFilter
from iqpilot.talos.ui.onroad.road_camera import ROAD_CAM, WIDE_CAM, RoadCamera, is_indigo_bundle, road_camera_stream
from enum import IntEnum
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.ui.mici.onroad.navigation import MiciNavigation

if gui_app.iqpilot_ui():
  from iqpilot.ui.mici.onroad.hud_renderer import IQMiciHudRenderer as HudRenderer
  from iqpilot.talos.ui.ui_state import OnroadTimerStatus


class BookmarkState(IntEnum):
  HIDDEN = 0
  DRAGGING = 1
  TRIGGERED = 2


CAM_Y_OFFSET = 20
MICI_BORDER_THICKNESS = 50
MICI_BORDER_ROUNDNESS = 0.2 * 1.02
LONG_MODE_ICON_SIZE = 28
LONG_MODE_ICON_MARGIN = 18
VIGNETTE_WIDTH = 100
VIGNETTE_HEIGHT = 88
VIGNETTE_ALPHA = 235
VIGNETTE_SHAPE = 4.0
VIGNETTE_CORE = 0.1


def corner_vignette_alpha(width: int, height: int) -> np.ndarray:
  dx = (width - (np.arange(width) + 0.5)) / width
  dy = (height - (np.arange(height) + 0.5)) / height
  dist = (dx[None, :] ** VIGNETTE_SHAPE + dy[:, None] ** VIGNETTE_SHAPE) ** (1 / VIGNETTE_SHAPE)
  t = np.clip((dist - VIGNETTE_CORE) / (1 - VIGNETTE_CORE), 0.0, 1.0)
  return (VIGNETTE_ALPHA * (1 - t * t * (3 - 2 * t))).astype(np.uint8)


def corner_vignette_texture() -> rl.Texture:
  rgba = np.zeros((VIGNETTE_HEIGHT, VIGNETTE_WIDTH, 4), dtype=np.uint8)
  rgba[..., 3] = corner_vignette_alpha(VIGNETTE_WIDTH, VIGNETTE_HEIGHT)
  image = rl.gen_image_color(VIGNETTE_WIDTH, VIGNETTE_HEIGHT, rl.BLANK)
  try:
    texture = rl.load_texture_from_image(image)
  finally:
    rl.unload_image(image)
  rl.update_texture(texture, rgba.tobytes())
  rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
  return texture


class BookmarkIcon(Widget):
  PEEK_THRESHOLD = 50
  FULL_VISIBLE_OFFSET = 200
  HIDDEN_OFFSET = -50

  def __init__(self, bookmark_callback):
    super().__init__()
    self._bookmark_callback = bookmark_callback
    self._icon = gui_app.texture("icons_mici/onroad/bookmark.png", 180, 180)
    self._icon_fill = gui_app.texture("icons_mici/onroad/bookmark_fill.png", 180, 180)
    self._active_icon = self._icon
    self._offset_filter = BounceFilter(0.0, 0.1, 1 / gui_app.target_fps)

    self._interacting = False
    self._state = BookmarkState.HIDDEN
    self._swipe_start_x = 0.0
    self._swipe_current_x = 0.0
    self._is_swiping = False
    self._is_swiping_left: bool = False
    self._triggered_time: float = 0.0

  def is_swiping_left(self) -> bool:
    return self._is_swiping_left

  def interacting(self):
    interacting, self._interacting = self._interacting, False
    return interacting

  def _update_state(self):
    if self._state == BookmarkState.DRAGGING:
      swipe_offset = self._swipe_start_x - self._swipe_current_x
      swipe_offset = min(swipe_offset, self.FULL_VISIBLE_OFFSET + 50)
      self._offset_filter.update(swipe_offset)

    elif self._state == BookmarkState.TRIGGERED:
      self._offset_filter.update(self.FULL_VISIBLE_OFFSET)
      if rl.get_time() - self._triggered_time >= 1.5:
        self._state = BookmarkState.HIDDEN

    elif self._state == BookmarkState.HIDDEN:
      self._offset_filter.update(self.HIDDEN_OFFSET)

      if self._offset_filter.x < 1e-3:
        self._interacting = False
        self._active_icon = self._icon

  def _handle_mouse_event(self, mouse_event: MouseEvent):
    if not ui_state.started:
      return

    if mouse_event.left_pressed:
      self._swipe_start_x = mouse_event.pos.x
      self._swipe_current_x = mouse_event.pos.x
      self._is_swiping = True
      self._is_swiping_left = False
      self._state = BookmarkState.DRAGGING
      self._active_icon = self._icon

    elif mouse_event.left_down and self._is_swiping:
      self._swipe_current_x = mouse_event.pos.x
      swipe_offset = self._swipe_start_x - self._swipe_current_x
      self._is_swiping_left = swipe_offset > 0
      if self._is_swiping_left:
        self._interacting = True

    elif mouse_event.left_released:
      if self._is_swiping:
        swipe_distance = self._swipe_start_x - self._swipe_current_x

        if swipe_distance > self.PEEK_THRESHOLD:
          self._state = BookmarkState.TRIGGERED
          self._triggered_time = rl.get_time()
          self._active_icon = self._icon_fill
          self._bookmark_callback()
        else:
          self._state = BookmarkState.HIDDEN

        self._is_swiping = False
        self._is_swiping_left = False

  def native_state(self) -> tuple[float, bool]:
    return self._offset_filter.x, self._active_icon is self._icon_fill

  def _render(self, _):
    if self._offset_filter.x > 0:
      icon_x = self.rect.x + self.rect.width - round(self._offset_filter.x)
      icon_y = self.rect.y + (self.rect.height - self._active_icon.height) / 2
      rl.draw_texture(self._active_icon, int(icon_x), int(icon_y), rl.WHITE)


class AugmentedRoadView(CameraView):
  def __init__(self, bookmark_callback=None, stream_type: VisionStreamType = ROAD_CAM):
    super().__init__("camerad", stream_type)
    self._set_placeholder_color(rl.BLACK)

    self._camera = RoadCamera()
    self._matrix_cache_key = None
    self._cached_matrix = None
    self._content_rect = rl.Rectangle()

    self._bookmark_icon = BookmarkIcon(bookmark_callback)

    self._navigation = MiciNavigation()
    self._model_renderer = ModelRenderer()
    self._hud_renderer = HudRenderer()
    self._alert_renderer = AlertRenderer()
    self._nav_alpha = FirstOrderFilter(0.0, 0.15, 1 / gui_app.target_fps)
    self._experimental_txt = gui_app.texture("icons_mici/experimental_mode_mici.png",
                                             LONG_MODE_ICON_SIZE,
                                             LONG_MODE_ICON_SIZE)
    self._vignette = corner_vignette_texture()
    self._offroad_label = UnifiedLabel(tr("start the car to\nuse IQ.Pilot"), 54, FontWeight.DISPLAY,
                                       text_color=rl.Color(255, 255, 255, int(255 * 0.9)),
                                       alignment=TextAlignment.CENTER,
                                       alignment_vertical=TextAlignmentVertical.MIDDLE)

    self._native = MiciHandoff()
    self._pm = messaging.PubMaster(['uiDebug'])

  def is_swiping_left(self) -> bool:
    return self._bookmark_icon.is_swiping_left()

  def _update_state(self):
    super()._update_state()
    self._navigation.update()
    if ui_state.panda_type == log.PandaState.PandaType.unknown:
      self._offroad_label.set_text(tr("system booting"))
    else:
      self._offroad_label.set_text(tr("start the car to\nuse IQ.Pilot"))

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if not self._bookmark_icon.interacting():
      super()._handle_mouse_release(mouse_pos)

  def _render(self, _):
    start_draw = time.monotonic()
    self._content_rect = rl.Rectangle(self.rect.x, self.rect.y, self.rect.width, self.rect.height)

    indigo = self._camera.indigo_latch(is_indigo_bundle(ui_state.active_bundle))
    self.guard_streams = indigo is not None
    self.switch_stream(road_camera_stream(ui_state.sm, self.available_streams, self.stream_type, indigo))
    self._update_calibration()

    rl.begin_scissor_mode(int(self._content_rect.x), int(self._content_rect.y), int(self._content_rect.width), int(self._content_rect.height))

    super()._render(self._content_rect)

    alert_to_render, _ = self._alert_renderer.will_render()
    nav_alpha = self._nav_alpha.update(1.0 if ui_state.started and self._navigation.active and alert_to_render is None else 0.0)
    self._hud_renderer.set_can_draw_top_icons(alert_to_render is None)
    native = self._native.begin(start_draw, self._hud_renderer, self._content_rect)
    if native:
      self._native.draw_model(self, self._content_rect)
    else:
      self._model_renderer.render(self._content_rect)
    if ui_state.started:
      if native:
        self._native.draw("long", self._content_rect)
      else:
        self._draw_long_mode_icon()
      if native:
        self._native.draw_nav(self._navigation, nav_alpha, self._content_rect)
      else:
        self._navigation.render(self._content_rect, nav_alpha)
    if native:
      self._native.draw("badge", self._content_rect)
    elif alert_to_render is None:
      draw_live_audio_badge(self._content_rect, ui_state.remote_listening, ui_state.remote_talking, font_size=22, bottom_margin=16)
    if ui_state.started:
      if native:
        self._alert_renderer.render_native(self._content_rect, self._native)
      else:
        self._alert_renderer.render(self._content_rect)
    if native:
      self._hud_renderer.render_native(self._content_rect, self._native)
    else:
      self._hud_renderer.render(self._content_rect)

    rl.end_scissor_mode()

    if native:
      self._native.draw("border", self._content_rect)
    else:
      self._draw_border()
    if native:
      self._native.draw_bookmark(self._bookmark_icon, self.rect)
    else:
      self._bookmark_icon.render(self.rect)

    draw_time_ms = (time.monotonic() - start_draw) * 1000
    if draw_time_ms > 40.0:
      log_issue_limited(
        "ui_draw_slow_mici",
        "ui",
        f"mici onroad draw slow drawTimeMillis={draw_time_ms:.2f} navActive={getattr(ui_state.sm['iqNavState'], 'active', False)}",
        interval_sec=1.0,
      )
    msg = messaging.new_message('uiDebug')
    msg.uiDebug.drawTimeMillis = draw_time_ms
    self._pm.send('uiDebug', msg)

    if not ui_state.started:
      if native:
        self._native.draw("offroad", self._content_rect)
      else:
        rl.draw_rectangle(int(self.rect.x), int(self.rect.y), int(self.rect.width), int(self.rect.height), rl.Color(0, 0, 0, 175))
        self._offroad_label.render(self._content_rect)

  def _draw_long_mode_icon(self) -> None:
    if not ui_state.sm['carParams'].openpilotLongitudinalControl:
      return

    icon = self._experimental_txt

    right = self._content_rect.x + self._content_rect.width
    bottom = self._content_rect.y + self._content_rect.height
    rl.draw_texture(self._vignette, int(right - VIGNETTE_WIDTH), int(bottom - VIGNETTE_HEIGHT), rl.WHITE)
    pos_x = right - LONG_MODE_ICON_MARGIN - icon.width
    pos_y = bottom - LONG_MODE_ICON_MARGIN - icon.height
    rl.draw_texture(icon, int(pos_x), int(pos_y), rl.WHITE)

  def _draw_border(self):
    r = self._content_rect
    self._retain("border", (r.x, r.y, r.width, r.height), lambda: rl.draw_rectangle_rounded_lines_ex(
      self._content_rect, MICI_BORDER_ROUNDNESS, 10, MICI_BORDER_THICKNESS, rl.BLACK))

  def _offroad_transition(self):
    super()._offroad_transition()
    self._camera.indigo.reset()

  def _update_calibration(self):
    self._camera.update(ui_state.sm)

  def _calc_frame_matrix(self, rect: rl.Rectangle) -> np.ndarray:
    wide = self.geometry_stream == WIDE_CAM
    speed = ui_state.sm['carState'].vEgo
    full_view = is_indigo_bundle(ui_state.active_bundle)
    key = (self._camera.calibration_frame, self._camera.device is not None, rect.width, rect.height, wide, full_view, round(speed, 1))
    if key != self._matrix_cache_key:
      if full_view:
        zoom = self._camera.full_view_zoom(rect.width, rect.height, wide)
      else:
        zoom = 0.7 * 1.5 if wide else np.interp(speed, [10, 30], [0.8, 1.0])
      self._cached_matrix, _, overlay = self._camera.transforms(wide, zoom, rect.width, rect.height, camera_y_offset=CAM_Y_OFFSET)
      self._model_renderer.set_transform(overlay)
      self._matrix_cache_key = key
    return self._cached_matrix

  def show_event(self):
    if gui_app.iqpilot_ui():
      ui_state.reset_onroad_sleep_timer(OnroadTimerStatus.RESUME)

  def hide_event(self):
    if gui_app.iqpilot_ui():
      ui_state.reset_onroad_sleep_timer(OnroadTimerStatus.PAUSE)
