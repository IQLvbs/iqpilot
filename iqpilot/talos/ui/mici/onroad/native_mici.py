# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import os

import raylib_nb as rl

from iqpilot.cereal import log
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.ui.lib.live_audio_badge import live_audio_label
from iqpilot.talos.ui.mici.onroad.model_renderer import frame_accent
from iqpilot.talos.ui.onroad.road_camera import WIDE_CAM, is_indigo_bundle
from iqpilot.talos.ui.ui_state import UIStatus, ui_state
from iqpilot.system.hardware import TICI
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.talos.ui.mici.onroad.alert_renderer import controls_failed

ENGLISH = ("MAX", "start the car to\nuse IQ.Pilot", "system booting")
FRAMES = [0, 0]
DRAWN: dict[str, int] = {}
STATUS = {UIStatus.DISENGAGED: 0, UIStatus.OVERRIDE: 1, UIStatus.ENGAGED: 2, UIStatus.LAT_ONLY: 3, UIStatus.LONG_ONLY: 4}
BADGE = {(True, False): "Remote audio: listening", (False, True): "Remote audio: talking", (True, True): "Remote audio: listening + talking"}


def _limit_mode() -> int:
  try:
    return int(ui_state.speed_limit_mode or 0)
  except (TypeError, ValueError):
    return 0


def _english() -> bool:
  return all(tr(t) == t for t in ENGLISH) and all(live_audio_label(*k) == v for k, v in BADGE.items())


class MiciHandoff:
  def __init__(self):
    self.view = None
    self._logged = None
    self._frame_on = False
    self._seeded = False
    if not hasattr(rl, "draw_native_ops") or gui_app.big_ui():
      return
    from iqpilot.talos.ui.onroad.native import view
    if not view.requested():
      return
    canvas = getattr(rl.Backend, "canvas", None)
    if canvas is None:
      return
    from iqpilot.talos.ui.onroad.native import mici_view
    self.view = mici_view.MiciView(gui_app.width, gui_app.height, canvas.rot)
    self.view.start(ui_state.sm, background=os.environ.get("IQ_NATIVE_ONROAD_SYNC") != "1")

  def _log(self, state: str, reason: str) -> None:
    if self._logged != state:
      self._logged = state
      cloudlog.warning(f"native mici view {state}: {reason}") if state != "ready" else cloudlog.info("native mici view ready")

  def active(self) -> bool:
    v = self.view
    if v is None:
      return False
    v.finish()
    if not v.ready:
      if v.state == "failed":
        self._log("failed", v.reason)
      return False
    self._log("ready", "")
    canvas = getattr(rl.Backend, "canvas", None)
    return (canvas is not None and canvas.rot == v.rot and gui_app.width == v.width and gui_app.height == v.height
            and not gui_app.big_ui() and _english())

  def begin(self, now: float, hud, rect) -> bool:
    on = self.active()
    if on:
      hud.set_rect(rect)
      hud._update_state()
      ui = (STATUS[ui_state.status], ui_state.started_frame, ui_state.started_time)
      on = self.view.begin(ui, ui_state.started, ui_state.is_metric, ui_state.remote_listening, ui_state.remote_talking,
                           hud._can_draw_top_icons, int(hud._bottom_display), now, TICI, _limit_mode(),
                           ui_state.panda_type == log.PandaState.PandaType.unknown, controls_failed())
    self._frame_on = on
    FRAMES[0 if on else 1] += 1
    return on

  @property
  def on(self) -> bool:
    return self._frame_on

  def draw_nav(self, nav, alpha: float, rect) -> None:
    if not self.view.set_nav(nav._value, nav._unit, nav._icon, alpha):
      cloudlog.error("native mici nav state rejected")
      return
    self.draw("nav", rect)

  def draw_model(self, road, rect) -> None:
    renderer = road._model_renderer
    prefs = ui_state.render_preferences
    if not self._seeded:
      seed = renderer._render_preferences
      self.view.seed_model(renderer._longitudinal_control, seed.camera_offset, seed.ambient_tracks)
      self._seeded = True
    accent = frame_accent()
    rgb = accent.r << 16 | accent.g << 8 | accent.b if accent is not None else 0
    self.view.set_full_view(is_indigo_bundle(ui_state.active_bundle))
    self.view.set_model(bool(road.frame), road.geometry_stream == WIDE_CAM, rgb, accent is not None, prefs.camera_offset, prefs.ambient_tracks)
    self.draw("model", rect)

  def draw_emac(self, source, rect) -> None:
    if not self.view.set_emac(source._label, source._state):
      cloudlog.error("native mici eMAC state rejected")
      return
    self.draw("emac", rect)

  def draw_bookmark(self, icon, rect) -> None:
    def draw():
      self.view.set_bookmark(*icon.native_state())
      self.draw("bookmark", rect)
    icon.input_only(rect, draw)

  def draw(self, segment: str, rect) -> None:
    out = self.view.emit(segment, rect)
    if out is None:
      cloudlog.error(f"native mici segment {segment} failed to emit")
      return
    if out[1]:
      DRAWN[segment] = DRAWN.get(segment, 0) + 1
      rl.draw_native_ops(out[0], out[1])
