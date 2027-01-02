from __future__ import annotations

import ctypes
import time

import raylib_nb as rl
from dataclasses import dataclass
from typing import TYPE_CHECKING
from enum import Enum, IntEnum, auto
import iqpilot.cereal.messaging as messaging
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.talos.ui.layouts.sidebar import Sidebar, SIDEBAR_WIDTH
from iqpilot.talos.ui.layouts.home import HomeLayout
from iqpilot.talos.ui.ui_state import device, ui_state, publish_bookmark
from iqpilot.talos.ui.layouts.slide_plan import (PARALLAX, MAX_DIM, SHADOW_W, PlaneDrag, PlaneSlide, clamp,
                                                     ease_emphasized, slide_geometry)
from iqpilot.talos.ui.layouts.swipe_back import SwipeBackLayout, SWIPE_SETTLE_SECONDS
from iqpilot.system.ui.widgets import Widget
from iqpilot.talos.ui.layouts.onboarding import OnboardingWindow
from iqpilot.ui.optional_private import PRIVATE_LOAD_LOCK

_SOFT_UI = getattr(rl, "PIXEL_ORDER", None) is not None

if TYPE_CHECKING:
  from iqpilot.ui.layouts.settings.iq_panels import PanelType


class MainState(IntEnum):
  HOME = 0
  SETTINGS = 1
  ONROAD = 2
  STATS = 3
  NAV = 4
  ROUTES = 5
  VIDEO = 6


OFFROAD_TRANSITION_SECONDS = 0.30
TRANSITION_SURFACE_OVERSCAN = 4
TRANSITION_SURFACE_BG = rl.Color(10, 10, 10, 255)


class MenuTransitionState(Enum):
  IDLE = auto()
  PUSHING = auto()
  POPPING = auto()


@dataclass
class MenuTransition:
  state: MenuTransitionState = MenuTransitionState.IDLE
  t: float = 0.0
  duration: float = OFFROAD_TRANSITION_SECONDS
  from_screen: object | None = None
  to_screen: object | None = None
  primed: bool = False
  landed: bool = False
  plane: PlaneSlide | None = None
  plane_driven: bool = False

  @property
  def active(self) -> bool:
    return self.state != MenuTransitionState.IDLE


TRANSITION_PARALLAX = PARALLAX
TRANSITION_MAX_DIM = MAX_DIM
TRANSITION_SHADOW_W = SHADOW_W
TRANSITION_MIN_DIM = 4
PANEL_REQUEST = 100
NETWORK_REQUEST_TAILSCALE = 12
NETWORK_REQUEST_ESIM_SCAN = 13
NETWORK_REQUEST_ESIM_EVENTS = range(62, 70)
TRANSITION_DIM_DELAY = 0.4

PRERENDER_IDLE_FRAMES = 3
PRERENDER_INTERVAL = 2.0
PRERENDER_MAX_AGE = 10.0
PREPARE_BANDS = 4
PREPARE_MAX_PRIOR_WORK = 0.006
PRERENDER_PAIRS = {MainState.HOME: MainState.SETTINGS, MainState.SETTINGS: MainState.HOME}


class _LazyLayouts(dict):
  def __init__(self, factories):
    super().__init__()
    self._factories = factories

  def __missing__(self, key):
    with PRIVATE_LOAD_LOCK:
      layout = self._factories[key]()
    self[key] = layout
    return layout

  def build_next(self, order) -> bool:
    for key in order:
      if key not in self:
        self[key]
        return True
    return False


PREBUILD_ORDER = (MainState.ONROAD, MainState.SETTINGS, MainState.NAV, MainState.STATS, MainState.ROUTES, MainState.VIDEO)


