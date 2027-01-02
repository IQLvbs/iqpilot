# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os
from datetime import UTC, datetime, timedelta

from iqpilot.common.api import Api
from iqpilot.common.api import BaseApi
from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog
from iqpilot.konn3kt import registration
from iqpilot.system.hardware import HARDWARE, PC


def pairing_url(params: Params) -> str:
  dev_pairing = PC and os.getenv("KONN3KT_DEV_PAIRING") == "1"
  if dev_pairing:
    try:
      registration.ensure_dev_pairing_identity(params, force_reset=os.getenv("KONN3KT_DEV_PAIRING_RESET") == "1")
    except Exception:
      return "error://dev_identity_setup_failed"

  try:
    imei1 = HARDWARE.get_imei(0) or ""
  except Exception as e:
    cloudlog.warning(f"Failed to get imei1: {e}")
    imei1 = ""

  try:
    imei2 = HARDWARE.get_imei(1) or ""
  except Exception as e:
    cloudlog.warning(f"Failed to get imei2: {e}")
    imei2 = ""

  try:
    algorithm, private_key, public_key = BaseApi.get_key_pair()
    if not private_key or not algorithm or not public_key:
      cloudlog.error("No device keys found")
      return "error://keys_not_found"

    dongle_id = registration.get_cached_dongle_id(params, prefer_readonly=True)
    if dongle_id is None:
      return "error://registration_pending"

    try:
      serial = HARDWARE.get_serial() or ""
    except Exception as e:
      cloudlog.warning(f"Failed to get serial: {e}")
      serial = ""
    if not serial:
      serial = (params.get("HardwareSerial") or "") if dev_pairing else ""
    if not serial:
      cloudlog.error("No hardware serial found, cannot generate pairing token")
      return "error://serial_not_found"

    now = datetime.now(UTC)
    payload = {
      'identity': dongle_id,
      'nbf': now,
      'iat': now,
      'imei': imei1,
      'imei2': imei2,
      'serial': serial,
      'public_key': public_key,
      'register': True,
      'exp': now + timedelta(hours=1),
    }

    import jwt
    try:
      token = Api(dongle_id).get_token(payload)
    except Exception as e:
      if not isinstance(private_key, (str, bytes)):
        raise
      cloudlog.warning(f"Pairing token signing failed ({e}), retrying with normalized key")
      try:
        from cryptography.hazmat.primitives import serialization
        key_bytes = private_key.encode("utf-8") if isinstance(private_key, str) else private_key
        try:
          key_obj = serialization.load_pem_private_key(key_bytes, password=None)
        except Exception:
          key_obj = serialization.load_ssh_private_key(key_bytes, password=None)
        token = jwt.encode(payload, key_obj, algorithm=algorithm)
      except Exception as e2:
        cloudlog.error(f"Failed to generate pairing token: {e2}")
        return "error://token_generation_failed"
    if isinstance(token, bytes):
      token = token.decode('utf8')
    return f"https://konn3kt.com/?pair={token}"
  except FileNotFoundError as e:
    cloudlog.error(f"Key files not found: {e}")
    return "error://keys_not_found"
  except Exception as e:
    cloudlog.error(f"Failed to generate pairing token: {e}")
    return "error://token_generation_failed"
