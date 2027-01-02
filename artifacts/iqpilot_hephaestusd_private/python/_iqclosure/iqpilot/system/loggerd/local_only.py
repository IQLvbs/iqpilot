import os

from iqpilot.common.params import Params
from iqpilot.system.loggerd.xattr_cache import getxattr

LOCAL_ONLY_ATTR_NAME = "user.local_only"
LOCAL_ONLY_ATTR_VALUE = b"1"
LOCAL_AUDIO_FILENAME = "audio.wav"
DRIVER_CAMERA_FILENAME = "dcamera.hevc"
DRIVER_CAMERA_LOCAL_ONLY_PARAM = "RecordFrontLocalOnly"
AUDIO_LOCAL_ONLY_PARAM = "RecordAudioLocalOnly"


def driver_camera_local_only(params: Params | None = None) -> bool:
  return (params or Params()).get_bool(DRIVER_CAMERA_LOCAL_ONLY_PARAM)


def audio_local_only(params: Params | None = None) -> bool:
  return (params or Params()).get_bool(AUDIO_LOCAL_ONLY_PARAM)


def upload_blocked(path: str, driver_local_only: bool | None = None) -> bool:
  name = os.path.basename(path)
  if name == LOCAL_AUDIO_FILENAME:
    return True
  if name == DRIVER_CAMERA_FILENAME:
    if driver_local_only is None:
      driver_local_only = driver_camera_local_only()
    if driver_local_only:
      return True
  try:
    return getxattr(path, LOCAL_ONLY_ATTR_NAME) == LOCAL_ONLY_ATTR_VALUE
  except OSError:
    return False
