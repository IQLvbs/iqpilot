# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import colorsys
from dataclasses import dataclass, field
import numpy as np
import raylib_nb as rl

from iqpilot.system.ui.lib.shader_polygon import Gradient, draw_polygon
from iqpilot.ui.onroad.model_lines import model_line_points

BACKUP_PATH_COLORS = (
  rl.Color(170, 170, 170, 72),
  rl.Color(170, 170, 170, 56),
  rl.Color(170, 170, 170, 0),
)
BACKUP_PATH_WIDTH = 0.5


LEAD_RADAR_TO_CAMERA = 1.52
LEAD_LINE_WIDTH_AT_10M = 300.0


def interp(x: float, xp, fp) -> float:
  x = float(x)
  n = len(xp)
  if x != x:
    return x
  if x < float(xp[0]):
    return float(fp[0])
  if x >= float(xp[n - 1]):
    return float(fp[n - 1])
  j = 0
  while j + 1 < n and float(xp[j + 1]) <= x:
    j += 1
  x0, x1, y0, y1 = float(xp[j]), float(xp[j + 1]), float(fp[j]), float(fp[j + 1])
  if x0 == x:
    return y0
  slope = (y1 - y0) / (x1 - x0)
  value = slope * (x - x0) + y0
  if value != value:
    value = slope * (x - x1) + y1
    if value != value and y0 == y1:
      value = y0
  return value


def lead_line_width(distance: float, screen_width: float) -> float:
  width = LEAD_LINE_WIDTH_AT_10M * (10.0 / max(distance, 1.0)) ** 0.5
  return min(width / 2160, 0.32) * screen_width


@dataclass
class ModelPoints:
  raw_points: np.ndarray = field(default_factory=lambda: np.empty((0, 3), dtype=np.float32))
  projected_points: np.ndarray = field(default_factory=lambda: np.empty((0, 2), dtype=np.float32))
  glow_points: tuple = ()


@dataclass
class LeadVehicle:
  center: tuple[float, float] | None = None
  width: float = 0.0


class ModelRendererHelpers:
  def _set_render_preferences(self, preferences):
    changed = getattr(self, '_render_preferences', None) != preferences
    self._render_preferences = preferences
    self._camera_offset = preferences.camera_offset
    self._ambient_dots = preferences.ambient_tracks
    return changed

  def _update_raw_points(self, model):
    self._lane_line_probs, self._road_edge_stds = model_line_points(self._path, self._lane_lines, self._road_edges, model)
    self._acceleration_x = np.array(model.acceleration.x, dtype=np.float32)

  def _update_backup_raw_points(self, backup_path):
    self._backup_path.raw_points = np.column_stack((backup_path.x, backup_path.y, backup_path.z)).astype(np.float32).reshape(-1, 3)

  def _draw_backup_path(self, origin: tuple[float, float] = (0.0, 0.0)):
    alpha = self._backup_alpha.update(float(self._backup_path.raw_points.shape[0] > 0))
    if alpha < 0.01 or not self._backup_path.projected_points.size:
      return
    colors = [rl.Color(c.r, c.g, c.b, int(c.a * alpha)) for c in BACKUP_PATH_COLORS]
    gradient = Gradient(start=(0.0, 1.0), end=(0.0, 0.0), colors=colors, stops=[0.0, 0.5, 1.0])
    draw_polygon(self._rect, self._backup_path.projected_points + np.array(origin, dtype=np.float32), gradient=gradient)

  def _projected_leads(self, radar_state):
    points = self._path.raw_points
    for i, lead in enumerate((radar_state.leadOne, radar_state.leadTwo)):
      if not lead or not lead.status:
        continue
      distance = lead.dRel + LEAD_RADAR_TO_CAMERA
      height = interp(distance, points[:, 0], points[:, 2]) if len(points) else 0.0
      z = height + self._path_offset_z
      point = self._map_to_screen(distance, -lead.yRel, z)
      if point is not None:
        yield i, lead, distance, z, point

  @staticmethod
  def _get_path_length_idx(pos_x_array: np.ndarray, path_distance: float) -> int:
    if len(pos_x_array) == 0:
      return 0
    indices = np.flatnonzero(pos_x_array <= path_distance)
    return indices[-1] if indices.size else 0

  def _project_car_points(self, points: np.ndarray) -> np.ndarray:
    projected = self._car_space_transform @ points.T
    camera_translation = self._car_space_transform[:, 1:2] * self._camera_offset
    return projected + camera_translation

  def _car_point(self, in_x, in_y, in_z) -> list[float]:
    t = self._car_space_transform
    shift = t[:, 1] * self._camera_offset
    return [float(t[i, 0]) * in_x + float(t[i, 1]) * in_y + float(t[i, 2]) * in_z + float(shift[i]) for i in range(3)]

  def _map_to_screen(self, in_x, in_y, in_z):
    pt = self._car_point(in_x, in_y, in_z)

    if abs(pt[2]) < 1e-6:
      return None

    x, y = pt[0] / pt[2], pt[1] / pt[2]

    clip = self._clip_region
    if not (clip.x <= x <= clip.x + clip.width and clip.y <= y <= clip.y + clip.height):
      return None

    return (x, y)

  def _experimental_gradient_colors(self, path_points):
    max_len = min(len(path_points) // 2, len(self._acceleration_x))

    segment_colors = []
    gradient_stops = []

    i = 0
    while i < max_len:
      track_y = float(path_points[i][1])
      if track_y < self._rect.y or track_y > (self._rect.y + self._rect.height):
        i += 1
        continue

      lin_grad_point = 1 - (track_y - self._rect.y) / self._rect.height
      acceleration = float(self._acceleration_x[i])

      path_hue = max(0.0, min(60 + acceleration * 35, 120.0))

      saturation = min(abs(acceleration * 1.5), 1.0)
      lightness = interp(saturation, (0.0, 1.0), (0.95, 0.62))
      alpha = interp(lin_grad_point, (0.75 / 2.0, 0.75), (0.4, 0.0))

      color = self._hsla_to_color(path_hue / 360.0, saturation, lightness, alpha)

      gradient_stops.append(lin_grad_point)
      segment_colors.append(color)

      i += 1 + (1 if (i + 2) < max_len else 0)

    return segment_colors, gradient_stops

  @staticmethod
  def _hsla_to_color(h, s, l, a):
    rgb = colorsys.hls_to_rgb(h, l, s)
    return rl.Color(
      int(rgb[0] * 255),
      int(rgb[1] * 255),
      int(rgb[2] * 255),
      int(a * 255)
    )

  @staticmethod
  def _blend_colors(begin_colors, end_colors, t):
    if t >= 1.0:
      return end_colors
    if t <= 0.0:
      return begin_colors

    inv_t = 1.0 - t
    return [rl.Color(
      int(inv_t * start.r + t * end.r),
      int(inv_t * start.g + t * end.g),
      int(inv_t * start.b + t * end.b),
      int(inv_t * start.a + t * end.a)
    ) for start, end in zip(begin_colors, end_colors, strict=True)]
