#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import numpy as np

from iqpilot.cereal import car, custom
from iqpilot.common import map_services
from iqpilot.common.params import Params
from iqpilot.common.constants import CV
from iqpilot.common.realtime import DT_MDL
from iqpilot.common.swaglog import cloudlog
from iqpilot.common.slc_utilities import calculate_bearing_offset, is_url_pingable
from iqpilot.common.slc_variables import (
  MAPBOX_MONTHLY_CAP,
  OFFSET_MAP_IMPERIAL,
  OFFSET_MAP_METRIC,
  OFFSET_PERCENT_MAX,
  ONLINE_LIMIT_SHOWN_MAX_S,
  ONLINE_LIMIT_SPACING_S,
  TOMTOM_MONTHLY_CAP,
)

try:
  import requests
except ImportError:
  requests = None

ButtonType = car.CarState.ButtonEvent.Type
SpeedLimitAssistState = custom.IQPlan.SpeedLimit.AssistState
EventNameIQ = custom.IQOnroadEvent.EventName

LIMIT_MIN_ACC = -1.5
LIMIT_MAX_ACC = 1.0
LIMIT_MIN_SPEED = 8.33
LIMIT_SPEED_OFFSET_TH = -1.0
LIMIT_ADAPT_ACC = -1.0
CONTROL_HORIZON = 10.0

AUTO_CONFIRM_PERIOD = 5.0
AUTO_DENY_PERIOD = 30.0

POLICY_MAP_DATA_ONLY = 0
POLICY_MAP_DATA_PRIORITY = 1
POLICY_COMBINED = 2

CONFIRM_LOWER_BUTTONS = frozenset({ButtonType.decelCruise, ButtonType.setCruise})
CONFIRM_HIGHER_BUTTONS = frozenset({ButtonType.accelCruise, ButtonType.resumeCruise})


def _origin(url: str) -> str:
  parts = urlsplit(url)
  return f"{parts.scheme}://{parts.netloc}"


def _is_alive(sm, key):
  return hasattr(sm, "alive") and bool(sm.alive.get(key, False))


class IQSpeedLimitResolver:
  def __init__(self):
    self.map_speed_limit = 0.0
    self.next_speed_limit = 0.0

  def update_map_data(self, v_ego, sm, lookahead_lower, lookahead_higher):
    if not _is_alive(sm, "iqLiveData"):
      self.map_speed_limit = 0.0
      self.next_speed_limit = 0.0
      return

    map_data = sm["iqLiveData"]
    current_limit = float(getattr(map_data, "speedLimit", 0)) if getattr(map_data, "speedLimitValid", False) else 0.0
    ahead_limit = float(getattr(map_data, "speedLimitAhead", 0)) if getattr(map_data, "speedLimitAheadValid", False) else 0.0
    ahead_distance = float(getattr(map_data, "speedLimitAheadDistance", 0))

    self.next_speed_limit = ahead_limit

    if ahead_limit > 0 and ahead_distance > 0:
      if ahead_limit < v_ego:
        adapt_time = (ahead_limit - v_ego) / LIMIT_ADAPT_ACC
        adapt_distance = v_ego * adapt_time + 0.5 * LIMIT_ADAPT_ACC * adapt_time**2
        comfort_distance = lookahead_lower * v_ego
        if ahead_distance <= max(adapt_distance, comfort_distance):
          self.map_speed_limit = ahead_limit
          return
      elif ahead_limit > current_limit:
        if ahead_distance <= lookahead_higher * v_ego:
          self.map_speed_limit = ahead_limit
          return

    self.map_speed_limit = current_limit

  def resolve(self, dashboard_limit, mapbox_limit, slc_params):
    policy = slc_params.get("slc_policy", POLICY_MAP_DATA_PRIORITY)

    sources = {}
    if dashboard_limit >= LIMIT_MIN_SPEED:
      sources["Dashboard"] = dashboard_limit
    if mapbox_limit >= LIMIT_MIN_SPEED:
      sources["Mapbox"] = mapbox_limit
    if self.map_speed_limit >= LIMIT_MIN_SPEED:
      sources["Map Data"] = self.map_speed_limit

    if policy == POLICY_MAP_DATA_ONLY:
      if "Map Data" in sources:
        return sources["Map Data"], "Map Data"
      return 0.0, "None"

    if policy == POLICY_MAP_DATA_PRIORITY:
      for src in ("Map Data", "Dashboard", "Mapbox"):
        if src in sources:
          return sources[src], src
      return 0.0, "None"

    if policy == POLICY_COMBINED:
      if sources:
        src = min(sources, key=sources.get)
        return sources[src], src
      return 0.0, "None"

    return 0.0, "None"


