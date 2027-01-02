# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms

STATE_LABELS = {
  "disabled": "not paired",
  "waiting_for_tesla_vin": "waiting for vehicle",
  "searching": "searching for car",
  "connecting": "connecting",
  "authenticating": "authenticating",
  "authenticated": "paired",
  "battery_read": "paired, battery read",
  "battery_idle": "paired",
  "following_tesla": "paired",
  "connected_no_route": "paired",
  "drive_response_too_large": "paired",
  "waiting_for_key_approval": "tap key card on console",
  "verifying_key": "verifying key",
  "key_approval_required": "pair again, tap key card",
  "pairing_rejected": "car rejected the key",
  "pairing_requires_parked": "park the car to pair",
  "pairing_ambiguous": "two cars answer, try later",
  "vehicle_key_changed": "car key changed, pair again",
  "vehicle_key_unreadable": "pair the car again",
  "invalid_key_role": "invalid key role",
  "connection_unavailable": "car not reachable",
}


def pairing_label(status) -> str:
  if not isinstance(status, dict):
    return "not paired"
  return STATE_LABELS.get(str(status.get("state")), "working")