class MainLayout(SwipeBackLayout):
  def __init__(self):
    super().__init__()

    self._pm = messaging.PubMaster(['userBookmark'])

    self._sidebar = Sidebar()
    self._sidebar.set_visible(False)
    self._current_mode = MainState.HOME
    self._prev_onroad = False

    self._layouts = _LazyLayouts({
      MainState.HOME: self._build_home,
      MainState.SETTINGS: self._build_settings,
      MainState.ONROAD: self._build_onroad,
      MainState.STATS: self._build_stats,
      MainState.NAV: self._build_nav,
      MainState.ROUTES: self._build_routes,
      MainState.VIDEO: self._build_video,
    })
    self._layouts[MainState.HOME]
    self._frames_rendered = 0

    self._sidebar_rect = rl.Rectangle(0, 0, 0, 0)
    self._content_rect = rl.Rectangle(0, 0, 0, 0)
    self._transition = MenuTransition()
    self._slide_surfaces: dict = {}
    self._slide_generation = 0
    self._prepared: dict = {}
    self._pages: dict = {}
    self._on_screen: int | None = None

    self._swipe_render_target: MainState | None = None
    self._plane_drag: PlaneDrag | None = None
    self._swipe_landed = False
    self._back_events_done = False
    self._sidebar.set_callbacks(on_settings=self.open_settings,
                                on_flag=self._on_bookmark_clicked,
                                open_settings=self._open_toggles)
    device.add_interactive_timeout_callback(self._on_interactive_timeout)

    self._onboarding_window = OnboardingWindow()
    if not self._onboarding_window.completed:
      gui_app.set_modal_overlay(self._onboarding_window)

  def _render(self, _):
    self._handle_onroad_transition()
    self._render_main_content()
    self._frames_rendered += 1
    if self._frames_rendered > 2:
      self._layouts.build_next(PREBUILD_ORDER)

  def _build_home(self):
    layout = HomeLayout()
    layout.set_settings_callback(self.open_settings)
    layout.set_stats_callback(self.open_stats)
    layout.set_nav_callback(self.open_nav)
    layout.set_routes_callback(self.open_routes)
    return layout

  def _build_settings(self):
    from iqpilot.talos.ui.layouts.settings_hub import SettingsHubLayout
    layout = SettingsHubLayout()
    layout.set_callbacks(on_close=self._set_mode_for_state)
    return layout

  def _build_onroad(self):
    from iqpilot.talos.ui.onroad.augmented_road_view import AugmentedRoadView
    layout = AugmentedRoadView()
    layout.set_click_callback(self._on_onroad_clicked)
    return layout

  def _build_stats(self):
    from iqpilot.ui.layouts.settings.drive_history import StatsLayout
    layout = StatsLayout()
    layout.set_on_back(self._set_mode_for_state)
    return layout

  def _build_nav(self):
    from iqpilot.talos.ui.layouts.nav import NavLayout
    layout = NavLayout()
    layout.set_on_back(self._set_mode_for_state)
    return layout

  def _build_routes(self):
    from iqpilot.talos.ui.layouts.routes import RoutesLayout
    layout = RoutesLayout()
    layout.set_on_back(self._set_mode_for_state)
    layout.set_on_play(self.open_video)
    return layout

  def _build_video(self):
    from iqpilot.talos.ui.layouts.video_player import VideoPlayerLayout
    layout = VideoPlayerLayout()
    layout.set_on_back(self.open_routes)
    return layout

  def _update_layout_rects(self):
    self._sidebar_rect = rl.Rectangle(self._rect.x, self._rect.y, SIDEBAR_WIDTH, self._rect.height)

    x_offset = SIDEBAR_WIDTH if self._sidebar.is_visible else 0
    self._content_rect = rl.Rectangle(self._rect.x + x_offset, self._rect.y, self._rect.width - x_offset, self._rect.height)

  def _handle_onroad_transition(self):
    if ui_state.started != self._prev_onroad:
      self._prev_onroad = ui_state.started

      self._set_mode_for_state()

  def _car_stationary(self) -> bool:
    if not ui_state.sm.valid["carState"]:
      return False
    return ui_state.sm["carState"].vEgo < 0.1

  def _on_interactive_timeout(self):
    if self._current_mode == MainState.SETTINGS and ui_state.started and self._car_stationary():
      return
    self._set_mode_for_state()

  def _set_mode_for_state(self):
    if ui_state.started:
      if self._current_mode != MainState.ONROAD:
        self._set_sidebar_visible(False)
      self._set_current_layout(MainState.ONROAD)
    else:
      self._set_current_layout(MainState.HOME)
      self._set_sidebar_visible(False)

  def _set_current_layout(self, layout: MainState):
    if self._transition.active:
      if layout == MainState.ONROAD or ui_state.started:
        self._cancel_transition()
      elif layout == self._current_mode:
        self._cancel_transition()
        return
      else:
        return

    if layout == self._current_mode:
      return

    old_mode = self._current_mode
    if self._should_animate_transition(old_mode, layout):
      self._start_transition(old_mode, layout)
      return

    self._layouts[old_mode].hide_event()
    self._current_mode = layout
    self._layouts[self._current_mode].show_event()

  def _should_animate_transition(self, old_mode: MainState, new_mode: MainState) -> bool:
    return (
      not ui_state.started
      and old_mode != MainState.ONROAD
      and new_mode != MainState.ONROAD
      and (old_mode == MainState.HOME or new_mode == MainState.HOME)
    )

  def _start_transition(self, old_mode: MainState, new_mode: MainState):
    state = MenuTransitionState.PUSHING if old_mode == MainState.HOME else MenuTransitionState.POPPING
    self._transition = MenuTransition(
      state=state,
      t=0.0,
      duration=OFFROAD_TRANSITION_SECONDS,
      from_screen=old_mode,
      to_screen=new_mode,
    )
    self._layouts[new_mode].show_event()
    self._invalidate_slide_surfaces()

  def _release_plane_transition(self):
    plane = self._transition.plane
    if plane is not None:
      plane.release()
      self._transition.plane = None
      rl.request_full_frame()

  def _cancel_transition(self):
    self._release_plane_transition()
    pending_mode = self._transition.to_screen
    if pending_mode is not None and pending_mode != self._current_mode:
      self._layouts[pending_mode].hide_event()
    self._transition = MenuTransition()
    self._invalidate_slide_surfaces()

  def _finish_transition(self):
    self._release_plane_transition()
    self._invalidate_slide_surfaces()
    old_mode = self._transition.from_screen
    new_mode = self._transition.to_screen
    landed = self._transition.landed
    if old_mode is not None:
      self._layouts[old_mode].hide_event()
    if new_mode is not None:
      self._current_mode = new_mode
      if landed:
        rl.invalidate_screen()
    self._transition = MenuTransition()
    if _SOFT_UI:
      rl.set_transient(False)

  def _render_layout(self, layout: Widget, rect: rl.Rectangle, interactive: bool = True):
    if interactive:
      layout.render(rect)
      return

    enabled = layout._enabled
    layout.set_enabled(False)
    try:
      layout.render(rect)
    finally:
      layout.set_enabled(enabled)

  def _render_layout_surface(self, layout: Widget, rect: rl.Rectangle, interactive: bool = True):
    bg_rect = rl.Rectangle(
      rect.x - TRANSITION_SURFACE_OVERSCAN,
      rect.y - TRANSITION_SURFACE_OVERSCAN,
      rect.width + TRANSITION_SURFACE_OVERSCAN * 2,
      rect.height + TRANSITION_SURFACE_OVERSCAN * 2,
    )
    rl.draw_rectangle_rec(bg_rect, TRANSITION_SURFACE_BG)
    self._render_layout(layout, rect, interactive)

  def _render_layout_surface_translated(self, layout: Widget, rect: rl.Rectangle, x_offset: float):
    if _SOFT_UI:
      surface = self._translated_surface(layout, rect)
      if surface is not None:
        rl.draw_texture_pro(
          surface.texture,
          rl.Rectangle(0, 0, rect.width, rect.height),
          rl.Rectangle(round(rect.x + x_offset), rect.y, rect.width, rect.height),
          rl.Vector2(0, 0), 0.0, rl.WHITE,
        )
        return
    translated_rect = rl.Rectangle(round(rect.x + x_offset), rect.y, rect.width, rect.height)
    self._render_layout_surface(layout, translated_rect, interactive=False)

  def _translated_surface(self, layout: Widget, rect: rl.Rectangle, immediate: bool = False):
    key = id(layout)
    w, h = int(rect.width), int(rect.height)
    entry = self._slide_surfaces.get(key)
    if entry is not None and entry[1] == (w, h, self._slide_generation):
      return entry[0]
    try:
      surface = self._surface_for(layout, w, h)
      snapshot = self._on_screen == key and self._whole_screen(rect) and rl.snapshot_screen(surface)
      if snapshot:
        self._pages[key] = None
      elif not self._take_prepared(layout, surface):
        page = rl.capture_page(lambda: self._draw_page(layout, w, h))
        if page is None:
          rl.begin_texture_mode(surface)
          self._draw_page(layout, w, h)
          rl.end_texture_mode()
        elif immediate:
          rl.draw_page_now(surface, page)
        else:
          rl.draw_page_in_frame(surface, page)
        self._pages[key] = page
    except Exception:
      cloudlog.exception("soft ui: could not render a slide surface")
      self._slide_surfaces.pop(key, None)
      self._pages.pop(key, None)
      return None
    self._prepared.pop(key, None)
    if snapshot:
      self._prepared[key] = {"surface": surface, "page": self._pages[key], "step": PREPARE_BANDS + 1,
                             "stamp": time.monotonic(), "token": self._page_token(layout)}
    self._slide_surfaces[key] = (surface, (w, h, self._slide_generation))
    return surface

  def _surface_for(self, layout: Widget, w: int, h: int):
    entry = self._slide_surfaces.get(id(layout))
    if entry is not None and entry[1][:2] == (w, h):
      return entry[0]
    return rl.load_render_texture(w, h)

  def _draw_page(self, layout: Widget, w: int, h: int):
    rl.clear_background(rl.BLACK)
    self._render_layout(layout, rl.Rectangle(0, 0, w, h), interactive=False)

  @staticmethod
  def _page_token(layout: Widget) -> tuple:
    return (getattr(layout, "_mode", None), getattr(layout, "_cur_panel", None), getattr(layout, "current_state", None))

  def _whole_screen(self, rect: rl.Rectangle) -> bool:
    modal = getattr(getattr(gui_app, "_modal_overlay", None), "overlay", None)
    return modal is None and rect.x == 0 and rect.y == 0 and rect.width == self._rect.width and rect.height == self._rect.height

  def _advance_prepared(self, prep: dict, all_steps: bool):
    while prep["step"] <= PREPARE_BANDS:
      step = prep["step"]
      if step < PREPARE_BANDS:
        h = prep["surface"].height
        rl.draw_page_now(prep["surface"], prep["page"], (h * step // PREPARE_BANDS, h * (step + 1) // PREPARE_BANDS))
      else:
        prep["stamp"] = time.monotonic()
      prep["step"] += 1
      if not all_steps:
        return

  def _take_prepared(self, layout: Widget, surface) -> bool:
    prep = self._prepared.get(id(layout))
    if prep is None or prep["surface"] is not surface or prep["token"] != self._page_token(layout):
      return False
    if time.monotonic() - prep["stamp"] > PRERENDER_MAX_AGE:
      return False
    self._advance_prepared(prep, all_steps=True)
    self._pages[id(layout)] = prep["page"]
    return True

  def _prepare_idle(self, rect: rl.Rectangle):
    if ui_state.started or gui_app.mouse_events or self._swipe_start_pos is not None or not self._whole_screen(rect):
      return
    still = rl.screen_idle_frames() >= PRERENDER_IDLE_FRAMES
    if not still and rl.last_frame_work() > PREPARE_MAX_PRIOR_WORK:
      return
    target = PRERENDER_PAIRS.get(self._current_mode)
    if target is None or target not in self._layouts:
      return
    w, h = int(rect.width), int(rect.height)
    current = self._layouts[self._current_mode]
    if id(current) not in self._slide_surfaces:
      surface = rl.load_render_texture(w, h)
      ctypes.memset(surface.texture._buf, 0, ctypes.sizeof(surface.texture._buf))
      self._slide_surfaces[id(current)] = (surface, (w, h, None))
      return
    if target == MainState.HOME and self._back_target() != MainState.HOME:
      return
    layout = self._layouts[target]
    key = id(layout)
    prep = self._prepared.get(key)
    if prep is not None and prep["step"] <= PREPARE_BANDS and prep["surface"].width == w:
      self._advance_prepared(prep, all_steps=still)
      return
    if prep is not None and time.monotonic() - prep["stamp"] < PRERENDER_INTERVAL:
      return
    try:
      surface = self._surface_for(layout, w, h)
      page = rl.capture_page(lambda: self._draw_page(layout, w, h))
      if page is None:
        return
      token = self._page_token(layout)
      if (prep is not None and prep["surface"] is surface and prep["token"] == token and page.key is not None
          and prep["page"] is not None and prep["page"].key == page.key and prep["page"].epoch == page.epoch):
        prep["stamp"] = time.monotonic()
        return
      prep = {"surface": surface, "page": page, "step": 0, "stamp": time.monotonic(), "token": token}
      self._prepared[key] = prep
      self._slide_surfaces[key] = (surface, (w, h, None))
      if still:
        self._advance_prepared(prep, all_steps=True)
    except Exception:
      cloudlog.exception("soft ui: could not prepare a slide surface")
      self._prepared.pop(key, None)
      self._slide_surfaces.pop(key, None)

  def _invalidate_slide_surfaces(self):
    self._slide_generation += 1

  def _begin_plane_transition(self, content_rect: rl.Rectangle, from_mode: MainState, to_mode: MainState) -> bool:
    layers = rl.plane_layers()
    if layers is None or not self._whole_screen(content_rect) or not layers.covers(content_rect):
      return False
    from_layout = self._layouts[from_mode]
    try:
      if self._translated_surface(from_layout, content_rect, immediate=True) is None:
        return False
      back_mode = from_mode if self._transition.state == MenuTransitionState.PUSHING else to_mode
      top_mode = to_mode if back_mode == from_mode else from_mode
      surfaces = {mode: self._slide_surfaces[id(self._layouts[mode])][0] for mode in (back_mode, top_mode)}
      slide = PlaneSlide(layers, self._transition.state == MenuTransitionState.PUSHING, content_rect.width,
                         content_rect.height, self._transition.duration, TRANSITION_DIM_DELAY, TRANSITION_MIN_DIM)
      if not slide.begin(surfaces[back_mode], surfaces[top_mode]):
        return False
    except Exception:
      cloudlog.exception("soft ui: could not start a plane slide")
      return False
    self._transition.plane = slide
    self._transition.plane_driven = True
    self._on_screen = None
    return True

  def _render_plane_transition(self, content_rect: rl.Rectangle) -> bool:
    if self._transition.landed:
      self._finish_transition()
      return False
    if self._transition.plane is None or self._transition.plane.finished():
      self._transition.landed = True
      self._release_plane_transition()
      if self._whole_screen(content_rect):
        rl.cover_frame()
      self._render_layout_surface_translated(self._layouts[self._transition.to_screen], content_rect, 0.0)
      return True
    rl.draw_rectangle_rec(content_rect, rl.BLACK)
    return True

  def _render_transition(self, content_rect: rl.Rectangle) -> bool:
    if not self._transition.active:
      return False

    from_mode = self._transition.from_screen
    to_mode = self._transition.to_screen
    if from_mode is None or to_mode is None:
      self._finish_transition()
      return False

    if self._transition.plane_driven:
      return self._render_plane_transition(content_rect)

    if _SOFT_UI and not self._transition.primed:
      self._transition.primed = True
      planes = rl.plane_layers() is not None and self._whole_screen(content_rect)
      self._translated_surface(self._layouts[to_mode], content_rect, immediate=planes)
      if planes and self._begin_plane_transition(content_rect, from_mode, to_mode):
        rl.draw_rectangle_rec(content_rect, rl.BLACK)
        rl.request_full_frame()
        return True
      if self._on_screen != id(self._layouts[from_mode]):
        self._render_layout_surface(self._layouts[from_mode], content_rect, interactive=False)
        self._on_screen = id(self._layouts[from_mode]) if self._whole_screen(content_rect) else None
      else:
        self._translated_surface(self._layouts[from_mode], content_rect)
        self._render_layout_surface_translated(self._layouts[from_mode], content_rect, 0.0)
      return True
    self._on_screen = None

    self._transition.t += rl.get_frame_time()
    if self._transition.t >= self._transition.duration:
      if _SOFT_UI and not self._transition.landed:
        self._transition.landed = True
        if self._whole_screen(content_rect):
          rl.cover_frame()
        self._render_layout_surface_translated(self._layouts[to_mode], content_rect, 0.0)
        return True
      self._finish_transition()
      return False

    p = clamp(self._transition.t / self._transition.duration)
    e = ease_emphasized(p)
    w = content_rect.width
    pushing = self._transition.state == MenuTransitionState.PUSHING
    top_x, back_x, back_dim = slide_geometry(pushing, e, w, TRANSITION_DIM_DELAY if _SOFT_UI else 0.0)
    top_mode, back_mode = (to_mode, from_mode) if pushing else (from_mode, to_mode)

    back_rect = rl.Rectangle(round(content_rect.x + back_x), content_rect.y, content_rect.width, content_rect.height)
    edge_x = round(content_rect.x + top_x)
    back_w = int(edge_x - content_rect.x)

    if not _SOFT_UI:
      rl.draw_rectangle_rec(content_rect, TRANSITION_SURFACE_BG)
    elif self._whole_screen(content_rect):
      rl.cover_frame()
    if back_w > 0:
      if _SOFT_UI:
        rl.begin_scissor_mode(int(content_rect.x), int(content_rect.y), back_w, int(content_rect.height))
      self._render_layout_surface_translated(self._layouts[back_mode], content_rect, back_x)
      if back_dim >= TRANSITION_MIN_DIM:
        rl.draw_rectangle_rec(back_rect, rl.Color(0, 0, 0, back_dim))
      if _SOFT_UI:
        rl.end_scissor_mode()
    if edge_x > content_rect.x:
      sh = int(min(TRANSITION_SHADOW_W, edge_x - content_rect.x))
      rl.draw_rectangle_gradient_h(edge_x - sh, int(content_rect.y), sh, int(content_rect.height),
                                   rl.Color(0, 0, 0, 0), rl.Color(0, 0, 0, 120))
    self._render_layout_surface_translated(self._layouts[top_mode], content_rect, top_x)
    return True

  def _open_toggles(self):
    from iqpilot.ui.layouts.settings.iq_panels import PanelType
    self.open_settings(PanelType.TOGGLES)

  def open_settings(self, panel_type: PanelType | None = None):
    self._set_current_layout(MainState.SETTINGS)
    if panel_type is None:
      self._layouts[MainState.SETTINGS].show_grid()
    else:
      self._layouts[MainState.SETTINGS].set_current_panel(panel_type)
    self._set_sidebar_visible(False)

  def open_stats(self):
    self._set_current_layout(MainState.STATS)
    self._set_sidebar_visible(False)

  def open_nav(self):
    self._set_current_layout(MainState.NAV)
    self._set_sidebar_visible(False)

  def nav_view(self):
    return self._layouts[MainState.NAV]

  def open_routes(self):
    self._set_current_layout(MainState.ROUTES)
    self._set_sidebar_visible(False)

  def open_video(self, route: str):
    self._layouts[MainState.VIDEO].set_route(route)
    self._set_current_layout(MainState.VIDEO)
    self._set_sidebar_visible(False)

  def _on_bookmark_clicked(self):
    publish_bookmark(self._pm)

  def _set_sidebar_visible(self, visible: bool):
    self._sidebar.set_visible(visible)
    self._update_layout_rects()

  def open_onroad_settings(self, panel: int | None) -> None:
    from iqpilot.ui.layouts.settings.iq_panels import PanelType
    request, panel = divmod(panel, PANEL_REQUEST) if panel is not None and panel >= 0 else (0, panel)
    self.open_settings(PanelType(panel) if panel in PanelType._value2member_map_ else None)
    if request and panel == PanelType.DEVICE:
      device = self._layouts[MainState.SETTINGS]._panels[PanelType.DEVICE].instance
      action = {4: device._show_driver_camera}.get(request)
      if action is not None:
        action()
    elif request and panel == PanelType.NETWORK:
      network = self._layouts[MainState.SETTINGS]._panels[PanelType.NETWORK].instance
      self._open_network_request(network, request)

  @staticmethod
  def _open_network_request(network, request: int) -> None:
    from iqpilot.system.ui.widgets.network import PanelType as NetworkPanel
    if request == NETWORK_REQUEST_TAILSCALE:
      network._set_current_panel(NetworkPanel.ADVANCED)
      network._advanced_panel._tailscale_login()
    elif request == NETWORK_REQUEST_ESIM_SCAN:
      network._set_current_panel(NetworkPanel.ESIM)
      network._esim_panel._scan_qr()
    elif request in NETWORK_REQUEST_ESIM_EVENTS:
      network._set_current_panel(NetworkPanel.ESIM)

  def settings_visible(self) -> bool:
    return self._current_mode == MainState.SETTINGS

  def _on_onroad_clicked(self):
    self._set_sidebar_visible(not self._sidebar.is_visible)

  def _back_target(self) -> MainState | None:
    if ui_state.started:
      return None
    mode = self._current_mode
    if mode == MainState.VIDEO:
      return MainState.ROUTES
    if mode in (MainState.SETTINGS, MainState.STATS, MainState.NAV, MainState.ROUTES):
      if mode == MainState.SETTINGS and getattr(self._layouts[MainState.SETTINGS], "_mode", "grid") == "panel":
        return None
      return MainState.HOME
    return None

  def _can_swipe_back(self) -> bool:
    return not self._transition.active and self._back_target() is not None

  def _pre_complete_back(self, target: MainState | None):
    old_mode = self._current_mode
    if target is None or old_mode == target or self._back_events_done:
      return
    self._layouts[old_mode].hide_event()
    self._layouts[target].show_event()
    self._back_events_done = True
    rect = self._content_rect if self._sidebar.is_visible else self._rect
    layout = self._layouts[target]
    w, h = int(rect.width), int(rect.height)
    try:
      rl.capture_page(lambda: self._draw_page(layout, w, h))
    except Exception:
      cloudlog.exception("soft ui: could not warm the page behind a back swipe")

  def _complete_back(self, target: MainState, landed: bool = False):
    old_mode = self._current_mode
    if old_mode == target:
      return
    if not self._back_events_done:
      self._layouts[old_mode].hide_event()
      self._layouts[target].show_event()
    self._back_events_done = False
    self._current_mode = target
    if landed:
      rl.invalidate_screen()
    if _SOFT_UI:
      rl.set_transient(False)

  def _begin_swipe_settle(self, complete: bool):
    target = self._back_target()
    if target is not None:
      self._swipe_render_target = target
      self._swipe_landed = False
      super()._begin_swipe_settle(complete)
      if self._plane_drag is not None:
        self._plane_drag.settle(min(self._swipe_dx, self._rect.width), self._swipe_settle_to, SWIPE_SETTLE_SECONDS)

  def _update_swipe_settle(self) -> bool:
    drag = self._plane_drag
    if drag is not None:
      if not drag.finished():
        return True
      self._swipe_settle_t = SWIPE_SETTLE_SECONDS
      self._release_plane_drag()
    if self._advance_swipe_settle():
      return True
    if _SOFT_UI and self._swipe_completing and not self._swipe_landed:
      self._swipe_landed = True
      self._pre_complete_back(self._swipe_render_target)
      return True
    self._swipe_settling = False
    target, completing = self._swipe_render_target, self._swipe_completing
    self._swipe_render_target = None
    self._swipe_completing = False
    self._swipe_dx = 0.0
    if completing and target is not None:
      self._complete_back(target, landed=self._swipe_landed)
    return False

  def _release_plane_drag(self):
    drag = self._plane_drag
    if drag is not None:
      drag.release()
      self._plane_drag = None
      rl.request_full_frame()

  def _plane_drag_frame(self, rect: rl.Rectangle, target: MainState) -> bool:
    drag = self._plane_drag
    dx = min(self._swipe_dx, rect.width)
    if drag is None:
      layers = rl.plane_layers()
      if self._swipe_settling or layers is None or not self._whole_screen(rect) or not layers.covers(rect):
        return False
      current = self._layouts[self._current_mode]
      try:
        back_surface = self._translated_surface(self._layouts[target], rect, immediate=True)
        front_surface = self._translated_surface(current, rect, immediate=True)
        drag = PlaneDrag(layers, rect.width, rect.height)
        if back_surface is None or front_surface is None or not drag.begin(back_surface, front_surface, dx):
          return False
      except Exception:
        cloudlog.exception("soft ui: could not start a plane swipe")
        return False
      self._plane_drag = drag
      self._on_screen = None
      rl.request_full_frame()
    elif not drag.alive():
      self._release_plane_drag()
      return False
    elif not drag.settling:
      drag.move(dx)
    rl.draw_rectangle_rec(rect, rl.BLACK)
    return True

  def _render_swipe_drag(self, rect: rl.Rectangle, target: MainState):
    if _SOFT_UI and self._plane_drag_frame(rect, target):
      return
    dx = min(self._swipe_dx, rect.width)
    if not _SOFT_UI:
      rl.draw_rectangle_rec(rect, TRANSITION_SURFACE_BG)
    elif self._whole_screen(rect):
      rl.cover_frame()
    self._render_layout_surface_translated(self._layouts[target], rect, dx - rect.width)
    self._render_layout_surface_translated(self._layouts[self._current_mode], rect, dx)
    self._on_screen = None

  def _render_main_content(self):
    if _SOFT_UI:
      rl.set_transient(self._transition.active or self._swipe_settling or self._swipe_active)
    if self._sidebar.is_visible:
      self._sidebar.render(self._sidebar_rect)

    content_rect = self._content_rect if self._sidebar.is_visible else self._rect
    if self._render_transition(content_rect):
      return
    if self._swipe_settling:
      if self._update_swipe_settle():
        self._render_swipe_drag(content_rect, self._swipe_render_target)
        return
    elif self._swipe_active:
      target = self._back_target()
      if target is not None:
        self._render_swipe_drag(content_rect, target)
        return
    self._release_plane_drag()
    self._invalidate_slide_surfaces()
    layout = self._layouts[self._current_mode]
    layout.render(content_rect)
    self._on_screen = id(layout) if self._whole_screen(content_rect) else None
    if _SOFT_UI:
      self._prepare_idle(content_rect)