class IQSpeedLimitAssist:
  def __init__(self, params):
    self._params = params
    self._state = SpeedLimitAssistState.inactive
    self._prev_state = SpeedLimitAssistState.inactive

    self.target = 0.0
    self.source = "None"

    self.unconfirmed_limit = 0.0
    self.unconfirmed_source = "None"

    self.previous_target = 0.0
    self.previous_source = "None"
    self.denied_target = 0.0

    self._pre_active_timer = 0.0

    self.pending_events = []

    self.output_a_target = 0.0

    self.just_confirmed = False

  @property
  def state(self):
    return self._state

  def update(self, enabled, v_ego, resolved_limit, resolved_source, slc_params, sm):
    self.pending_events = []
    self.just_confirmed = False
    self._prev_state = self._state

    if not enabled:
      if self._state != SpeedLimitAssistState.disabled:
        self._state = SpeedLimitAssistState.disabled
        self._reset_confirmed()
        self._reset_unconfirmed()
      self.output_a_target = 0.0
      self._fire_transition_events()
      return

    if self._state == SpeedLimitAssistState.disabled:
      self._state = SpeedLimitAssistState.inactive

    has_limit = resolved_limit >= LIMIT_MIN_SPEED
    v_offset = self.target - v_ego if self.target > 0 else 0.0

    if self._state == SpeedLimitAssistState.inactive:
      if has_limit:
        if self._needs_confirmation(resolved_limit, slc_params):
          self._enter_pre_active(resolved_limit, resolved_source)
        else:
          self._apply_limit(resolved_limit, resolved_source, v_ego)

    elif self._state == SpeedLimitAssistState.preActive:
      self._pre_active_timer += DT_MDL
      confirmed, denied = self._check_confirmation(sm, slc_params)

      if denied:
        self.denied_target = self.unconfirmed_limit
        self.previous_source = self.unconfirmed_source
        self.previous_target = self.unconfirmed_limit
        self._reset_unconfirmed()
        self._state = SpeedLimitAssistState.inactive
      elif confirmed:
        self._apply_limit(self.unconfirmed_limit, self.unconfirmed_source, v_ego, confirmed=True)
      elif not has_limit:
        self._reset_unconfirmed()
        self._state = SpeedLimitAssistState.inactive

    elif self._state in (SpeedLimitAssistState.active, SpeedLimitAssistState.adapting):
      if not has_limit:
        if self.target > 0:
          self.previous_target = self.target
          self.previous_source = self.source
        self._reset_confirmed()
        self._state = SpeedLimitAssistState.inactive
      elif abs(resolved_limit - self.target) >= 1.0:
        if self._needs_confirmation(resolved_limit, slc_params):
          self._enter_pre_active(resolved_limit, resolved_source)
        else:
          self._apply_limit(resolved_limit, resolved_source, v_ego)
      elif self._state == SpeedLimitAssistState.adapting:
        if v_offset >= LIMIT_SPEED_OFFSET_TH:
          self._state = SpeedLimitAssistState.active
      elif self._state == SpeedLimitAssistState.active:
        if v_offset < LIMIT_SPEED_OFFSET_TH:
          self._state = SpeedLimitAssistState.adapting

    self._update_a_target(v_ego)
    self._fire_transition_events()

  def _enter_pre_active(self, limit, source):
    self.unconfirmed_limit = limit
    self.unconfirmed_source = source
    self._state = SpeedLimitAssistState.preActive
    self._pre_active_timer = 0.0

  def _apply_limit(self, limit, source, v_ego, *, confirmed=False):
    self.target = limit
    self.source = source
    self.previous_target = self.target
    self.previous_source = self.source
    if confirmed:
      self.denied_target = 0.0
      self._reset_unconfirmed()
    self._params.put_nonblocking("PreviousSpeedLimit", float(self.target))
    if confirmed:
      self.just_confirmed = True
    else:
      self.pending_events.append(EventNameIQ.speedLimitChanged)
    v_offset = self.target - v_ego
    self._state = SpeedLimitAssistState.adapting if v_offset < LIMIT_SPEED_OFFSET_TH else SpeedLimitAssistState.active

  def _needs_confirmation(self, new_limit, slc_params):
    if new_limit < self.target:
      return slc_params.get("speed_limit_confirmation_lower", False)
    return slc_params.get("speed_limit_confirmation_higher", False)

  def _check_confirmation(self, sm, slc_params):
    if slc_params.get("slc_auto_confirm", False) and self._pre_active_timer >= AUTO_CONFIRM_PERIOD:
      return True, False

    if self._pre_active_timer >= AUTO_DENY_PERIOD:
      return False, True

    is_lower = (self.target <= 0) or (self.unconfirmed_limit <= self.target)
    confirm_buttons = CONFIRM_LOWER_BUTTONS if is_lower else CONFIRM_HIGHER_BUTTONS
    try:
      for btn in sm["carState"].buttonEvents:
        if btn.pressed:
          continue
        button_type = getattr(btn.type, "raw", btn.type)
        if button_type in confirm_buttons:
          return True, False
    except (AttributeError, TypeError):
      pass

    return False, False

  def _update_a_target(self, v_ego):
    if self._state in (SpeedLimitAssistState.adapting, SpeedLimitAssistState.active) and self.target > 0:
      v_offset = self.target - v_ego
      self.output_a_target = float(np.clip(v_offset / CONTROL_HORIZON, LIMIT_MIN_ACC, LIMIT_MAX_ACC))
    else:
      self.output_a_target = 0.0

  def _fire_transition_events(self):
    prev = self._prev_state
    curr = self._state
    if prev == curr:
      return
    if curr == SpeedLimitAssistState.preActive:
      self.pending_events.append(EventNameIQ.speedLimitPreActive)
    elif curr in (SpeedLimitAssistState.adapting, SpeedLimitAssistState.active):
      if prev not in (SpeedLimitAssistState.adapting, SpeedLimitAssistState.active):
        self.pending_events.append(EventNameIQ.speedLimitActive)

  def _reset_confirmed(self):
    self.target = 0.0
    self.source = "None"

  def _reset_unconfirmed(self):
    self.unconfirmed_limit = 0.0
    self.unconfirmed_source = "None"


