import math

import numpy as np

from iqpilot.cereal.visionipc import VisionStreamType
from iqpilot.common.superuser_claim import is_indigo_row
from iqpilot.common.transformations.camera import DEVICE_CAMERAS, DeviceCameraConfig, view_frame_from_device_frame
from iqpilot.common.utils import IndigoCamera
from iqpilot.talos.locationd.calibration_helpers import get_calibrated_rpy

ROAD_CAM = VisionStreamType.VISION_STREAM_ROAD
WIDE_CAM = VisionStreamType.VISION_STREAM_WIDE_ROAD
WIDE_CAM_MAX_SPEED = 5.0
ROAD_CAM_MIN_SPEED = 10.0
FULL_VIEW_MARGIN = 5.0

DEFAULT_DEVICE_CAMERA = DEVICE_CAMERAS["tici", "ar0231"]
VIEW_FROM_DEVICE = view_frame_from_device_frame.tolist()


def mat3_mul(a, b):
  return [[a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] for j in range(3)] for i in range(3)]


def _cos(x: float) -> float:
  return math.cos(x) if math.isfinite(x) else math.nan


def _sin(x: float) -> float:
  return math.sin(x) if math.isfinite(x) else math.nan


def rot_from_euler(rpy):
  roll, pitch, yaw = (float(v) for v in rpy)
  cx, sx = _cos(roll), _sin(roll)
  cy, sy = _cos(pitch), _sin(pitch)
  cz, sz = _cos(yaw), _sin(yaw)
  rx = [[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]]
  ry = [[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]]
  rz = [[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]]
  return mat3_mul(mat3_mul(rz, ry), rx)


def is_indigo_bundle(active_bundle) -> bool:
  return bool(active_bundle) and is_indigo_row(active_bundle)


def full_view_zoom(intrinsics, width: float, height: float) -> float:
  return max((width + 2 * FULL_VIEW_MARGIN) / (2 * intrinsics[0, 2]), (height + 2 * FULL_VIEW_MARGIN) / (2 * intrinsics[1, 2]))


def road_camera_stream(sm, available: list[VisionStreamType], current: VisionStreamType, indigo: IndigoCamera | None = None) -> VisionStreamType:
  if indigo is not None:
    wide = indigo.wide(sm['carState'].vEgo)
    return WIDE_CAM if wide and WIDE_CAM in available else ROAD_CAM
  if not sm['talosState'].experimentalMode or WIDE_CAM not in available:
    return ROAD_CAM
  speed = sm['carState'].vEgo
  if speed < WIDE_CAM_MAX_SPEED:
    return WIDE_CAM
  if speed > ROAD_CAM_MIN_SPEED:
    return ROAD_CAM
  return current


class RoadCamera:
  def __init__(self):
    self.device: DeviceCameraConfig | None = None
    self.calibration_frame = -1
    self.road_calibration = VIEW_FROM_DEVICE
    self.wide_calibration = VIEW_FROM_DEVICE
    self.indigo = IndigoCamera()

  def indigo_latch(self, active: bool) -> IndigoCamera | None:
    if active:
      return self.indigo
    self.indigo.reset()
    return None

  def update(self, sm) -> None:
    if self.device is None and sm.seen['roadCameraState'] and sm.seen['deviceState']:
      self.device = DEVICE_CAMERAS[str(sm['deviceState'].deviceType), str(sm['roadCameraState'].sensor)]

    if not sm.seen['extrinsicsCalibration'] or self.calibration_frame == sm.recv_frame['extrinsicsCalibration']:
      return
    self.calibration_frame = sm.recv_frame['extrinsicsCalibration']
    calibration = sm['extrinsicsCalibration']
    rpy = get_calibrated_rpy(calibration)
    if rpy is not None:
      rotation = rot_from_euler(rpy)
      self.road_calibration = mat3_mul(VIEW_FROM_DEVICE, rotation)
      wide = getattr(calibration, 'wideFromDeviceEuler', ())
      if len(wide) == 3:
        self.wide_calibration = mat3_mul(mat3_mul(VIEW_FROM_DEVICE, rot_from_euler(wide)), rotation)

  def full_view_zoom(self, width: float, height: float, wide: bool = True) -> float:
    device = self.device or DEFAULT_DEVICE_CAMERA
    return full_view_zoom((device.ecam if wide else device.fcam).intrinsics, width, height)

  def transforms(self, wide: bool, zoom: float, width: float, height: float, *, x=0.0, y=0.0, camera_y_offset=0.0):
    device = self.device or DEFAULT_DEVICE_CAMERA
    intrinsic = (device.ecam.intrinsics if wide else device.fcam.intrinsics).tolist()
    calibration = mat3_mul(intrinsic, self.wide_calibration if wide else self.road_calibration)
    vanishing = [row[0] * 1000.0 + row[1] * 0.0 + row[2] * 0.0 for row in calibration]
    cx, cy = intrinsic[0][2], intrinsic[1][2]
    x_offset = y_offset = 0.0
    if abs(vanishing[2]) > 1e-6:
      max_x = cx * zoom - width / 2 - 5
      max_y = cy * zoom - height / 2 - 5
      x_offset = np.clip((vanishing[0] / vanishing[2] - cx) * zoom, -max_x, max_x)
      y_offset = np.clip((vanishing[1] / vanishing[2] - cy) * zoom + camera_y_offset, -max_y, max_y)

    frame = np.array([
      [zoom * 2 * cx / width, 0, -x_offset / width * 2],
      [0, zoom * 2 * cy / height, -y_offset / height * 2],
      [0, 0, 1.0],
    ])
    video = np.array([
      [zoom, 0.0, width / 2 + x - x_offset - cx * zoom],
      [0.0, zoom, height / 2 + y - y_offset - cy * zoom],
      [0.0, 0.0, 1.0],
    ])
    return frame, video, np.array(mat3_mul(video.tolist(), calibration))
