import math

import numpy as np
import raylib_nb as rl
from iqpilot.cereal import car, custom
from dataclasses import dataclass
from iqpilot.common.filter_simple import FirstOrderFilter
from iqpilot.common.params import Params
from iqpilot.common.transformations.camera import DEVICE_CAMERAS
from iqpilot.talos.locationd.calibration_constants import HEIGHT_INIT
from iqpilot.talos.locationd.calibration_helpers import get_render_path_height
from iqpilot.talos.ui.onroad import geom_native
from iqpilot.talos.ui.ui_state import ui_state, UIStatus, log_param_from_bytes
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.system.ui.lib.shader_polygon import collect_polygons, draw_polygon, Gradient
from iqpilot.system.ui.widgets import Widget
from iqpilot.ui.onroad.model_renderer_helpers import (BACKUP_PATH_WIDTH, LeadVehicle, ModelPoints, ModelRendererHelpers, interp,
                                                      lead_line_width)

from iqpilot.ui.onroad.hud_overlays import ChevronMetrics

CLIP_MARGIN = 500
MIN_DRAW_DISTANCE = 10.0
STOP_POINT_MIN_PROBABILITY = 0.30
STOP_POINT_HALF_WIDTH = 1.0
STOP_POINT_MAX_OFFSET = 4.0
STOP_POINT_DEPTH = 0.45
STOP_POINT_COLOR = (255, 90, 60)
LEAD_LINE_ZOOM = 1.1
LEAD_LINE_MIN_WIDTH = 12.0
LEAD_LINE_CORE_HEIGHT = 4

_VT_LABEL = custom.IQVehicleTracks.Track.Label
VEHICLE_TRACK_LABELS = (_VT_LABEL.car, _VT_LABEL.motorcycle, _VT_LABEL.bus, _VT_LABEL.truck)
SIGN_TRACK_COLORS = {
  _VT_LABEL.stopSign: rl.Color(255, 60, 45, 200),
  _VT_LABEL.trafficLight: rl.Color(255, 190, 0, 200),
}

THROTTLE_COLORS = [
  rl.Color(13, 248, 122, 102),
  rl.Color(114, 255, 92, 89),
  rl.Color(114, 255, 92, 0),
]

NO_THROTTLE_COLORS = [
  rl.Color(242, 242, 242, 102),
  rl.Color(242, 242, 242, 89),
  rl.Color(242, 242, 242, 0),
]

LANE_ACTIVE_COLOR = rl.Color(0, 255, 245, 255)
LANE_LINE_COLORS = {
  UIStatus.DISENGAGED: rl.Color(0, 0, 0, 255),
  UIStatus.OVERRIDE: rl.Color(150, 150, 150, 255),
  UIStatus.LONG_ONLY: rl.Color(150, 150, 150, 255),
  UIStatus.LAT_ONLY: LANE_ACTIVE_COLOR,
  UIStatus.ENGAGED: LANE_ACTIVE_COLOR,
}

LEAD_LINE_LAYERS = {
  status: tuple((height, rl.Color(base.r, base.g, base.b, alpha))
                for height, alpha in (((4, 255),) if status in (UIStatus.DISENGAGED, UIStatus.OVERRIDE) else
                                      ((48, 8), (36, 15), (26, 28), (18, 48), (10, 100), (4, 255))))
  for status, base in LANE_LINE_COLORS.items()
}


@dataclass
class VisionDot:
  x: float
  y: float
  tx: float
  ty: float
  radius: float
  tradius: float
  alpha: float = 0.0
  talpha: float = 1.0
  rgb: tuple[int, int, int] | None = None


_VD_EASE = 0.4



_POINTS_HASHES: dict[int, tuple] = {}


def _points_hash(points) -> int:
  entry = _POINTS_HASHES.get(id(points))
  if entry is not None and entry[0] is points:
    return entry[1]
  value = hash(np.ascontiguousarray(points, dtype=np.float32).tobytes())
  if len(_POINTS_HASHES) > 64:
    _POINTS_HASHES.clear()
  _POINTS_HASHES[id(points)] = (points, value)
  return value