class SpeedLimitController:
  def __init__(self, params):
    self.params = params
    self._resolver = IQSpeedLimitResolver()
    self._assist = IQSpeedLimitAssist(params)

    self.calling_mapbox = False
    self.mapbox_limit = 0.0
    self.segment_distance = 0.0

    self.gps_valid = False
    self.gps_position = {"bearing": 0, "latitude": 0, "longitude": 0}

    self.override_slc = False
    self.overridden_speed = 0.0
    self._last_override_request_id = 0
    self._blocked_override_gesture = 0
    self._override_limit = None
    self._override_set_speed = False

    self._resolved_limit = 0.0
    self._resolved_source = "None"

    self.pending_events = []

    mapbox_requests_raw = self.params.get("MapBoxRequests")
    if isinstance(mapbox_requests_raw, dict):
      self.mapbox_requests = mapbox_requests_raw
    elif mapbox_requests_raw is not None:
      try:
        raw = mapbox_requests_raw
        if isinstance(raw, bytes):
          self.mapbox_requests = json.loads(raw.decode("utf-8"))
        elif isinstance(raw, str):
          self.mapbox_requests = json.loads(raw)
        else:
          self.mapbox_requests = {}
      except (json.JSONDecodeError, AttributeError, TypeError):
        self.mapbox_requests = {}
    else:
      self.mapbox_requests = {}
    self.mapbox_requests.setdefault("total_requests", 0)
    self.mapbox_requests.setdefault("tomtom_requests", 0)
    self.mapbox_requests["max_requests"] = MAPBOX_MONTHLY_CAP
    self.passive = False
    self._request_spacing = 0.0
    self._last_mapbox_request = -math.inf
    self._last_tomtom_request = -math.inf
    self._shown_mapbox = [0.0, 0.0]
    self._shown_tomtom = [0.0, 0.0]

    self.mapbox_token = map_services.mapbox_credential(self.params)

    previous_limit = self.params.get("PreviousSpeedLimit")
    if previous_limit is not None:
      try:
        val = previous_limit
        self._assist.previous_target = float(val.decode("utf-8") if isinstance(val, bytes) else val)
      except (ValueError, AttributeError):
        pass

    self.executor = ThreadPoolExecutor(max_workers=1)
    self._offset_cache = {}
    self._offset_cache_t = 0.0
    self._last_mapbox_log_t = 0.0
    self.mapbox_backoff_token = ""
    self.mapbox_backoff_until = 0.0
    self.mapbox_consecutive_failures = 0
    self._last_mapbox_diag_t = 0.0
    self._last_mapbox_diag_message = None

    self.session = requests.Session() if requests is not None else None
    if self.session is not None:
      self.session.headers.update({"Accept-Language": "en"})
      self.session.headers.update({"User-Agent": "iqpilot-mapbox-speed-limit-retriever/1.0"})

    self.tomtom_token = map_services.tomtom_credential(self.params)
    self.tomtom_limit = 0.0
    self.tomtom_segment_distance = 0.0
    self.calling_tomtom = False
    self.tomtom_consecutive_failures = 0
    self.tomtom_backoff_until = 0.0

  @property
  def target(self):
    return self._assist.target

  @property
  def source(self):
    return self._assist.source

  @property
  def active_target(self):
    return self._resolved_limit

  @property
  def active_source(self):
    return self._resolved_source

  @property
  def unconfirmed_speed_limit(self):
    return self._assist.unconfirmed_limit

  @property
  def map_speed_limit(self):
    return self._resolver.map_speed_limit

  @property
  def next_speed_limit(self):
    return self._resolver.next_speed_limit

  @property
  def assist_state(self):
    return self._assist.state

  @property
  def output_a_target(self):
    return self._assist.output_a_target

  def get_offset(self, is_metric):
    return self._offset_on(self._assist.target, self._assist.source, is_metric)

  def get_pending_offset(self, is_metric):
    if self._assist.target > 0:
      return 0.0
    return self._offset_on(self.active_target, self.active_source, is_metric)

  def _offset_on(self, target, source, is_metric):
    if target <= 0 or source == "None":
      return 0.0
    offset_map = OFFSET_MAP_METRIC if is_metric else OFFSET_MAP_IMPERIAL
    for low, high, offset_param in offset_map:
      if low <= target < high:
        percent = self._get_offset_percent(offset_param)
        percent = float(np.clip(percent, -OFFSET_PERCENT_MAX, OFFSET_PERCENT_MAX)) if np.isfinite(percent) else 0.0
        return target * percent / 100.0
    return 0.0

  def _get_offset_percent(self, offset_param):
    now_mono = time.monotonic()
    if now_mono - self._offset_cache_t >= 5.0:
      self._offset_cache.clear()
      self._offset_cache_t = now_mono
    if offset_param not in self._offset_cache:
      offset_value = self.params.get(offset_param, return_default=True)
      try:
        if isinstance(offset_value, bytes):
          offset_value = offset_value.decode("utf-8")
        self._offset_cache[offset_param] = float(offset_value) if offset_value is not None else 0.0
      except (ValueError, TypeError):
        self._offset_cache[offset_param] = 0.0
    return self._offset_cache[offset_param]

  def update_gps(self, sm):
    iq_loc_valid = False
    iq_loc = None
    if _is_alive(sm, "iqLiveLocation"):
      iq_loc = sm["iqLiveLocation"]
      iq_loc_valid = bool(getattr(iq_loc, "gpsHealthy", False))

    if _is_alive(sm, "gpsLocationExternal"):
      gps_location = sm["gpsLocationExternal"]
    elif _is_alive(sm, "gpsLocation"):
      gps_location = sm["gpsLocation"]
    else:
      gps_location = None

    gps_has_fix = False
    if gps_location is not None:
      gps_has_fix = bool(getattr(gps_location, "hasFix", False))
      gps_has_fix |= bool(getattr(gps_location, "flags", 0) > 0)

    if gps_location and (gps_has_fix or iq_loc_valid):
      self.gps_valid = True
      self.gps_position = {
        "bearing": getattr(gps_location, "bearingDeg", 0),
        "latitude": getattr(gps_location, "latitude", 0),
        "longitude": getattr(gps_location, "longitude", 0),
      }
    elif iq_loc_valid and iq_loc is not None and getattr(iq_loc, "geodeticPosition", None) and iq_loc.geodeticPosition.isValid:
      self.gps_valid = True
      self.gps_position = {
        "bearing": math.degrees(iq_loc.alignedOrientationNed.values[2]) if getattr(iq_loc, "alignedOrientationNed", None) else 0,
        "latitude": iq_loc.geodeticPosition.values[0],
        "longitude": iq_loc.geodeticPosition.values[1],
      }
    else:
      self.gps_valid = False

  def _log_mapbox_diag(self, message, force=False):
    now_mono = time.monotonic()
    if not force and message == self._last_mapbox_diag_message and now_mono - self._last_mapbox_diag_t < 5.0:
      return
    if not force and now_mono - self._last_mapbox_diag_t < 2.0:
      return
    self._last_mapbox_diag_t = now_mono
    self._last_mapbox_diag_message = message
    cloudlog.info(message)

  def _back_off_mapbox(self, status) -> None:
    if status in (401, 402, 403, 429):
      self.mapbox_backoff_until = time.monotonic() + 3600.0
      return
    self.mapbox_consecutive_failures += 1
    self.mapbox_backoff_until = time.monotonic() + min(600.0, 10.0 * (2 ** min(self.mapbox_consecutive_failures, 6)))

  def get_mapbox_speed_limit(self, now, time_validated, v_ego, sm):
    if requests is None or self.session is None:
      self._log_mapbox_diag("SLC Mapbox skipped: requests session unavailable")
      self.mapbox_limit = 0.0
      self.segment_distance = 0.0
      self._shown_mapbox = [0.0, 0.0]
      return

    steer_angle = sm["carState"].steeringAngleDeg - sm["vehicleParameters"].angleOffsetDeg
    if not self.gps_valid or not self.mapbox_token or steer_angle >= 45:
      self._log_mapbox_diag(f"SLC Mapbox skipped: gps_valid={self.gps_valid} token={bool(self.mapbox_token)} steer_angle={round(float(steer_angle), 2)}")
      self.mapbox_limit = 0.0
      self.segment_distance = 0.0
      self._shown_mapbox = [0.0, 0.0]
      return

    if v_ego < 1:
      return

    if self.mapbox_token != self.mapbox_backoff_token:
      self.mapbox_backoff_token = self.mapbox_token
      self.mapbox_backoff_until = 0.0
      self.mapbox_consecutive_failures = 0
    if time.monotonic() < self.mapbox_backoff_until:
      self.mapbox_limit = 0.0
      return

    if self.segment_distance > 0:
      self.segment_distance -= v_ego * DT_MDL
      return

    if self.calling_mapbox:
      self.segment_distance = v_ego
      return

    capped = self.mapbox_requests["total_requests"] >= MAPBOX_MONTHLY_CAP
    if capped and self._request_spacing <= 0:
      self._shown_mapbox = [0.0, 0.0]
    if capped or time.monotonic() - self._last_mapbox_request < self._request_spacing:
      self.mapbox_limit = 0.0
      return

    def make_request():
      try:
        successful = False

        lat = self.gps_position.get("latitude")
        lon = self.gps_position.get("longitude")
        bearing = self.gps_position.get("bearing")
        future_lat, future_lon = calculate_bearing_offset(lat, lon, bearing, v_ego)
        request = map_services.mapbox_request(
          self.mapbox_token,
          f"/matching/v5/mapbox/driving/{lon},{lat};{future_lon},{future_lat}.json",
          {
            "annotations": "maxspeed,distance",
            "geometries": "polyline6",
            "overview": "full",
            "steps": "false",
            "radiuses": "10;10",
            "tidy": "true",
          },
          self.params,
        )
        if request is None:
          self._log_mapbox_diag("SLC Mapbox skipped: no device identity for the konn3kt map proxy", force=True)
          self._back_off_mapbox(None)
          return None
        url, mapbox_params, headers = request

        if not is_url_pingable(_origin(url)):
          self._log_mapbox_diag("SLC Mapbox skipped: host not pingable", force=True)
          self._back_off_mapbox(None)
          return None

        self._count_request("total_requests", now, time_validated)

        self._log_mapbox_diag(
          f"SLC Mapbox request: lat={round(float(lat), 6)} lon={round(float(lon), 6)} bearing={round(float(bearing), 2)} v_ego={round(float(v_ego), 2)}",
          force=True,
        )

        response = self.session.get(url, params=mapbox_params, headers=headers, timeout=10)
        response.raise_for_status()
        successful = True
        self.mapbox_consecutive_failures = 0
        return response.json()
      except Exception as exception:
        self._back_off_mapbox(getattr(getattr(exception, "response", None), "status_code", None))
        now_mono = time.monotonic()
        if now_mono - self._last_mapbox_log_t >= 5.0:
          self._last_mapbox_log_t = now_mono
          cloudlog.warning(f"SLC Mapbox request failed: {exception}")
      finally:
        self.calling_mapbox = False
        if not successful:
          self.mapbox_limit = 0.0
          self.segment_distance = v_ego

    def complete_request(future):
      self._shown_mapbox = [0.0, 0.0]
      try:
        data = future.result()
        if data:
          matchings = data.get("matchings") or []
          if not matchings:
            self.mapbox_limit = 0.0
            self.segment_distance = v_ego
            return
          legs = (matchings[0] or {}).get("legs") or []
          if not legs:
            self.mapbox_limit = 0.0
            self.segment_distance = v_ego
            return
          annotation = legs[0].get("annotation") or {}
          distances = annotation.get("distance") or [v_ego]
          segment_distance = distances[0]
          speed_data = annotation.get("maxspeed", [])
          speed_limit_kph = 0
          if speed_data:
            first = speed_data[0]
            speed_limit_kph = (first.get("speed") if first.get("speed") != "none" else 0) or 0
          if speed_limit_kph > 0:
            self.mapbox_limit = speed_limit_kph * CV.KPH_TO_MS
            self._shown_mapbox[0] = self.mapbox_limit
            self.segment_distance = segment_distance
            self._log_mapbox_diag(
              f"SLC Mapbox callback: speed_limit_kph={round(float(speed_limit_kph), 2)} segment_distance={round(float(segment_distance), 2)}",
              force=True,
            )
            return
        self.mapbox_limit = 0.0
        self.segment_distance = v_ego
      except Exception as exception:
        now_mono = time.monotonic()
        if now_mono - self._last_mapbox_log_t >= 5.0:
          self._last_mapbox_log_t = now_mono
          cloudlog.warning(f"SLC Mapbox callback failed: {exception}")
        self.mapbox_limit = 0.0
        self.segment_distance = v_ego

    self._last_mapbox_request = time.monotonic()
    self.calling_mapbox = True
    future = self.executor.submit(make_request)
    future.add_done_callback(complete_request)

  def get_tomtom_speed_limit(self, now, time_validated, v_ego, sm):
    if requests is None or self.session is None or not self.tomtom_token:
      self.tomtom_limit = 0.0
      self.tomtom_segment_distance = 0.0
      return

    if time.monotonic() < self.tomtom_backoff_until:
      self.tomtom_limit = 0.0
      return

    steer_angle = sm["carState"].steeringAngleDeg - sm["vehicleParameters"].angleOffsetDeg
    if not self.gps_valid or steer_angle >= 45:
      self._shown_tomtom = [0.0, 0.0]
    if not self.gps_valid or steer_angle >= 45 or v_ego < 1:
      self.tomtom_limit = 0.0
      return

    if self.tomtom_segment_distance > 0:
      self.tomtom_segment_distance -= v_ego * DT_MDL
      return
    if self.calling_tomtom:
      self.tomtom_segment_distance = v_ego
      return
    capped = self.mapbox_requests["tomtom_requests"] >= TOMTOM_MONTHLY_CAP
    if capped and self._request_spacing <= 0:
      self._shown_tomtom = [0.0, 0.0]
    if capped or time.monotonic() - self._last_tomtom_request < self._request_spacing:
      self.tomtom_limit = 0.0
      return

    lat = self.gps_position.get("latitude")
    lon = self.gps_position.get("longitude")
    bearing = self.gps_position.get("bearing")
    future_lat, future_lon = calculate_bearing_offset(lat, lon, bearing, max(v_ego, 12.0) * 12.0)

    def make_request():
      successful = False
      try:
        request = map_services.tomtom_request(
          self.tomtom_token,
          f"/routing/1/calculateRoute/{lat},{lon}:{future_lat},{future_lon}/json",
          {"sectionType": "speedLimit", "traffic": "false"},
          self.params,
        )
        if request is None:
          raise requests.ConnectionError("no device identity for the konn3kt TomTom proxy")
        self._count_request("tomtom_requests", now, time_validated)
        url, tomtom_params, headers = request
        self._log_mapbox_diag(
          f"SLC TomTom request: lat={round(float(lat), 6)} lon={round(float(lon), 6)} bearing={round(float(bearing), 2)} v_ego={round(float(v_ego), 2)}",
          force=True,
        )
        response = self.session.get(url, params=tomtom_params, headers=headers, timeout=10)
        response.raise_for_status()
        successful = True
        self.tomtom_consecutive_failures = 0
        return response.json()
      except Exception as exception:
        status = getattr(getattr(exception, "response", None), "status_code", None)
        if status in (401, 402, 403, 404, 429):
          self.tomtom_backoff_until = time.monotonic() + 3600.0
        else:
          self.tomtom_consecutive_failures += 1
          self.tomtom_backoff_until = time.monotonic() + min(600.0, 10.0 * (2 ** min(self.tomtom_consecutive_failures, 6)))
        now_mono = time.monotonic()
        if now_mono - self._last_mapbox_log_t >= 5.0:
          self._last_mapbox_log_t = now_mono
          cloudlog.warning(f"SLC TomTom request failed (backoff {max(0.0, self.tomtom_backoff_until - now_mono):.0f}s): {exception}")
      finally:
        self.calling_tomtom = False
        if not successful:
          self.tomtom_limit = 0.0
          self.tomtom_segment_distance = v_ego

    def complete_request(future):
      try:
        data = future.result()
        kmh = 0
        if data:
          sections = ((data.get("routes") or [{}])[0]).get("sections") or []
          speed_secs = [s for s in sections if s.get("sectionType") == "SPEED_LIMIT"]
          at_start = next((s for s in speed_secs if s.get("startPointIndex") == 0), None)
          chosen = at_start or (speed_secs[0] if speed_secs else None)
          if chosen:
            kmh = chosen.get("maxSpeedLimitInKmh") or 0
        if kmh and kmh > 0:
          self.tomtom_limit = float(kmh) * CV.KPH_TO_MS
          self._log_mapbox_diag(
            f"SLC TomTom callback: speed_limit_kph={round(float(kmh), 2)}",
            force=True,
          )
        else:
          self.tomtom_limit = 0.0
      except Exception as exception:
        now_mono = time.monotonic()
        if now_mono - self._last_mapbox_log_t >= 5.0:
          self._last_mapbox_log_t = now_mono
          cloudlog.warning(f"SLC TomTom callback failed: {exception}")
        self.tomtom_limit = 0.0
      finally:
        self._shown_tomtom = [self.tomtom_limit, 0.0]
        self.tomtom_segment_distance = 250.0

    self._last_tomtom_request = time.monotonic()
    self.calling_tomtom = True
    future = self.executor.submit(make_request)
    future.add_done_callback(complete_request)

  def _maybe_reset_mapbox_quota(self, now, time_validated):
    if time_validated and self._is_another_month(now):
      self._reset_quota_month(now)
      self.params.put_nonblocking("MapBoxRequests", self.mapbox_requests)

  def _is_another_month(self, now):
    year, month = self.mapbox_requests.get("year"), self.mapbox_requests.get("month")
    return year is None or month is None or now.year * 12 + now.month != year * 12 + month

  def _reset_quota_month(self, now):
    self.mapbox_requests.update({"year": now.year, "month": now.month, "total_requests": 0, "tomtom_requests": 0, "max_requests": MAPBOX_MONTHLY_CAP})

  def _count_request(self, key, now, time_validated):
    if time_validated and self._is_another_month(now):
      self._reset_quota_month(now)
    self.mapbox_requests[key] += 1
    self.params.put_nonblocking("MapBoxRequests", self.mapbox_requests)

  @staticmethod
  def _shown_limit(shown, fresh, v_ego):
    if v_ego >= 1:
      shown[1] += DT_MDL
    if fresh > 0:
      return fresh
    return shown[0] if shown[1] <= ONLINE_LIMIT_SHOWN_MAX_S else 0.0

  def update_limits(self, dashboard_speed_limit, now, time_validated, v_cruise, v_ego, sm, slc_params):
    self.update_gps(sm)

    lookahead_lower = slc_params.get("map_speed_lookahead_lower", 5.0)
    lookahead_higher = slc_params.get("map_speed_lookahead_higher", 5.0)
    self._resolver.update_map_data(v_ego, sm, lookahead_lower, lookahead_higher)

    nav_mapbox_limit = 0.0
    if getattr(sm, "alive", {}).get("iqNavState", False) and getattr(sm, "valid", {}).get("iqNavState", False):
      nav_state = sm["iqNavState"]
      if getattr(nav_state, "mapboxSpeedLimitValid", False):
        candidate = float(getattr(nav_state, "mapboxSpeedLimit", 0.0))
        if math.isfinite(candidate) and candidate >= LIMIT_MIN_SPEED:
          nav_mapbox_limit = candidate

    enabled = bool(getattr(sm["talosState"], "enabled", False))
    policy = slc_params.get("slc_policy", POLICY_MAP_DATA_PRIORITY)
    control_mode = slc_params.get("speed_limit_controller", False)
    known_limit = dashboard_speed_limit >= LIMIT_MIN_SPEED or self._resolver.map_speed_limit >= LIMIT_MIN_SPEED
    limit_can_win = not known_limit or policy == POLICY_COMBINED
    use_online = slc_params.get("slc_online_filler", False)
    online_wanted = use_online and not self.passive and policy != POLICY_MAP_DATA_ONLY and (control_mode or limit_can_win)
    self._request_spacing = 0.0 if control_mode else ONLINE_LIMIT_SPACING_S
    if use_online:
      self._maybe_reset_mapbox_quota(now, time_validated)
    if online_wanted and (control_mode or nav_mapbox_limit <= 0):
      self.get_mapbox_speed_limit(now, time_validated, v_ego, sm)
    else:
      self.mapbox_limit = 0.0
      self.segment_distance = 0.0
      self._shown_mapbox = [0.0, 0.0]
    if online_wanted:
      self.get_tomtom_speed_limit(now, time_validated, v_ego, sm)
    else:
      self.tomtom_limit = 0.0
      self.tomtom_segment_distance = 0.0
      self._shown_tomtom = [0.0, 0.0]

    mapbox_usable = self.mapbox_limit if control_mode else self._shown_limit(self._shown_mapbox, self.mapbox_limit, v_ego)
    tomtom_usable = self.tomtom_limit if control_mode else self._shown_limit(self._shown_tomtom, self.tomtom_limit, v_ego)
    mapbox_limit = nav_mapbox_limit if nav_mapbox_limit > 0 else mapbox_usable
    online_limit = tomtom_usable if tomtom_usable > 0 else mapbox_limit

    dashboard_limit = float(dashboard_speed_limit) if dashboard_speed_limit else 0.0
    resolved_limit, resolved_source = self._resolver.resolve(dashboard_limit, online_limit, slc_params)

    if resolved_limit <= 0:
      if self._assist.denied_target != self._assist.previous_target > 0 and slc_params.get("slc_fallback_previous_speed_limit", False):
        resolved_limit = self._assist.previous_target
        resolved_source = self._assist.previous_source
      elif enabled and slc_params.get("slc_fallback_set_speed", False):
        resolved_limit = v_cruise
        resolved_source = "None"

    self._resolved_limit = float(resolved_limit)
    self._resolved_source = resolved_source

    self._assist.update(enabled, v_ego, resolved_limit, resolved_source, slc_params, sm)

    if self._assist.just_confirmed:
      self.overridden_speed = 0.0

    self.pending_events = list(self._assist.pending_events)

  def reset_override(self, sm):
    self.override_slc = False
    self.overridden_speed = 0.0
    self._last_override_request_id = int(getattr(sm["iqCarState"], "slcSetSpeedRequestId", 0))
    self._blocked_override_gesture = int(getattr(sm["iqCarState"], "slcSetSpeedGestureId", 0))
    self._override_limit = None

  def update_override(self, v_cruise, v_cruise_diff, v_ego, v_ego_diff, sm, slc_params, is_metric):
    offset = self.get_offset(is_metric)
    target = self._assist.target
    set_speed_override = slc_params.get("speed_limit_controller_override_set_speed", False)
    mode_changed = set_speed_override != self._override_set_speed
    self._override_set_speed = set_speed_override

    if set_speed_override:
      request_id = int(getattr(sm["iqCarState"], "slcSetSpeedRequestId", 0))
      gesture_id = int(getattr(sm["iqCarState"], "slcSetSpeedGestureId", 0))
      request_speed = float(getattr(sm["iqCarState"], "slcSetSpeedRequestKph", 0.0)) * CV.KPH_TO_MS
      new_request = request_id != self._last_override_request_id
      limit = (target, self._assist.source)
      reset = (mode_changed or limit != self._override_limit or self._assist.just_confirmed or
               self._assist.state == SpeedLimitAssistState.preActive or
               not bool(getattr(sm["talosState"], "enabled", False)) or target <= 0)
      cruise_speed = v_cruise + v_cruise_diff
      above_limit = cruise_speed > target + offset + 1e-3
      if reset or (self.override_slc and not above_limit):
        self.reset_override(sm)
      elif above_limit:
        driver_increase = new_request and gesture_id != self._blocked_override_gesture and request_speed > target + offset + 1e-3
        gas_override = sm["carState"].gasPressed and v_ego > target + offset
        self.override_slc = self.override_slc or driver_increase or gas_override
        self.overridden_speed = cruise_speed if self.override_slc else 0.0
      self._last_override_request_id = request_id
      self._override_limit = limit
      return

    if mode_changed:
      self.reset_override(sm)

    self.override_slc = self.overridden_speed > target + offset > 0
    self.override_slc |= sm["carState"].gasPressed and v_ego > target + offset > 0
    self.override_slc &= bool(getattr(sm["talosState"], "enabled", False))

    if self.override_slc:
      if slc_params.get("speed_limit_controller_override_manual", False):
        if sm["carState"].gasPressed:
          self.overridden_speed = max(v_ego + v_ego_diff, self.overridden_speed)
        self.overridden_speed = float(np.clip(self.overridden_speed, target + offset, v_cruise + v_cruise_diff))
    else:
      self.overridden_speed = 0.0


