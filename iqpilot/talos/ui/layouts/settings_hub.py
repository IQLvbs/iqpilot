import raylib_nb as rl
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto

from iqpilot.common.params import Params
from iqpilot.ui.layouts.settings.iq_panels import PanelType, settings_panels
from iqpilot.talos.ui.layouts.home import _format_updater_description
from iqpilot.talos.ui.ui_state import ui_state
from iqpilot.ui.onroad.big_model_status import DockStatus, egpu_dock_status
from iqpilot.talos.ui.widgets.screen_header import ScreenHeader, HEADER_HEIGHT, BACK_BTN_SIZE
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.ui.lib.application import gui_app, FontWeight, MousePos, TextAlignmentVertical
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.talos.ui.layouts.slide_plan import PARALLAX, MAX_DIM, SHADOW_W, PlaneSlide, clamp, ease_emphasized, slide_geometry
from iqpilot.talos.ui.layouts.swipe_back import SwipeBackLayout
from iqpilot.system.ui.widgets import Widget, DialogResult
from iqpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from iqpilot.system.ui.widgets.label import UnifiedLabel
from iqpilot.system.ui.lib.power_request import request_reboot, request_shutdown


MARGIN = 40
SPACING = 25
COLUMNS = 3
PILL_GAP = 24
PILL_MIN_HEIGHT = 150
BUBBLE_SIZE = 86
BUBBLE_RED = rl.Color(226, 60, 52, 255)
BUBBLE_RED_PRESSED = rl.Color(245, 92, 82, 255)
BUBBLE_GREY = rl.Color(70, 72, 78, 255)
BUBBLE_GREY_PRESSED = rl.Color(95, 98, 106, 255)
BUBBLE_TEAL = rl.Color(16, 185, 169, 255)
BUBBLE_TEAL_PRESSED = rl.Color(22, 210, 192, 255)
SETTINGS_TRANSITION_SECONDS = 0.28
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
  duration: float = SETTINGS_TRANSITION_SECONDS
  from_screen: object | None = None
  to_screen: object | None = None
  primed: bool = False
  plane: PlaneSlide | None = None
  plane_driven: bool = False
  landed: bool = False

  @property
  def active(self) -> bool:
    return self.state != MenuTransitionState.IDLE


TRANSITION_PARALLAX = PARALLAX
TRANSITION_MAX_DIM = MAX_DIM
TRANSITION_SHADOW_W = SHADOW_W
TRANSITION_MIN_DIM = 1


class SettingsPill(Widget):

  BG = rl.Color(38, 40, 46, 255)
  BG_PRESSED = rl.Color(54, 57, 65, 255)
  BORDER = rl.Color(255, 255, 255, 38)

  def __init__(self, icon_path: str, label: str | Callable[[], str], on_click: Callable[[], None]):
    super().__init__()
    self._label = label
    self._icon = gui_app.texture(icon_path, 80, 80, keep_aspect_ratio=True) if icon_path else None
    self.set_click_callback(on_click)

  def _render(self, rect: rl.Rectangle):
    rl.draw_rectangle_rounded(rect, 0.25, 20, self.BG_PRESSED if self.is_pressed else self.BG)
    rl.draw_rectangle_rounded_lines_ex(rect, 0.25, 20, 2, self.BORDER)

    font = gui_app.font(FontWeight.MEDIUM)
    label_size = 50
    label = self._label() if callable(self._label) else self._label
    ts = measure_text_cached(font, label, label_size)
    icon_w = self._icon.width if self._icon else 0
    gap = 24 if self._icon else 0
    group_w = icon_w + gap + ts.x
    x = rect.x + (rect.width - group_w) / 2
    cy = rect.y + rect.height / 2

    if self._icon:
      rl.draw_texture(self._icon, int(x), int(cy - self._icon.height / 2), rl.WHITE)
      x += icon_w + gap
    rl.draw_text_ex(font, label, rl.Vector2(int(x), int(cy - ts.y / 2)), label_size, 0, rl.WHITE)


