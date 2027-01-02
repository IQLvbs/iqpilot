from math import atan2

from iqpilot.common.transformations.camera import DEVICE_CAMERAS

EFL = 598.0
cam = DEVICE_CAMERAS[("tici", "ar0231")]
W, H = (cam.dcam.width, cam.dcam.height)


def face_orientation_from_net(angles_desc, pos_desc, rpy_calib):

  pitch_net, yaw_net, roll_net = angles_desc

  face_pixel_position = ((pos_desc[0]+0.5)*W, (pos_desc[1]+0.5)*H)
  yaw_focal_angle = atan2(face_pixel_position[0] - W//2, EFL)
  pitch_focal_angle = atan2(face_pixel_position[1] - H//2, EFL)

  pitch = pitch_net + pitch_focal_angle
  yaw = -yaw_net + yaw_focal_angle

  pitch -= rpy_calib[1]
  yaw -= rpy_calib[2]
  return roll_net, pitch, yaw
