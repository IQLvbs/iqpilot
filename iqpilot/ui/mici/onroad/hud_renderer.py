"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import raylib_nb as rl

from iqpilot.talos.ui.mici.onroad.hud_renderer import HudRenderer
from iqpilot.ui.onroad.emac_status import EmacSourceIndicator
from iqpilot.ui.mici.onroad.speed_limit_sign import MiciSpeedLimitSign

class IQMiciHudRenderer(HudRenderer):
  def __init__(self):
    super().__init__()
    self._emac_source = EmacSourceIndicator()
    self._speed_limit_sign = MiciSpeedLimitSign()

  def _update_state(self) -> None:
    super()._update_state()
    self._emac_source.update()
    self._speed_limit_sign.update()

  def _render(self, rect: rl.Rectangle) -> None:
    super()._render(rect)
    self._emac_source.render(rect)
    self._speed_limit_sign.render(rect)

  def render_native(self, rect: rl.Rectangle, native) -> None:
    super().render_native(rect, native)
    native.draw_emac(self._emac_source, rect)
    native.draw("limit", rect)