class SettingsHubLayout(SwipeBackLayout):

  def __init__(self):
    super().__init__()
    self._params = Params()
    self._panels = settings_panels()
    self._header = self._child(ScreenHeader(lambda: tr("Settings")))
    self._on_close: Callable[[], None] | None = None

    self._mode = "grid"
    self._cur_panel = PanelType.DEVICE

    self._version_text = _format_updater_description(self._params.get("UpdaterCurrentDescription"))
    self._version_label = UnifiedLabel("", font_size=44, font_weight=FontWeight.MEDIUM,
                                       text_color=rl.Color(185, 185, 190, 255),
                                       alignment_vertical=TextAlignmentVertical.MIDDLE,
                                       wrap_text=False, scroll=True)
    self._transition = MenuTransition()

    self._restart_icon = gui_app.texture("icons/iq/restart.png", 48, 48, keep_aspect_ratio=True)
    self._power_icon = gui_app.texture("icons/iq/power.png", 48, 48, keep_aspect_ratio=True)
    self._offroad_icon = gui_app.texture("icons/iq/square-parking.png", 48, 48, keep_aspect_ratio=True)
    self._night_icon = gui_app.texture("icons/iq/moon.png", 48, 48, keep_aspect_ratio=True)
    self._bell_icon = gui_app.texture("icons/iq/bell.png", 48, 48, keep_aspect_ratio=True)
    self._bell_slash_icon = gui_app.texture("icons/iq/bell-slash.png", 48, 48, keep_aspect_ratio=True)
    self._dock_icon = gui_app.texture("icons_mici/egpu.png", 52, 40, keep_aspect_ratio=True)
    self._restart_rect = rl.Rectangle(0, 0, 0, 0)
    self._power_rect = rl.Rectangle(0, 0, 0, 0)
    self._offroad_rect = rl.Rectangle(0, 0, 0, 0)
    self._night_rect = rl.Rectangle(0, 0, 0, 0)
    self._silent_rect = rl.Rectangle(0, 0, 0, 0)
    self._dock_rect = rl.Rectangle(0, 0, 0, 0)

    self._pills = [
      SettingsPill(panel.icon, lambda info=panel: tr(info.name), lambda pt=key: self._open_panel(pt))
      for key, panel in self._panels.items()
    ]

  def set_callbacks(self, on_close: Callable[[], None] | None = None):
    self._on_close = on_close

  def show_grid(self):
    self._mode = "grid"
    self._clear_transition()

  def set_current_panel(self, panel_type):
    self._open_panel(panel_type)

  def show_event(self):
    super().show_event()
    self._mode = "grid"
    self._clear_transition()
    self._version_text = _format_updater_description(self._params.get("UpdaterCurrentDescription"))

  def _open_panel(self, panel_type):
    if self._transition.active:
      return

    from_grid = self._mode == "grid"
    if self._cur_panel != panel_type:
      self._panels[self._cur_panel].instance.hide_event()
      self._cur_panel = panel_type
      self._panels[panel_type].instance.show_event()
    if from_grid and not ui_state.started:
      self._start_transition("grid", "panel", MenuTransitionState.PUSHING)
    else:
      self._mode = "panel"

  def _back_to_grid(self):
    if self._mode == "panel" and not self._transition.active:
      self._start_transition("panel", "grid", MenuTransitionState.POPPING)

  def _can_swipe_back(self) -> bool:
    return self._mode == "panel" and not self._transition.active

  def _start_transition(self, from_mode: str, to_mode: str, state: MenuTransitionState):
    self._transition = MenuTransition(
      state=state,
      t=0.0,
      duration=SETTINGS_TRANSITION_SECONDS,
      from_screen=from_mode,
      to_screen=to_mode,
    )

  def _render(self, rect: rl.Rectangle):
    if self._render_transition(rect):
      return

    if self._swipe_settling:
      if self._update_swipe_settle():
        self._render_swipe_drag(rect)
        return
    elif self._swipe_active and self._mode == "panel":
      self._render_swipe_drag(rect)
      return

    self._render_mode(self._mode, rect)

  def _update_swipe_settle(self) -> bool:
    if self._advance_swipe_settle():
      return True
    self._swipe_settling = False
    completing = self._swipe_completing
    self._swipe_completing = False
    self._swipe_dx = 0.0
    if completing:
      self._mode = "grid"
      self._clear_transition()
    return False

  def _render_swipe_drag(self, rect: rl.Rectangle):
    dx = min(self._swipe_dx, rect.width)
    rl.draw_rectangle_rec(rect, TRANSITION_SURFACE_BG)
    self._render_mode_surface_translated("grid", rect, dx - rect.width)
    self._render_mode_surface_translated("panel", rect, dx)

  def _layout_rects(self, rect: rl.Rectangle) -> tuple[rl.Rectangle, rl.Rectangle]:
    header_rect = rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - 2 * MARGIN, HEADER_HEIGHT)
    content_y = header_rect.y + HEADER_HEIGHT + SPACING
    content_rect = rl.Rectangle(rect.x + MARGIN, content_y, rect.width - 2 * MARGIN,
                                rect.y + rect.height - content_y - MARGIN)
    return header_rect, content_rect

  def _render_mode(self, mode: str, rect: rl.Rectangle, interactive: bool = True):
    if mode == "panel":
      self._render_panel(rect, interactive)
    else:
      self._render_grid(rect, interactive)

  def _render_mode_surface(self, mode: str, rect: rl.Rectangle, interactive: bool = True):
    bg_rect = rl.Rectangle(
      rect.x - TRANSITION_SURFACE_OVERSCAN,
      rect.y - TRANSITION_SURFACE_OVERSCAN,
      rect.width + TRANSITION_SURFACE_OVERSCAN * 2,
      rect.height + TRANSITION_SURFACE_OVERSCAN * 2,
    )
    rl.draw_rectangle_rec(bg_rect, TRANSITION_SURFACE_BG)
    self._render_mode(mode, rect, interactive)

  def _render_mode_surface_translated(self, mode: str, rect: rl.Rectangle, x_offset: float):
    translated_rect = rl.Rectangle(round(rect.x + x_offset), rect.y, rect.width, rect.height)
    self._render_mode_surface(mode, translated_rect, interactive=False)

  def _render_transition(self, rect: rl.Rectangle) -> bool:
    if not self._transition.active:
      return False

    from_mode = self._transition.from_screen
    to_mode = self._transition.to_screen
    if from_mode is None or to_mode is None:
      self._finish_transition()
      return False
    from_mode = str(from_mode)
    to_mode = str(to_mode)

    if self._transition.plane_driven:
      return self._render_plane_transition(rect, to_mode)
    if not self._transition.primed:
      self._transition.primed = True
      if self._begin_plane_transition(rect, from_mode, to_mode):
        rl.draw_rectangle_rec(rect, rl.BLACK)
        rl.request_full_frame()
        return True

    self._transition.t += rl.get_frame_time()
    if self._transition.t >= self._transition.duration:
      self._finish_transition()
      return False

    p = clamp(self._transition.t / self._transition.duration)
    e = ease_emphasized(p)
    w = rect.width
    pushing = self._transition.state == MenuTransitionState.PUSHING
    top_x, back_x, back_dim = slide_geometry(pushing, e, w, 0.0)
    top_mode, back_mode = (to_mode, from_mode) if pushing else (from_mode, to_mode)

    back_rect = rl.Rectangle(round(rect.x + back_x), rect.y, rect.width, rect.height)

    rl.draw_rectangle_rec(rect, TRANSITION_SURFACE_BG)
    self._render_mode_surface_translated(back_mode, rect, back_x)
    if back_dim > 0:
      rl.draw_rectangle_rec(back_rect, rl.Color(0, 0, 0, back_dim))
    edge_x = round(rect.x + top_x)
    if edge_x > rect.x:
      sh = int(min(TRANSITION_SHADOW_W, edge_x - rect.x))
      rl.draw_rectangle_gradient_h(edge_x - sh, int(rect.y), sh, int(rect.height),
                                   rl.Color(0, 0, 0, 0), rl.Color(0, 0, 0, 120))
    self._render_mode_surface_translated(top_mode, rect, top_x)
    return True

  def _mode_surface(self, mode: str, rect: rl.Rectangle):
    w, h = int(rect.width), int(rect.height)
    surface = rl.load_render_texture(w, h)

    def draw():
      rl.clear_background(rl.BLACK)
      self._render_mode_surface(mode, rl.Rectangle(0, 0, w, h), interactive=False)

    rl.render_texture_now(surface, draw)
    return surface

  def _begin_plane_transition(self, rect: rl.Rectangle, from_mode: str, to_mode: str) -> bool:
    if not hasattr(rl, "plane_layers") or self._modal_open():
      return False
    layers = rl.plane_layers()
    if layers is None or not layers.covers(rect):
      return False
    pushing = self._transition.state == MenuTransitionState.PUSHING
    try:
      back_mode, top_mode = (from_mode, to_mode) if pushing else (to_mode, from_mode)
      slide = PlaneSlide(layers, pushing, rect.width, rect.height, self._transition.duration, 0.0,
                         TRANSITION_MIN_DIM)
      if not slide.begin(self._mode_surface(back_mode, rect), self._mode_surface(top_mode, rect)):
        return False
    except Exception:
      cloudlog.exception("soft ui: could not start a settings plane slide")
      return False
    self._transition.plane = slide
    self._transition.plane_driven = True
    return True

  @staticmethod
  def _modal_open() -> bool:
    return getattr(getattr(gui_app, "_modal_overlay", None), "overlay", None) is not None

  def _clear_transition(self):
    self._release_plane_transition()
    self._transition = MenuTransition()

  def _release_plane_transition(self):
    plane = self._transition.plane
    if plane is not None:
      plane.release()
      self._transition.plane = None
      rl.request_full_frame()

  def _render_plane_transition(self, rect: rl.Rectangle, to_mode: str) -> bool:
    if self._transition.landed:
      self._finish_transition()
      return False
    if self._transition.plane is None or self._transition.plane.finished():
      self._transition.landed = True
      self._release_plane_transition()
      self._mode = to_mode
      rl.cover_frame()
      self._render_mode(to_mode, rect)
      return True
    rl.draw_rectangle_rec(rect, rl.BLACK)
    return True

  def _finish_transition(self):
    self._release_plane_transition()
    if self._transition.to_screen is not None:
      self._mode = str(self._transition.to_screen)
    self._transition = MenuTransition()

  def _render_widget(self, widget: Widget, rect: rl.Rectangle, interactive: bool):
    if interactive:
      widget.render(rect)
      return

    enabled = widget._enabled
    widget.set_enabled(False)
    try:
      widget.render(rect)
    finally:
      widget.set_enabled(enabled)

  def _render_panel(self, rect: rl.Rectangle, interactive: bool = True):
    header_rect, content_rect = self._layout_rects(rect)

    panel = self._panels[self._cur_panel]
    self._header.set_title(tr(panel.name))
    self._header.set_on_back(self._back_to_grid)
    self._header.set_title_offset(0)
    self._render_widget(self._header, header_rect, interactive)

    rl.draw_rectangle_rounded(rl.Rectangle(content_rect.x + 10, content_rect.y + 10,
                                           content_rect.width - 20, content_rect.height - 20),
                              0.04, 30, TRANSITION_SURFACE_BG)
    inner = rl.Rectangle(content_rect.x + 50, content_rect.y + 25, content_rect.width - 100, content_rect.height - 50)
    self._render_widget(panel.instance, inner, interactive)

  def _render_grid(self, rect: rl.Rectangle, interactive: bool = True):
    header_rect, content_rect = self._layout_rects(rect)

    title = tr("Settings")
    dock_status, dock_progress = egpu_dock_status(ui_state.params, ui_state.sm['deviceState'])
    bubbles = 5 if dock_status == DockStatus.HIDDEN else 6
    title_offset = bubbles * BUBBLE_SIZE + (bubbles - 1) * 18 + 36
    self._header.set_title(title)
    self._header.set_on_back(self._on_close)
    self._header.set_title_offset(title_offset)
    self._render_widget(self._header, header_rect, interactive)

    cy = header_rect.y + HEADER_HEIGHT / 2
    bx = header_rect.x + BACK_BTN_SIZE + 24
    self._restart_rect = rl.Rectangle(bx, cy - BUBBLE_SIZE / 2, BUBBLE_SIZE, BUBBLE_SIZE)
    self._power_rect = rl.Rectangle(bx + BUBBLE_SIZE + 18, cy - BUBBLE_SIZE / 2, BUBBLE_SIZE, BUBBLE_SIZE)
    self._offroad_rect = rl.Rectangle(bx + 2 * (BUBBLE_SIZE + 18), cy - BUBBLE_SIZE / 2, BUBBLE_SIZE, BUBBLE_SIZE)
    self._night_rect = rl.Rectangle(bx + 3 * (BUBBLE_SIZE + 18), cy - BUBBLE_SIZE / 2, BUBBLE_SIZE, BUBBLE_SIZE)
    self._silent_rect = rl.Rectangle(bx + 4 * (BUBBLE_SIZE + 18), cy - BUBBLE_SIZE / 2, BUBBLE_SIZE, BUBBLE_SIZE)
    mouse = rl.get_mouse_position()
    for r, icon in ((self._restart_rect, self._restart_icon), (self._power_rect, self._power_icon)):
      pressed = self.is_pressed and rl.check_collision_point_rec(mouse, r)
      rl.draw_circle(int(r.x + BUBBLE_SIZE / 2), int(cy), BUBBLE_SIZE / 2, BUBBLE_RED_PRESSED if pressed else BUBBLE_RED)
      rl.draw_texture(icon, int(r.x + (BUBBLE_SIZE - icon.width) / 2), int(cy - icon.height / 2), rl.WHITE)
    offroad_active = ui_state.params.get_bool("IQAlwaysOffroad")
    pressed = self.is_pressed and rl.check_collision_point_rec(mouse, self._offroad_rect)
    offroad_color = (BUBBLE_TEAL_PRESSED if pressed else BUBBLE_TEAL) if offroad_active else (BUBBLE_GREY_PRESSED if pressed else BUBBLE_GREY)
    rl.draw_circle(int(self._offroad_rect.x + BUBBLE_SIZE / 2), int(cy), BUBBLE_SIZE / 2, offroad_color)
    rl.draw_texture(self._offroad_icon,
                    int(self._offroad_rect.x + (BUBBLE_SIZE - self._offroad_icon.width) / 2),
                    int(cy - self._offroad_icon.height / 2), rl.WHITE)
    night_active = ui_state.params.get_bool("NightMode")
    pressed = self.is_pressed and rl.check_collision_point_rec(mouse, self._night_rect)
    night_color = (BUBBLE_TEAL_PRESSED if pressed else BUBBLE_TEAL) if night_active else (BUBBLE_GREY_PRESSED if pressed else BUBBLE_GREY)
    rl.draw_circle(int(self._night_rect.x + BUBBLE_SIZE / 2), int(cy), BUBBLE_SIZE / 2, night_color)
    rl.draw_texture(self._night_icon,
                    int(self._night_rect.x + (BUBBLE_SIZE - self._night_icon.width) / 2),
                    int(cy - self._night_icon.height / 2), rl.WHITE)

    silent_active = ui_state.params.get_bool("IQAlertSilence")
    pressed = self.is_pressed and rl.check_collision_point_rec(mouse, self._silent_rect)
    silent_color = (BUBBLE_RED_PRESSED if pressed else BUBBLE_RED) if silent_active else (BUBBLE_GREY_PRESSED if pressed else BUBBLE_GREY)
    silent_icon = self._bell_slash_icon if silent_active else self._bell_icon
    rl.draw_circle(int(self._silent_rect.x + BUBBLE_SIZE / 2), int(cy), BUBBLE_SIZE / 2, silent_color)
    rl.draw_texture(silent_icon,
                    int(self._silent_rect.x + (BUBBLE_SIZE - silent_icon.width) / 2),
                    int(cy - silent_icon.height / 2), rl.WHITE)

    self._dock_rect = rl.Rectangle(0, 0, 0, 0)
    if dock_status != DockStatus.HIDDEN:
      self._dock_rect = rl.Rectangle(bx + 5 * (BUBBLE_SIZE + 18), cy - BUBBLE_SIZE / 2, BUBBLE_SIZE, BUBBLE_SIZE)
      self._draw_dock_bubble(dock_status, dock_progress, cy, self.is_pressed and rl.check_collision_point_rec(mouse, self._dock_rect))

    font = gui_app.font(FontWeight.MEDIUM)
    title_font = gui_app.font(FontWeight.BOLD)
    ver_fs = 44
    title_size = measure_text_cached(title_font, title, 64)
    ver_size = measure_text_cached(font, self._version_text, ver_fs)
    title_x = header_rect.x + BACK_BTN_SIZE + 36 + title_offset
    version_left = title_x + title_size.x + 36
    version_right = header_rect.x + header_rect.width
    version_rect = rl.Rectangle(version_left, header_rect.y, max(0, version_right - version_left), HEADER_HEIGHT)
    if version_rect.width > 0:
      if ver_size.x <= version_rect.width:
        rl.draw_text_ex(font, self._version_text,
                        rl.Vector2(int(header_rect.x + header_rect.width - ver_size.x),
                                   int(header_rect.y + (HEADER_HEIGHT - ver_size.y) / 2)),
                        ver_fs, 0, rl.Color(185, 185, 190, 255))
      else:
        self._version_label.set_text(self._version_text)
        self._version_label.render(version_rect)

    rows = (len(self._pills) + COLUMNS - 1) // COLUMNS
    pill_w = (content_rect.width - PILL_GAP * (COLUMNS - 1)) / COLUMNS
    pill_h = max(PILL_MIN_HEIGHT, (content_rect.height - PILL_GAP * (rows - 1)) / rows)
    for i, pill in enumerate(self._pills):
      col = i % COLUMNS
      row = i // COLUMNS
      px = content_rect.x + col * (pill_w + PILL_GAP)
      py = content_rect.y + row * (pill_h + PILL_GAP)
      self._render_widget(pill, rl.Rectangle(px, py, pill_w, pill_h), interactive)

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if self._mode != "grid" or self._transition.active:
      return
    if rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._restart_rect):
      self._reboot_prompt()
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._power_rect):
      self._power_off_prompt()
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._offroad_rect):
      self._toggle_offroad_prompt()
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._night_rect):
      ui_state.params.put_bool("NightMode", not ui_state.params.get_bool("NightMode"))
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._silent_rect):
      ui_state.params.put_bool("IQAlertSilence", not ui_state.params.get_bool("IQAlertSilence"))
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._dock_rect):
      self._open_panel(PanelType.MODELS)

  def _draw_dock_bubble(self, status: DockStatus, progress: float, cy: float, pressed: bool):
    if status == DockStatus.READY:
      color = BUBBLE_TEAL_PRESSED if pressed else BUBBLE_TEAL
    elif status == DockStatus.FAULT:
      color = BUBBLE_RED_PRESSED if pressed else BUBBLE_RED
    else:
      color = BUBBLE_GREY_PRESSED if pressed else BUBBLE_GREY
    center = rl.Vector2(self._dock_rect.x + BUBBLE_SIZE / 2, cy)
    rl.draw_circle(int(center.x), int(center.y), BUBBLE_SIZE / 2, color)
    if status == DockStatus.SETUP and progress > 0.0:
      rl.draw_ring(center, BUBBLE_SIZE / 2 - 6, BUBBLE_SIZE / 2, -90.0, -90.0 + 360.0 * progress, 48, BUBBLE_TEAL)
    rl.draw_texture(self._dock_icon, int(center.x - self._dock_icon.width / 2), int(cy - self._dock_icon.height / 2), rl.WHITE)

  def _reboot_prompt(self):
    if ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("Disengage to Reboot")))
      return
    dialog = ConfirmDialog(tr("Are you sure you want to reboot?"), tr("Reboot"))
    gui_app.set_modal_overlay(dialog, callback=self._perform_reboot)

  def _perform_reboot(self, result: int):
    if not ui_state.engaged and result == DialogResult.CONFIRM:
      request_reboot(self._params)

  def _power_off_prompt(self):
    if ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("Disengage to Power Off")))
      return
    dialog = ConfirmDialog(tr("Are you sure you want to power off?"), tr("Power Off"))
    gui_app.set_modal_overlay(dialog, callback=self._perform_power_off)

  def _perform_power_off(self, result: int):
    if not ui_state.engaged and result == DialogResult.CONFIRM:
      request_shutdown(self._params)

  def _toggle_offroad_prompt(self):
    if ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("Disengage before forcing offroad")))
      return
    active = ui_state.params.get_bool("IQAlwaysOffroad")
    msg = tr("Leave forced-offroad mode now?") if active else tr("Switch the device into forced-offroad mode?")

    def _confirm(result: int):
      if result == DialogResult.CONFIRM and not ui_state.engaged:
        ui_state.params.put_bool("IQAlwaysOffroad", not active)

    gui_app.set_modal_overlay(ConfirmDialog(msg, tr("Confirm")), callback=_confirm)
