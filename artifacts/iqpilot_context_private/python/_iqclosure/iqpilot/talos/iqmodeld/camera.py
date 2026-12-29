"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import numpy as np

from iqpilot.common.transformations.camera import DEVICE_CAMERAS

MAX_CAMERA_OFFSET_METERS = 0.35


class CameraOffsetHelper:
  def __init__(self):
    self.camera_offset = 0.0
    self.actual_camera_offset = 0.0

  @staticmethod
  def apply_camera_offset(model_transform, intrinsics, height, offset_param):
    shear = offset_param / height
    transform = np.eye(3, dtype=np.float32)
    transform[0, 1] = shear
    transform[0, 2] = -shear * intrinsics[1, 2]
    return (transform @ model_transform).astype(np.float32)

  def set_offset(self, offset):
    try:
      value = float(offset)
    except (TypeError, ValueError):
      value = 0.0
    self.camera_offset = float(np.clip(value, -MAX_CAMERA_OFFSET_METERS, MAX_CAMERA_OFFSET_METERS))

  def update(self, model_transform_main, model_transform_extra, sm, main_wide_camera, extra_uses_wide_camera=True, *, intrinsics=None):
    from iqpilot.talos.locationd.calibration_constants import HEIGHT_SANE_MIN, HEIGHT_SANE_MAX
    self.actual_camera_offset = 0.9 * self.actual_camera_offset + 0.1 * self.camera_offset
    if intrinsics is None:
      main, extra = _road_cameras(sm, main_wide_camera, extra_uses_wide_camera)
      intrinsics = main.intrinsics, extra.intrinsics
    heights = sm["extrinsicsCalibration"].height
    height = heights[0] if heights else 1.22
    if not HEIGHT_SANE_MIN <= height <= HEIGHT_SANE_MAX:
      height = 1.22
    return (self.apply_camera_offset(model_transform_main, intrinsics[0], height, self.actual_camera_offset),
            self.apply_camera_offset(model_transform_extra, intrinsics[1], height, self.actual_camera_offset))


def _road_cameras(sm, main_is_wide, extra_is_wide):
  cameras = DEVICE_CAMERAS[(str(sm["deviceState"].deviceType), str(sm["roadCameraState"].sensor))]
  return cameras.ecam if main_is_wide else cameras.fcam, cameras.ecam if extra_is_wide else cameras.fcam


class CalibrationAtlas:
  def __init__(self, fullframe: bool = False):
    self.fullframe = fullframe
    self.main_warp = np.zeros((3, 3), dtype=np.float32)
    self.extra_warp = np.zeros((3, 3), dtype=np.float32)
    self.ready = False
    self._offset_tuner = CameraOffsetHelper()

  def set_offset(self, offset_value) -> None:
    self._offset_tuner.set_offset(offset_value)

  def refresh(self, sm, main_is_wide: bool, dual_camera: bool) -> tuple[np.ndarray, np.ndarray, bool]:
    if not (sm.seen["extrinsicsCalibration"] and sm.seen["roadCameraState"] and sm.seen["deviceState"]):
      return self.main_warp, self.extra_warp, self.ready

    from iqpilot.common.transformations.model import get_fullframe_warp_matrix, get_warp_matrix
    from iqpilot.talos.locationd.calibration_helpers import get_calibrated_rpy
    live_calib = sm["extrinsicsCalibration"]
    rpy = get_calibrated_rpy(live_calib)
    if rpy is None:
      if len(live_calib.rpyCalib) == 3:
        rpy = np.array(live_calib.rpyCalib, dtype=np.float32)
      else:
        rpy = np.zeros(3, dtype=np.float32)

    extra_is_wide = dual_camera or main_is_wide
    main, extra = _road_cameras(sm, main_is_wide, extra_is_wide)
    main_k, extra_k = main.intrinsics, extra.intrinsics
    if self.fullframe:
      self.main_warp = get_fullframe_warp_matrix(main_k, main.width, main.height).astype(np.float32)
      self.extra_warp = get_fullframe_warp_matrix(extra_k, extra.width, extra.height).astype(np.float32)
    else:
      self.main_warp = get_warp_matrix(rpy, main_k, False).astype(np.float32)
      self.extra_warp = get_warp_matrix(rpy, extra_k, True).astype(np.float32)
    self.main_warp, self.extra_warp = self._offset_tuner.update(
      self.main_warp, self.extra_warp, sm, main_is_wide, extra_is_wide, intrinsics=(main_k, extra_k),
    )
    self.ready = True
    return self.main_warp, self.extra_warp, self.ready
