"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import os

from iqpilot.system.hardware import HARDWARE

VISUAL_DM_DEVICE_TYPES = ('tici', 'tizi', 'mici')


def is_lite_hardware() -> bool:
  return os.path.exists('/tmp/lite_hw') or os.environ.get('LITE') == '1'


def visual_dm_hardware(device_type: str | None = None) -> bool:
  if is_lite_hardware():
    return False
  if device_type is None:
    device_type = HARDWARE.get_device_type()
  return device_type in VISUAL_DM_DEVICE_TYPES