CRUISING_SPEED = 7
SLC_PARAMS_REFRESH_S = 0.2


class SLCVCruise:

  def __init__(self):
    self.params = Params()

    self.slc = SpeedLimitController(self.params)
    self.slc_offset = 0
    self.slc_pending_offset = 0.0
    self.slc_target = 0
    self.slc_source = "None"
    self.slc_unconfirmed = 0
    self.slc_overridden_speed = 0
    self.slc_active_target = 0
    self.slc_active_source = "None"
    self._user_max_speed = 0.0
    self.pending_events = []
    self._slc_params_cache = None
    self._slc_params_read_t = 0.0

  @property
  def assist_state(self):
    return getattr(self.slc, 'assist_state', None)

  @property
  def slc_a_target(self):
    return float(getattr(self.slc, 'output_a_target', 0.0))

  def _get_slc_params(self):
    now = time.monotonic()
    if self._slc_params_cache is None or now - self._slc_params_read_t >= SLC_PARAMS_REFRESH_S:
      self._slc_params_cache = self._read_slc_params()
      self._slc_params_read_t = now
    return self._slc_params_cache

  def _read_slc_params(self):
    def get_param_bool(key, default=False):
      value = self.params.get_bool(key)
      return value if value is not None else default

    def get_param_float(key, default=0.0):
      value = self.params.get(key, return_default=True)
      if value is None:
        return default
      if isinstance(value, bytes):
        try:
          return float(value.decode('utf-8'))
        except (ValueError, AttributeError):
          return default
      return float(value)

    def get_param_str(key, default=""):
      value = self.params.get(key, return_default=True)
      if value is None:
        return default
      if isinstance(value, bytes):
        return value.decode('utf-8')
      return str(value)

    slc_policy = int(get_param_str("SLCPolicy", "1"))

    override_method = int(get_param_str("SLCOverrideMethod", "0"))
    override_manual = (override_method == 0)
    override_set_speed = (override_method == 1)

    speed_limit_mode = int(get_param_str("IQSpeedAssistMode", "1"))
    return {
      "speed_limit_controller": speed_limit_mode == 3,
      "show_speed_limits": speed_limit_mode not in (0, 3),
      "slc_policy": slc_policy,
      "slc_auto_confirm": get_param_bool("SLCAutoConfirm"),
      "speed_limit_confirmation_higher": get_param_bool("SpeedLimitConfirmationHigher"),
      "speed_limit_confirmation_lower": get_param_bool("SpeedLimitConfirmationLower"),
      "map_speed_lookahead_higher": get_param_float("MapSpeedLookaheadHigher", 5.0),
      "map_speed_lookahead_lower": get_param_float("MapSpeedLookaheadLower", 5.0),
      "slc_fallback_set_speed": get_param_bool("SLCFallbackSetSpeed"),
      "slc_fallback_previous_speed_limit": get_param_bool("SLCFallbackPreviousSpeedLimit"),
      "speed_limit_controller_override_manual": override_manual,
      "speed_limit_controller_override_set_speed": override_set_speed,
      "slc_online_filler": get_param_bool("SLCOnlineFiller"),
      "is_metric": get_param_bool("IsMetric"),
    }

  def update(self, apply_enabled, now, time_validated, v_cruise, v_ego, sm, v_ego_is_true=False):
    slc_params = self._get_slc_params()
    controller_enabled = slc_params["speed_limit_controller"]
    is_metric = slc_params["is_metric"]
    v_cruise_cluster = max(sm["carState"].vCruiseCluster * CV.KPH_TO_MS, v_cruise)
    v_cruise_diff = v_cruise_cluster - v_cruise

    v_ego_cluster = v_ego if v_ego_is_true else max(sm["carState"].vEgoCluster, v_ego)
    v_ego_diff = v_ego_cluster - v_ego
    car_state_iq = sm["iqCarState"]
    dashboard_speed_limit = car_state_iq.speedLimit if hasattr(car_state_iq, "speedLimit") else 0
    if apply_enabled:
      if self._user_max_speed <= 0.0:
        self._user_max_speed = v_cruise_cluster
      elif v_cruise_cluster > self._user_max_speed:
        self._user_max_speed = v_cruise_cluster
    else:
      self._user_max_speed = 0.0
    self.pending_events = []
    self.slc_offset = 0
    self.slc_pending_offset = 0.0
    self.slc_overridden_speed = 0
    if not controller_enabled:
      self.slc.reset_override(sm)
    if controller_enabled or slc_params["show_speed_limits"]:
      self.slc.update_limits(dashboard_speed_limit, now, time_validated, v_cruise, v_ego, sm, slc_params)
      if controller_enabled:
        self.pending_events = list(getattr(self.slc, 'pending_events', []))
        self.slc.update_override(v_cruise, v_cruise_diff, v_ego, v_ego_diff, sm, slc_params, is_metric)
        self.slc_offset = self.slc.get_offset(is_metric)
        self.slc_pending_offset = self.slc.get_pending_offset(is_metric)
        self.slc_overridden_speed = self.slc.overridden_speed
      self.slc_target = self.slc.target
      self.slc_source = self.slc.source
      self.slc_active_target = self.slc.active_target
      self.slc_active_source = self.slc.active_source
      self.slc_unconfirmed = self.slc.unconfirmed_speed_limit
    else:
      self.slc_target = 0
      self.slc_source = "None"
      self.slc_active_target = 0
      self.slc_active_source = "None"
      self.slc_unconfirmed = 0

    if controller_enabled and apply_enabled:
      slc_target_with_offset = max(self.slc_overridden_speed, self.slc_target + self.slc_offset)
      allow_auto_raise = not slc_params["speed_limit_confirmation_higher"]
      if self._user_max_speed > 0.0 and not allow_auto_raise:
        slc_target_with_offset = min(slc_target_with_offset, self._user_max_speed)
      slc_cruise_target = slc_target_with_offset - v_ego_diff

      if slc_cruise_target >= CRUISING_SPEED:
        if allow_auto_raise:
          v_cruise = slc_cruise_target
        else:
          v_cruise = min(v_cruise, slc_cruise_target)

    return v_cruise
