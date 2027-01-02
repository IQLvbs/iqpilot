"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import time

from iqdbc.car import gen_empty_fingerprint
from iqdbc.car.can_definitions import CanRecvCallable, CanSendCallable
from iqdbc.car.carlog import carlog
from iqdbc.car.fw_versions import ObdCallback, match_fw_to_car
from iqdbc.car.structs import CarParams
from iqdbc.car.tesla.values import CAR as TESLA
from iqdbc.car.vin import VIN_UNKNOWN, get_vin, is_valid_vin

RECORD_VERSION = 1
SIGNATURE_MIN_FRAMES = 25
SIGNATURE_MAX_FRAMES = 100
SIGNATURE_MIN_ADDRESSES = 8
RECORDED_SOURCES = ("fw", "can")


def _signature_address(address: int) -> bool:
  return address < 0x700


def fingerprint_source_name(source) -> str:
  if isinstance(source, int):
    names = {value: name for name, value in CarParams.FingerprintSource.schema.enumerants.items()}
    return names.get(source, "")
  return str(source)


def make_record(car_fingerprint: str | None, vin: str, source, fingerprints: dict[int, dict[int, int]], brand: str) -> dict | None:
  name = fingerprint_source_name(source)
  if car_fingerprint is None or brand == "mock" or name not in RECORDED_SOURCES:
    return None
  if not (vin_less(vin, name) or (is_valid_vin(vin) and vin != VIN_UNKNOWN)):
    return None
  finger = {str(bus): {str(address): int(length) for address, length in seen.items()} for bus, seen in fingerprints.items() if seen}
  if not any(_signature_address(int(a)) for seen in finger.values() for a in seen):
    return None
  return {"version": RECORD_VERSION, "vin": vin, "carFingerprint": car_fingerprint, "fingerprintSource": name, "finger": finger}


def vin_less(vin, source_name) -> bool:
  return vin == VIN_UNKNOWN and source_name == "can"


def record_fingerprints(record: dict) -> dict[int, dict[int, int]]:
  finger = gen_empty_fingerprint()
  for bus, seen in record["finger"].items():
    finger[int(bus)] = {int(address): int(length) for address, length in seen.items()}
  return finger


def usable_record(record, cached_params) -> bool:
  if not isinstance(record, dict) or record.get("version") != RECORD_VERSION or cached_params is None:
    return False
  try:
    if not isinstance(record["finger"], dict) or record["fingerprintSource"] not in RECORDED_SOURCES:
      return False
    record_fingerprints(record)
  except (KeyError, TypeError, ValueError, AttributeError):
    return False
  if cached_params.brand == "mock" or cached_params.carVin != record["vin"]:
    return False
  if not is_valid_vin(record["vin"]) or cached_params.carFingerprint != record["carFingerprint"]:
    return False
  if record["vin"] == VIN_UNKNOWN:
    return vin_less(record["vin"], record["fingerprintSource"]) and len(cached_params.carFw) == 0 and \
           cached_params.brand == "tesla" and record["carFingerprint"] in set(TESLA)
  return record["fingerprintSource"] == "can" or len(cached_params.carFw) > 0


def signature_matches(can_recv: CanRecvCallable, recorded: dict[int, dict[int, int]]) -> bool:
  seen: set[tuple[int, int]] = set()
  frame = 0
  while frame <= SIGNATURE_MAX_FRAMES:
    for packet in can_recv(wait_for_one=True):
      for can in packet:
        if can.src >= 128 or not _signature_address(can.address):
          continue
        if recorded.get(can.src, {}).get(can.address) != len(can.dat):
          carlog.warning({"event": "fast fingerprint signature differs", "bus": can.src, "address": can.address, "length": len(can.dat)})
          return False
        seen.add((can.src, can.address))
      frame += 1
      if frame >= SIGNATURE_MIN_FRAMES and len(seen) >= SIGNATURE_MIN_ADDRESSES:
        return True
  carlog.warning({"event": "fast fingerprint signature too sparse", "addresses": len(seen), "frames": frame})
  return False


def fast_fingerprint(can_recv: CanRecvCallable, can_send: CanSendCallable, set_obd_multiplexing: ObdCallback, record, cached_params):
  if not usable_record(record, cached_params):
    return None
  start = time.monotonic()
  if vin_less(record["vin"], record["fingerprintSource"]):
    vin_rx_addr, vin_rx_bus, vin = -1, -1, VIN_UNKNOWN
  else:
    set_obd_multiplexing(True)
    vin_rx_addr, vin_rx_bus, vin = get_vin(can_recv, can_send, (0, 1))
    set_obd_multiplexing(False)
  if vin != record["vin"]:
    carlog.warning({"event": "fast fingerprint VIN differs", "recorded": record["vin"], "vin": vin})
    return None

  can_recv()
  recorded = record_fingerprints(record)
  if not signature_matches(can_recv, recorded):
    return None

  car_fw = list(cached_params.carFw)
  exact_match, fw_candidates = match_fw_to_car(car_fw, vin)
  if record["fingerprintSource"] == "fw":
    if fw_candidates != {record["carFingerprint"]}:
      carlog.warning({"event": "fast fingerprint FW no longer matches", "candidates": sorted(fw_candidates)})
      return None
    source = CarParams.FingerprintSource.fw
  else:
    if len(fw_candidates) == 1:
      return None
    exact_match = True
    source = CarParams.FingerprintSource.can

  carlog.error({"event": "fingerprinted", "car_fingerprint": record["carFingerprint"], "source": source, "fuzzy": not exact_match,
                "cached": True, "fast": True, "fw_count": len(car_fw), "vin_rx_addr": vin_rx_addr, "vin_rx_bus": vin_rx_bus,
                "fingerprints": repr(recorded), "fw_query_time": time.monotonic() - start})
  return record["carFingerprint"], recorded, vin, car_fw, source, exact_match