def _polygon_key(points, color, gradient) -> tuple:
  c = (color.r, color.g, color.b, color.a) if color is not None else None
  g = None
  if gradient is not None:
    g = (tuple(gradient.start), tuple(gradient.end), tuple(gradient.stops), tuple((x.r, x.g, x.b, x.a) for x in gradient.colors))
  return _points_hash(points), c, g

_NO_POLYGON = np.empty((0, 2), dtype=np.float32)

class ModelRenderer(ModelRendererHelpers, Widget):
  _clip_key = None
  _height_frame = -1

  def __init__(self):
    Widget.__init__(self)
    self.chevron_metrics = ChevronMetrics()
    self._lead_orb = gui_app.texture("icons/lead_orb.png", 256, 256)
    self._longitudinal_control = False
    self._experimental_mode = False
    self._blend_filter = FirstOrderFilter(1.0, 0.25, 1 / gui_app.target_fps)
    self._road_overlay = None
    self._lane_line_probs = np.zeros(4, dtype=np.float32)
    self._road_edge_stds = np.zeros(2, dtype=np.float32)
    self._lead_vehicles = [LeadVehicle(), LeadVehicle()]
    self._vision_dots: list[VisionDot] = []
    self._vt_frame = -1
    self._frame_transform: np.ndarray | None = None
    self._frame_transform_wide = False
    self._lead_glow = 1.0
    self._path_offset_z = HEIGHT_INIT[0]
    self._set_render_preferences(ui_state.render_preferences)
    self._path = ModelPoints()
    self._lane_lines = [ModelPoints() for _ in range(4)]
    self._road_edges = [ModelPoints() for _ in range(2)]
    self._backup_path = ModelPoints()
    self._backup_alpha = FirstOrderFilter(0.0, 0.25, 1 / gui_app.target_fps)
    self._acceleration_x = np.empty((0,), dtype=np.float32)

    self._car_space_transform = np.zeros((3, 3), dtype=np.float32)
    self._transform_dirty = True
    self._clip_region = None
    self._clip_key = None
    self._height_frame = -1

    self._exp_gradient = Gradient(
      start=(0.0, 1.0),
      end=(0.0, 0.0),
      colors=[],
      stops=[],
    )

    if (cp := log_param_from_bytes(Params(), "CarParams", car.CarParams)) is not None:
      self._longitudinal_control = cp.openpilotLongitudinalControl

  def set_transform(self, transform: np.ndarray):
    self._car_space_transform = transform.astype(np.float32)
    self._transform_dirty = True

  def set_frame_transform(self, transform: np.ndarray, is_wide: bool):
    self._frame_transform = transform.astype(np.float32)
    self._frame_transform_wide = is_wide

  def _render(self, rect: rl.Rectangle):
    sm = ui_state.sm

    if (sm.recv_frame["extrinsicsCalibration"] < ui_state.started_frame or
        sm.recv_frame["modelV2"] < ui_state.started_frame):
      self._hide_road_overlay("stale")
      return

    clip_key = (rect.x, rect.y, rect.width, rect.height)
    if clip_key != self._clip_key:
      self._clip_key = clip_key
      self._clip_region = rl.Rectangle(
        rect.x - CLIP_MARGIN, rect.y - CLIP_MARGIN, rect.width + 2 * CLIP_MARGIN, rect.height + 2 * CLIP_MARGIN
      )

    self._experimental_mode = sm['talosState'].experimentalMode

    calib_frame = sm.recv_frame['extrinsicsCalibration']
    if calib_frame != self._height_frame:
      self._height_frame = calib_frame
      self._path_offset_z = get_render_path_height(sm['extrinsicsCalibration'])

    if sm.updated['carParams']:
      self._longitudinal_control = sm['carParams'].openpilotLongitudinalControl

    model = sm['modelV2']
    radar_state = sm['radarState'] if sm.valid['radarState'] else None
    lead_one = radar_state.leadOne if radar_state else None
    render_lead_indicator = radar_state is not None

    preferences_changed = self._set_render_preferences(ui_state.render_preferences)
    model_updated = sm.updated['modelV2'] or preferences_changed
    geometry_updated = model_updated or self._transform_dirty
    if geometry_updated or sm.updated['radarState']:
      if model_updated:
        self._update_raw_points(model)
        self._update_backup_raw_points(sm['iqDriveModelData'].backupPath)

      path_x_array = self._path.raw_points[:, 0]
      if path_x_array.size == 0:
        self._hide_road_overlay("empty_path")
        return

      if geometry_updated:
        self._update_model(lead_one, path_x_array)
        self._update_backup_path()
      if render_lead_indicator:
        self._update_leads(radar_state)
      self._transform_dirty = False

    plane = getattr(rl, "road_overlay", lambda: None)()
    if plane is not None:
      self._draw_road_overlay(plane, sm)
    else:
      self._draw_lane_lines()
      self._draw_backup_path()
      self._draw_path(sm)
    self._draw_stop_point(model)

    if self._ambient_dots:
      self._update_vision_dots(sm)
      self._draw_vision_dots()

    if render_lead_indicator and radar_state:
      self._draw_lead_indicator()
      self.chevron_metrics.draw_lead_status(sm, radar_state, self._rect, self._lead_vehicles)

  def _draw_road_overlay(self, plane, sm):
    polys: list = []
    collect_polygons(polys)
    try:
      self._draw_lane_lines()
      self._draw_backup_path()
      self._draw_path(sm)
    finally:
      collect_polygons(None)
    clip = (self._rect.x, self._rect.y, self._rect.width, self._rect.height)
    key = (clip, *(_polygon_key(points, color, gradient) for points, _, _, color, gradient in polys))
    if self._road_overlay is None:
      from iqpilot.talos.ui.onroad.road_overlay import RoadOverlay
      self._road_overlay = RoadOverlay(plane)
    if key == self._road_overlay.key:
      return
    args = [rl.strip_args(strip, len(strip), plane.canvas, rect, color, gradient) for _, strip, rect, color, gradient in polys]
    self._road_overlay.update(key, [a for a in args if a is not None], clip)

  def _hide_road_overlay(self, reason: str = ""):
    if self._road_overlay is not None:
      stats = getattr(self._road_overlay._plane, "stats", None)
      if stats is not None:
        stats["hide_" + reason] = stats.get("hide_" + reason, 0) + 1
      self._road_overlay.hide()

  def _update_vision_dots(self, sm):
    hidden = (self._frame_transform is None or
              not sm.alive['iqVehicleTracks'] or not sm.valid['iqVehicleTracks'])
    if not hidden:
      vt = sm['iqVehicleTracks']
      hidden = bool(vt.wide) != self._frame_transform_wide or vt.frameWidth == 0 or vt.frameHeight == 0

    if hidden:
      for d in self._vision_dots:
        d.talpha = 0.0
    elif vt.frameId != self._vt_frame:
      self._vt_frame = vt.frameId
      self._retarget_vision_dots(vt)

    for d in self._vision_dots:
      d.x += (d.tx - d.x) * _VD_EASE
      d.y += (d.ty - d.y) * _VD_EASE
      d.radius += (d.tradius - d.radius) * _VD_EASE
      d.alpha += (d.talpha - d.alpha) * _VD_EASE
    self._vision_dots = [d for d in self._vision_dots if d.alpha > 0.02 or d.talpha > 0.0]

  def _retarget_vision_dots(self, vt):
    fw, fh = vt.frameWidth, vt.frameHeight
    m00, m02, m11, m12 = (float(v) for v in self._frame_transform[(0, 0, 1, 1), (0, 2, 1, 2)])
    occupied = [d.center for d in self._lead_vehicles if d.center is not None]

    targets = []
    for t in vt.tracks:
      is_vehicle = t.label in VEHICLE_TRACK_LABELS
      sign_color = SIGN_TRACK_COLORS.get(getattr(t.label, "raw", t.label))
      if not is_vehicle and sign_color is None:
        continue
      cx_f = (t.x1 + t.x2) / 2.0 * fw
      cy_f = (t.y1 + t.y2) / 2.0 * fh
      x = m00 * cx_f + m02
      y = m11 * cy_f + m12
      if not (self._rect.x <= x <= self._rect.x + self._rect.width and
              self._rect.y <= y <= self._rect.y + self._rect.height):
        continue
      box_h = (t.y2 - t.y1) * fh * m11
      radius = float(np.clip(box_h * 0.35, 14.0, 40.0))
      if sign_color is not None:
        targets.append((x, y, min(radius, 22.0), (sign_color.r, sign_color.g, sign_color.b)))
      elif not any((x - ox) ** 2 + (y - oy) ** 2 < (radius * 2.2) ** 2 for ox, oy in occupied):
        targets.append((x, y, radius, None))

    dots = self._vision_dots
    used = [False] * len(dots)
    for tx, ty, tr, rgb in targets:
      best, best_d2 = -1, 1e18
      for i, d in enumerate(dots):
        if used[i] or (d.rgb is None) != (rgb is None):
          continue
        d2 = (d.x - tx) ** 2 + (d.y - ty) ** 2
        if d2 < best_d2:
          best, best_d2 = i, d2
      if best >= 0 and best_d2 <= (max(tr, dots[best].radius) * 3.0) ** 2:
        d = dots[best]
        used[best] = True
        d.tx, d.ty, d.tradius, d.talpha, d.rgb = tx, ty, tr, 1.0, rgb
      else:
        dots.append(VisionDot(x=tx, y=ty, tx=tx, ty=ty, radius=tr, tradius=tr, alpha=0.0, talpha=1.0, rgb=rgb))
        used.append(True)

    for i, d in enumerate(dots):
      if not used[i]:
        d.talpha = 0.0

  def _update_model(self, lead, path_x_array):
    max_distance = max(float(path_x_array[-1]), MIN_DRAW_DISTANCE)
    max_idx = self._get_path_length_idx(self._lane_lines[0].raw_points[:, 0], max_distance)

    for i, lane_line in enumerate(self._lane_lines):
      lane_line.projected_points = self._map_line_to_polygon(
        lane_line.raw_points, (0.16 if i in (1, 2) else 0.12) * self._lane_line_probs[i], 0.0, max_idx, max_distance
      )
      points = lane_line.projected_points
      half = len(points) // 2
      lane_line.glow_points = ()
      if half and len(points) == 2 * half:
        center = (points[:half] + points[half:][::-1]) * 0.5
        center = np.concatenate((center, center[::-1]))
        lane_line.glow_points = tuple(center + (points - center) * scale for scale in (2.2, 1.5))

    for road_edge in self._road_edges:
      road_edge.projected_points = self._map_line_to_polygon(road_edge.raw_points, 0.025, 0.0, max_idx, max_distance)

    if lead and lead.status:
      lead_d = lead.dRel * 2.0
      max_distance = np.clip(lead_d - min(lead_d * 0.35, 10.0), 0.0, max_distance)

    max_idx = self._get_path_length_idx(path_x_array, max_distance)
    self._path.projected_points = self._map_line_to_polygon(
      self._path.raw_points, 0.9, self._path_offset_z, max_idx, max_distance, allow_invert=False
    )

    self._update_experimental_gradient()

  def _update_backup_path(self):
    backup_x = self._backup_path.raw_points[:, 0]
    if backup_x.size == 0:
      return
    max_distance = max(float(backup_x[-1]), MIN_DRAW_DISTANCE)
    self._backup_path.projected_points = self._map_line_to_polygon(
      self._backup_path.raw_points, BACKUP_PATH_WIDTH, self._path_offset_z,
      self._get_path_length_idx(backup_x, max_distance), max_distance, allow_invert=False
    )

  def _update_experimental_gradient(self):
    if not self._experimental_mode:
      return
    colors, stops = self._experimental_gradient_colors(self._path.projected_points)
    self._exp_gradient = Gradient(start=(0.0, 1.0), end=(0.0, 0.0), colors=colors, stops=stops)

  def _lead_line_scale(self) -> float:
    if self._frame_transform is None:
      return 1.0
    scale = float(self._frame_transform[0, 0]) / LEAD_LINE_ZOOM
    if self._frame_transform_wide:
      sm = ui_state.sm
      key = ("tici", "ar0231")
      if sm.seen['deviceState'] and sm.seen['roadCameraState']:
        key = (str(sm['deviceState'].deviceType), str(sm['roadCameraState'].sensor))
      camera = DEVICE_CAMERAS.get(key, DEVICE_CAMERAS["tici", "ar0231"])
      scale *= camera.ecam.focal_length / camera.fcam.focal_length
    return 1.0 if abs(scale - 1.0) < 1e-6 else scale

  def _update_leads(self, radar_state):
    self._lead_vehicles = [LeadVehicle(), LeadVehicle()]
    rect = self._rect
    scale = self._lead_line_scale()
    self._lead_glow = min(math.sqrt(scale), 1.0)
    for i, lead, _, _, point in self._projected_leads(radar_state):
      width = lead_line_width(lead.dRel, rect.width)
      if scale != 1.0:
        width = max(width * scale, LEAD_LINE_MIN_WIDTH)
      x = max(rect.x + width / 2, min(point[0], rect.x + rect.width - width / 2))
      y = max(rect.y + 24, min(point[1], rect.y + rect.height - 24))
      self._lead_vehicles[i] = LeadVehicle(center=(float(x), float(y)), width=width)

  def _get_lane_line_color(self, probability: float, ego_lane: bool = True) -> rl.Color:
    status = ui_state.status if ego_lane or ui_state.status == UIStatus.DISENGAGED else UIStatus.OVERRIDE
    base = LANE_LINE_COLORS.get(status, LANE_LINE_COLORS[UIStatus.DISENGAGED])
    return rl.Color(base.r, base.g, base.b, int(max(0.0, min(probability, 0.7)) * 255))

  def _draw_lane_lines(self):
    for i, lane_line in enumerate(self._lane_lines):
      if lane_line.projected_points.size == 0:
        continue

      ego_lane = i in (1, 2)
      color = self._get_lane_line_color(float(self._lane_line_probs[i]), ego_lane)
      if ego_lane and ui_state.status != UIStatus.DISENGAGED:
        for points, opacity in zip(lane_line.glow_points, (0.10, 0.18), strict=False):
          draw_polygon(self._rect, points, rl.Color(color.r, color.g, color.b, int(color.a * opacity)))
      draw_polygon(self._rect, lane_line.projected_points, color)

    for i, road_edge in enumerate(self._road_edges):
      if road_edge.projected_points.size == 0:
        continue

      draw_polygon(self._rect, road_edge.projected_points,
                   self._get_lane_line_color(float(1.0 - self._road_edge_stds[i]), ego_lane=False))

  def _draw_path(self, sm):
    if not self._path.projected_points.size:
      return

    allow_throttle = sm['longitudinalPlan'].allowThrottle or not self._longitudinal_control
    self._blend_filter.update(int(allow_throttle))


    if self._experimental_mode:
      if len(self._exp_gradient.colors) > 1:
        draw_polygon(self._rect, self._path.projected_points, gradient=self._exp_gradient)
      else:
        draw_polygon(self._rect, self._path.projected_points, rl.Color(255, 255, 255, 30))
    else:
      blend_factor = round(self._blend_filter.x * 100) / 100
      blended_colors = self._blend_colors(NO_THROTTLE_COLORS, THROTTLE_COLORS, blend_factor)
      gradient = Gradient(
        start=(0.0, 1.0),
        end=(0.0, 0.0),
        colors=blended_colors,
        stops=[0.0, 0.5, 1.0],
      )
      draw_polygon(self._rect, self._path.projected_points, gradient=gradient)

  _VD_GLOW = ((1.0, 26), (0.72, 38), (0.48, 54), (0.26, 78))

  def _draw_vision_dots(self):
    for dot in self._vision_dots:
      a = dot.alpha
      if a <= 0.02:
        continue
      x, y = int(dot.x), int(dot.y)
      cr, cg, cb = (40, 210, 200) if dot.rgb is None else dot.rgb
      for frac, base in self._VD_GLOW:
        rl.draw_circle(x, y, dot.radius * frac, rl.Color(cr, cg, cb, int(base * a)))

  def _draw_stop_point(self, model):
    stop_point = getattr(model, 'stopPoint', None)
    if stop_point is None or not stop_point.valid or stop_point.probability < STOP_POINT_MIN_PROBABILITY:
      return

    points = self._path.raw_points
    if points.shape[0] < 2:
      return

    distance = float(stop_point.distance)
    if not 0.0 < distance <= float(points[-1, 0]):
      return

    forward = points[:, 0]
    if np.all(np.diff(forward) > 0):
      centre_y = interp(distance, forward, points[:, 1])
      centre_z = interp(distance, forward, points[:, 2])
    else:
      centre_y, centre_z = 0.0, float(points[0, 2])
    centre_y = float(np.clip(centre_y, -STOP_POINT_MAX_OFFSET, STOP_POINT_MAX_OFFSET))
    centre_z += self._path_offset_z
    near, far = distance, distance + STOP_POINT_DEPTH
    corners = [self._map_to_screen(x, centre_y + offset, centre_z)
               for x, offset in ((near, -STOP_POINT_HALF_WIDTH), (far, -STOP_POINT_HALF_WIDTH),
                                 (far, STOP_POINT_HALF_WIDTH), (near, STOP_POINT_HALF_WIDTH))]
    if any(corner is None for corner in corners):
      return

    alpha = int(np.clip(stop_point.probability, 0.0, 1.0) * 200)
    draw_polygon(self._rect, np.array(corners, dtype=np.float32), rl.Color(*STOP_POINT_COLOR, alpha))

  def _draw_lead_indicator(self):
    layers = LEAD_LINE_LAYERS.get(ui_state.status, LEAD_LINE_LAYERS[UIStatus.DISENGAGED])
    for lead in self._lead_vehicles:
      if lead.center is None:
        continue
      cx, cy = lead.center
      for height, color in layers:
        if self._lead_glow != 1.0:
          height = max(height * self._lead_glow, LEAD_LINE_CORE_HEIGHT)
        rl.draw_rectangle_rounded(rl.Rectangle(cx - lead.width / 2, cy - height / 2, lead.width, height),
                                   1.0, 8, color)

  def _map_line_to_polygon(self, line, y_off, z_off, max_idx, max_distance, allow_invert=True):
    if geom_native.available():
      return geom_native.map_line_to_polygon(
        line, y_off, z_off, max_idx, max_distance, self._car_space_transform, self._camera_offset,
        self._clip_region, allow_invert)
    return self._map_line_to_polygon_numpy(line, y_off, z_off, max_idx, max_distance, allow_invert)

  def _map_line_to_polygon_numpy(self, line: np.ndarray, y_off: float, z_off: float, max_idx: int, max_distance: float, allow_invert: bool = True) -> np.ndarray:
    if line.shape[0] == 0:
      return _NO_POLYGON

    points = line[:max_idx + 1]

    if 0 < max_idx < line.shape[0] - 1:
      p0 = line[max_idx]
      p1 = line[max_idx + 1]
      x0, x1 = float(p0[0]), float(p1[0])
      if x0 <= max_distance <= x1:
        t = (max_distance - x0) / (x1 - x0) if x1 > x0 else 0.0
        end = np.array([[max_distance, p0[1] + t * (p1[1] - p0[1]), p0[2] + t * (p1[2] - p0[2])]], dtype=points.dtype)
        points = np.concatenate((points, end), axis=0)

    points = points[points[:, 0] >= 0.5]
    if points.shape[0] == 0:
      return _NO_POLYGON

    transform = self._car_space_transform
    side = transform[:, 1]
    centre = points @ transform.T + (side * self._camera_offset + transform[:, 2] * z_off)
    shift = side * y_off
    left = centre - shift
    right = centre + shift
    left_depth = left[:, 2]
    right_depth = right[:, 2]

    with np.errstate(divide="ignore", invalid="ignore"):
      left_screen = left[:, :2] / left_depth[:, None]
      right_screen = right[:, :2] / right_depth[:, None]

    clip = self._clip_region
    low = (clip.x, clip.y)
    high = (clip.x + clip.width, clip.y + clip.height)
    keep = ((np.abs(left_depth) >= 1e-6) & (np.abs(right_depth) >= 1e-6) &
            ((left_screen >= low) & (left_screen <= high) & (right_screen >= low) & (right_screen <= high)).all(axis=1))
    if not keep.any():
      return _NO_POLYGON

    left_screen = left_screen[keep]
    right_screen = right_screen[keep]

    if not allow_invert and left_screen.shape[0] > 1:
      y = left_screen[:, 1]
      rising = y == np.minimum.accumulate(y)
      left_screen = left_screen[rising]
      right_screen = right_screen[rising]

    return np.concatenate((left_screen, right_screen[::-1])).astype(np.float32)
