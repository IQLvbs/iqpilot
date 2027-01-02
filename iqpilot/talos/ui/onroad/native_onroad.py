# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import os
import time

import raylib_nb as rl

from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.ui.ui_state import UIStatus, ui_state
from iqpilot.system.hardware import TICI
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.system.ui.lib.multilang import multilang
from iqpilot.ui.onroad.soft_warning import SOFT_WARNING_EVENTS
from iqpilot.talos.ui.onroad.alert_renderer import controls_failed

FRAMES = [0, 0]
STATUS = {UIStatus.DISENGAGED: 0, UIStatus.OVERRIDE: 1, UIStatus.ENGAGED: 2, UIStatus.LAT_ONLY: 3, UIStatus.LONG_ONLY: 4}
LFG_OVERRIDE: dict | None = None
NAV_OVERRIDE = None


class NativeHandoff:
  def __init__(self):
    self.view = None
    self._logged = None
    self._frame_on = False
    self._transforms = None
    self._sent_transforms = None
    self._long_sent = False
    self._env_counter = 0
    self._env_mode = 0
    if not hasattr(rl, "draw_native_ops") or not gui_app.big_ui():
      return
    from iqpilot.talos.ui.onroad.native import view
    if not view.requested():
      return
    canvas = getattr(rl.Backend, "canvas", None)
    if canvas is None:
      return
    lfg = dict(LFG_OVERRIDE) if LFG_OVERRIDE is not None else {"params_dir": ui_state.params.get_param_path()}
    self.view = view.NativeOnroad(gui_app.width, gui_app.height, canvas.rot, lfg, NAV_OVERRIDE if NAV_OVERRIDE is not None else _nav_host)
    self.view.start(ui_state.sm, background=os.environ.get("IQ_NATIVE_ONROAD_SYNC") != "1")

  def _log(self, state: str, reason: str) -> None:
    if self._logged != state:
      self._logged = state
      cloudlog.warning(f"native onroad view {state}: {reason}") if state != "ready" else cloudlog.info(f"native onroad view ready, LFG: {reason}")

  def active(self) -> bool:
    v = self.view
    if v is None:
      return False
    v.finish()
    if not v.ready:
      if v.state == "failed":
        self._log("failed", v.reason)
      return False
    self._log("ready", f"{v.lfg_reason or 'native'}, nav: {v.nav_reason or 'native'}")
    canvas = getattr(rl.Backend, "canvas", None)
    return (canvas is not None and canvas.rot == v.rot and gui_app.width == v.width and gui_app.height == v.height
            and gui_app.big_ui() and v.set_language(multilang.language))

  def begin(self, now: float, exp_pressed: bool = False) -> bool:
    ui = (STATUS[ui_state.status], ui_state.started_frame, ui_state.started_time)
    on = self.active()
    if on:
      self.view.set_widgets(ui_state.has_longitudinal_control, exp_pressed, bool(ui_state.developer_ui), ui_state.road_name_toggle,
                            ui_state.remote_listening, ui_state.remote_talking, SOFT_WARNING_EVENTS)
    if on:
      prefs = ui_state.render_preferences
      self.view.set_model_prefs(prefs.camera_offset, prefs.ambient_tracks, ui_state.chevron_metrics, self._env_mode)
      if self._transforms is not None and self._sent_transforms is not self._transforms:
        self.view.set_transforms(*self._transforms)
        self._sent_transforms = self._transforms
    self._frame_on = on and self.view.begin(ui_state.started, ui_state.is_metric, ui_state.turn_signals, ui_state.torque_bar,
                                                       TICI, now, ui, controls_failed())
    FRAMES[0 if self._frame_on else 1] += 1
    return self._frame_on

  @property
  def on(self) -> bool:
    return self._frame_on

  def draw(self, segment: str, rect) -> None:
    if not self.view.draw(rl, segment, rect):
      cloudlog.error(f"native onroad segment {segment} failed to emit")

  @property
  def lfg(self) -> bool:
    return self._frame_on and self.view.lfg_state() != 0

  def draw_lfg(self, rect) -> None:
    if not self.view.draw_lfg(rl, rect, ui_state.active_bundle, time.monotonic(), time.monotonic_ns()):
      cloudlog.error("native onroad segment lfg failed to emit")

  def set_transforms(self, overlay, video, wide: bool) -> None:
    self._transforms = (overlay, video, wide)

  def draw_model(self, renderer, rect) -> None:
    if not self._long_sent:
      self.view.set_long_control(renderer._longitudinal_control)
      self._long_sent = True
    if not self.view.draw_model(rl, rect):
      cloudlog.error("native onroad segment model failed to emit")

  def draw_env(self, rect) -> None:
    if self._env_counter % 30 == 0:
      self._env_mode = int(ui_state.params.get("EnvironmentView", return_default=True) or 0) if ui_state.active_bundle else 0
      self.view.set_model_prefs(ui_state.render_preferences.camera_offset, ui_state.render_preferences.ambient_tracks,
                                ui_state.chevron_metrics, self._env_mode)
    self._env_counter += 1
    self.draw("env", rect)

  def draw_emac(self, widget, rect) -> None:
    self.view.set_emac(widget._label, widget._state, rl.get_time())
    self.draw("emac", rect)

  def set_maps_visible(self, visible: bool) -> None:
    self.view.set_maps_visible(visible)

  @property
  def nav(self) -> bool:
    return self._frame_on and self.view.nav_on

  def maps_visible(self) -> bool:
    return self.view.maps_visible()

  def draw_nav(self, rect) -> None:
    self.draw("nav", rect)

  def release_nav(self) -> None:
    if self.view is not None and self.view.ready:
      self.view.release_nav()


def _nav_host():
  from iqpilot.talos.ui.onroad.native.nav_host import NavHost
  return NavHost(ui_state.params, big_ui=gui_app.big_ui())
