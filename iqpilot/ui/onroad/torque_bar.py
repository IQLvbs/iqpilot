# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import numpy as np
import raylib_nb as rl

from iqpilot.talos.ui.mici.onroad import blend_colors
from iqpilot.talos.ui.mici.onroad.torque_bar import TorqueBar as BaseTorqueBar, arc_bar_pts, TORQUE_ANGLE_SPAN, TORQUE_REST_HEIGHT
from iqpilot.talos.ui.ui_state import ui_state, UIStatus
from iqpilot.system.ui.lib.shader_polygon import draw_polygon, Gradient

TORQUE_REST_OFFSET = 16
TORQUE_DECIMALS = 3


def _ramp(magnitude: float, low: float, high: float) -> float:
  if magnitude <= 0.5:
    return float(low)
  if magnitude >= 1.0:
    return float(high)
  return (high - low) / 0.5 * (magnitude - 0.5) + low


class TorqueBar(BaseTorqueBar):
  def _render(self, rect: rl.Rectangle) -> None:
    active = self._demo or ui_state.status not in (UIStatus.DISENGAGED, UIStatus.LONG_ONLY)
    self._torque_line_alpha_filter.update(self._visible and active)
    torque = round(float(self._torque_filter.x), TORQUE_DECIMALS)
    visible_alpha = round(float(self._torque_line_alpha_filter.x), TORQUE_DECIMALS)
    shape = (torque, visible_alpha, ui_state.status, self._demo, rect.x, rect.y, rect.width, rect.height)
    if shape != getattr(self, "_shape", None):
      self._shape = shape
      self._drawn = self._build(rect, torque, visible_alpha)
    self._retain("bar", shape, lambda: self._draw_built(rect))

  def _draw_built(self, rect: rl.Rectangle) -> None:
    bg_pts, bg_color, sl_pts, gradient, dot = self._drawn
    draw_polygon(rect, bg_pts, color=bg_color)
    draw_polygon(rect, sl_pts, gradient=gradient)
    if dot is not None:
      rl.draw_circle(*dot)

  def _build(self, rect: rl.Rectangle, torque: float, visible_alpha: float):
    magnitude = abs(torque)
    torque_line_offset = _ramp(magnitude, TORQUE_REST_OFFSET * self._scale, (TORQUE_REST_OFFSET + 4) * self._scale)
    torque_line_height = _ramp(magnitude, TORQUE_REST_HEIGHT * self._scale, 56 * self._scale)

    torque_line_bg_alpha = _ramp(magnitude, 0.25, 0.5)
    torque_line_bg_color = rl.Color(255, 255, 255, int(255 * torque_line_bg_alpha * visible_alpha))
    if ui_state.status not in (UIStatus.ENGAGED, UIStatus.LAT_ONLY) and not self._demo:
      torque_line_bg_color = rl.Color(255, 255, 255, int(255 * 0.15 * visible_alpha))

    torque_line_radius = 1200 * self._scale
    top_angle = -90
    torque_bg_angle_span = visible_alpha * TORQUE_ANGLE_SPAN * 0.93
    torque_start_angle = top_angle - torque_bg_angle_span / 2
    torque_end_angle = top_angle + torque_bg_angle_span / 2
    mid_r = torque_line_radius + torque_line_height / 2

    cx = rect.x + rect.width / 2 + 8
    cy = rect.y + rect.height + torque_line_radius - torque_line_offset
    offset = np.array([cx, cy], dtype=np.float32)

    bg_pts = arc_bar_pts(
      mid_r, torque_line_height, torque_start_angle, torque_end_angle,
      cap_radius=7 * self._scale, max_points=384, cap_segs=16, px_per_seg=1.0,
    ) + offset

    a0s = top_angle
    a1s = a0s + torque_bg_angle_span / 2 * torque
    sl_pts = arc_bar_pts(mid_r, torque_line_height, a0s, a1s, cap_radius=7 * self._scale) + offset

    start_grad_pt = cx / rect.width
    if torque < 0:
      end_grad_pt = (cx * (1 - 0.65) + (min(bg_pts[:, 0]) * 0.65)) / rect.width
    else:
      end_grad_pt = (cx * (1 - 0.65) + (max(bg_pts[:, 0]) * 0.65)) / rect.width

    start_color = blend_colors(
      rl.Color(255, 255, 255, int(255 * 0.9 * visible_alpha)),
      rl.Color(255, 200, 0, int(255 * visible_alpha)),
      max(0, magnitude - 0.75) * 4,
    )
    end_color = blend_colors(
      rl.Color(255, 255, 255, int(255 * 0.9 * visible_alpha)),
      rl.Color(255, 115, 0, int(255 * visible_alpha)),
      max(0, magnitude - 0.75) * 4,
    )

    if ui_state.status not in (UIStatus.ENGAGED, UIStatus.LAT_ONLY) and not self._demo:
      start_color = end_color = rl.Color(255, 255, 255, int(255 * 0.35 * visible_alpha))

    gradient = Gradient(
      start=(start_grad_pt, 0),
      end=(end_grad_pt, 0),
      colors=[start_color, end_color],
      stops=[0.0, 1.0],
    )

    dot = None
    if magnitude < 0.5:
      dot_y = self._rect.y + self._rect.height - torque_line_offset - torque_line_height / 2
      dot = (int(cx), int(dot_y), 5 * self._scale, rl.Color(182, 182, 182, int(255 * 0.9 * visible_alpha)))
    return bg_pts, torque_line_bg_color, sl_pts, gradient, dot
