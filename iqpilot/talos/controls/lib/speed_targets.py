"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import time
from datetime import UTC, datetime


from iqpilot.cereal import messaging, custom
from iqdbc.car import structs
from iqpilot.common.constants import CV
from iqpilot.common.params import Params
from iqpilot.common.true_speed import TrueSpeedFactor, car_key
from iqpilot.common.realtime import DT_MDL
from iqpilot.talos.car.cruise import V_CRUISE_MAX
from iqpilot.talos.controls.lib.stop_offset import CustomStopDistance
from iqpilot.talos.controls.lib.speed_limit_controller import SLCVCruise
from iqpilot.talos.talosd.iq_events import IQEvents

LongitudinalPlanSource = custom.IQPlan.LongitudinalPlanSource
SpeedLimitAssistState = custom.IQPlan.SpeedLimit.AssistState
SpeedLimitSource = custom.IQPlan.SpeedLimit.Source
NavProvider = custom.IQNavState.LongitudinalProvider
NavLongitudinalState = custom.IQNavState.LongitudinalState
SPEED_LIMIT_SOURCES = {"Dashboard": SpeedLimitSource.car, "Map Data": SpeedLimitSource.map, "Mapbox": SpeedLimitSource.map}


GPS_MONTH_MIN_MS = 1767225600000
GPS_MONTH_MAX_MS = 4102444800000


def gps_utc(sm):
  alive = getattr(sm, "alive", {})
  name = next((n for n in ("gpsLocationExternal", "gpsLocation") if alive.get(n, False)), None)
  if name is None or not getattr(sm[name], "hasFix", False):
    return None
  unix_ms = int(getattr(sm[name], "unixTimestampMillis", 0))
  return datetime.fromtimestamp(unix_ms // 1000, UTC) if GPS_MONTH_MIN_MS <= unix_ms < GPS_MONTH_MAX_MS else None


class SpeedTargets:
  def __init__(self, CP: structs.CarParams, CP_IQ: structs.IQCarParams, *, stop_offset_m=None):
    self.events_iq = IQEvents()
    self.custom_stop_distance = CustomStopDistance(distance=stop_offset_m)
    self.slimit = SLCVCruise()
    self.slimit.slc.passive = bool(getattr(CP, "passive", False))
    self.true_speed = TrueSpeedFactor(Params())
    self.true_speed_key = car_key(CP)
    self.true_speed_factor = None
    self.source = LongitudinalPlanSource.cruise
    self.e2e_alerts = EndToEndAlertEngine()
    self.output_v_target = 0.
    self.output_a_target = 0.
    self.speed_limit_last = 0.
    self.speed_limit_final_last = 0.
    self.speed_limit_source = SpeedLimitSource.none
    self.nav_engaged = False
    self.nav_provider = NavProvider.none
    self.nav_state = NavLongitudinalState.disabled
    self.nav_speed_target = 0.
    self.nav_accel_target = 0.
    self.nav_valid = False

  def update_targets(self, sm: messaging.SubMaster, v_ego: float, v_cruise: float) -> float:
    CS = sm['carState']
    v_cruise_cluster_kph = min(CS.vCruiseCluster, V_CRUISE_MAX)
    v_cruise_cluster = v_cruise_cluster_kph * CV.KPH_TO_MS
    slc_apply_enabled = bool(getattr(sm['talosState'], "enabled", False))

    nav_state = sm['iqNavState']
    self.nav_engaged = bool(getattr(nav_state, "longitudinalEngaged", False))
    self.nav_provider = getattr(nav_state, "longitudinalProvider", NavProvider.none)
    self.nav_state = getattr(nav_state, "longitudinalState", NavLongitudinalState.disabled)
    self.nav_speed_target = float(getattr(nav_state, "speedTarget", 0.0))
    self.nav_accel_target = float(getattr(nav_state, "accelTarget", 0.0))
    self.nav_valid = bool(getattr(nav_state, "valid", False) and self.nav_engaged)

    gps_now = gps_utc(sm)
    time_validated = gps_now is not None
    now = gps_now if time_validated else datetime.now()
    true_factor = self._update_true_speed(CS, v_ego)
    true_speed_kwargs = {"v_ego_is_true": True} if self.true_speed_factor is not None else {}
    slc_v_cruise = self.slimit.update(slc_apply_enabled, now, time_validated, v_cruise, v_ego * true_factor, sm, **true_speed_kwargs)
    display_speed_limit = self.slimit.slc_target if self.slimit.slc_target > 0 else self.slimit.slc_active_target
    display_source = self.slimit.slc_source if self.slimit.slc_source != "None" else self.slimit.slc_active_source

    if display_speed_limit > 0:
      self.speed_limit_last = display_speed_limit
      self.speed_limit_final_last = display_speed_limit + self.slimit.slc_offset
    elif display_source == "None":
      self.speed_limit_last = 0.0
      self.speed_limit_final_last = 0.0
    if v_cruise_cluster > 0 and self.speed_limit_final_last > 0:
      self.speed_limit_final_last = min(self.speed_limit_final_last, v_cruise_cluster)
    self.speed_limit_source = SPEED_LIMIT_SOURCES.get(display_source, SpeedLimitSource.none)

    targets = {
      LongitudinalPlanSource.cruise: v_cruise / true_factor,
      LongitudinalPlanSource.speedLimitAssist: slc_v_cruise / true_factor,
    }
    if self.nav_valid:
      targets[LongitudinalPlanSource.nav] = self.nav_speed_target

    self.source = min(targets, key=lambda k: targets[k])
    self.output_v_target = targets[self.source]
    return self.output_v_target

  def _update_true_speed(self, CS, v_ego: float) -> float:
    true_speed = getattr(self, "true_speed", None)
    if true_speed is None:
      self.true_speed_factor = None
      return 1.0
    true_speed.refresh(time.monotonic(), self.true_speed_key)
    self.true_speed_factor = true_speed.slewed(getattr(CS, "vEgo", v_ego), DT_MDL)
    return self.true_speed_factor or 1.0

  def update(self, sm: messaging.SubMaster) -> None:
    self.events_iq.clear()
    for event_name in getattr(self.slimit, 'pending_events', []):
      self.events_iq.add(event_name)
    self.custom_stop_distance.update(active=bool(getattr(sm["talosState"], "enabled", False)))
    self.e2e_alerts.update(sm, self.events_iq)
    if bool(getattr(sm["iqCarState"], "alcEntryRefused", False)):
      self.events_iq.add(custom.IQOnroadEvent.EventName.steeringAlcEntryRefused)
    elif bool(getattr(sm["iqCarState"], "alcOverrideAlert", False)):
      self.events_iq.add(custom.IQOnroadEvent.EventName.steeringOverrideReengageAlc)

  def publish_iq_plan(self, sm: messaging.SubMaster, pm: messaging.PubMaster) -> None:
    def fill_plan(plan_msg) -> None:
      plan_msg.longitudinalPlanSource = self.source
      plan_msg.vTarget = float(self.output_v_target)
      plan_msg.aTarget = float(self.output_a_target)
      plan_msg.events = self.events_iq.to_msg()

      nav_summary = plan_msg.iqNavState.nav
      nav_summary.engaged = self.nav_engaged
      nav_summary.provider = self.nav_provider
      nav_summary.state = self.nav_state
      nav_summary.speedTarget = float(self.nav_speed_target)
      nav_summary.accelTarget = float(self.nav_accel_target)
      nav_summary.valid = self.nav_valid

      speedLimit = plan_msg.speedLimit
      resolver = speedLimit.resolver
      speed_limit = float(self.slimit.slc_target if self.slimit.slc_target > 0 else self.slimit.slc_active_target)
      speed_limit_offset = float(self.slimit.slc_offset)
      pending_offset = float(getattr(self.slimit, "slc_pending_offset", 0.0))
      speed_limit_final = speed_limit + speed_limit_offset + pending_offset if speed_limit > 0 else 0.
      speed_limit_valid = speed_limit > 0.
      speed_limit_last_valid = self.speed_limit_last > 0.

      resolver.speedLimit = speed_limit
      resolver.speedLimitLast = float(self.speed_limit_last)
      resolver.speedLimitFinal = float(speed_limit_final)
      resolver.speedLimitFinalLast = float(self.speed_limit_final_last)
      resolver.speedLimitValid = speed_limit_valid
      resolver.speedLimitLastValid = speed_limit_last_valid
      resolver.speedLimitOffset = speed_limit_offset
      resolver.distToSpeedLimit = 0.
      resolver.source = self.speed_limit_source

      assist = speedLimit.assist
      slc_assist_state = self.slimit.assist_state
      assist.enabled = bool(self.slimit.slc_target > 0 or self.slimit.slc_unconfirmed > 0)
      assist.overridden = bool(self.slimit.slc_overridden_speed > 0)
      assist.active = self.source == LongitudinalPlanSource.speedLimitAssist and self.slimit.slc_target > 0
      if slc_assist_state is not None:
        assist.state = slc_assist_state
      elif not assist.enabled:
        assist.state = SpeedLimitAssistState.disabled
      elif self.slimit.slc_unconfirmed > 0:
        assist.state = SpeedLimitAssistState.preActive
      elif assist.active:
        assist.state = SpeedLimitAssistState.active
      else:
        assist.state = SpeedLimitAssistState.inactive
      assist.vTarget = float(self.output_v_target if assist.active else 255.)
      assist.aTarget = float(self.slimit.slc_a_target if assist.active else 0.)

      e2eAlerts = plan_msg.e2eAlerts
      e2eAlerts.pathOpen = self.e2e_alerts.path_alert
      e2eAlerts.leadPullaway = self.e2e_alerts.lead_alert

    valid = sm.all_checks(service_list=['carState', 'controlsState'])

    plan_iq_send = messaging.new_message('iqPlan')
    plan_iq_send.valid = valid
    fill_plan(plan_iq_send.iqPlan)
    pm.send('iqPlan', plan_iq_send)


PARAM_PATH = "EndToEndAlert"
PARAM_LEAD = "EndToEndLeadAlert"
PARAM_STRIDE_S = 2.0

SETTLE_S = 1.0
CONFIRM_S = 0.4
ROLL_MPS = 0.3

HORIZON_TAIL = 5
PATH_SPEED_MPS = 3.0

LEAD_QUEUE_M = 12.0
LEAD_SPEED_MPS = 1.0
LEAD_GAP_M = 0.5


class _Confirm:
  def __init__(self):
    self.clear()

  def clear(self) -> None:
    self._held = 0.0
    self._spent = False

  def poll(self, holds: bool) -> bool:
    if self._spent:
      return False
    self._held = self._held + DT_MDL if holds else 0.0
    if self._held < CONFIRM_S:
      return False
    self._spent = True
    return True


class EndToEndAlertEngine:
  def __init__(self):
    self._params = Params()
    self._elapsed_since_read = PARAM_STRIDE_S
    self.path_enabled = self.lead_enabled = False
    self.path_alert = self.lead_alert = False
    self._path_confirm = _Confirm()
    self._lead_confirm = _Confirm()
    self._stopped_seconds = 0.0
    self._closest_lead = float('inf')

  def _refresh_params(self) -> None:
    self._elapsed_since_read += DT_MDL
    if self._elapsed_since_read < PARAM_STRIDE_S:
      return
    self._elapsed_since_read = 0.0
    self.path_enabled = self._params.get_bool(PARAM_PATH)
    self.lead_enabled = self._params.get_bool(PARAM_LEAD)

  @staticmethod
  def _horizon_speed(model) -> float:
    samples = model.velocity.x
    count = len(samples)
    if count < HORIZON_TAIL:
      return 0.0
    return sum(samples[i] for i in range(count - HORIZON_TAIL, count)) / HORIZON_TAIL

  def update(self, sm: messaging.SubMaster, iq_events: IQEvents) -> None:
    self._refresh_params()
    self.path_alert = self.lead_alert = False

    cs = sm['carState']
    stopped = cs.standstill or abs(cs.vEgo) < ROLL_MPS
    if not stopped or cs.gasPressed or sm['talosState'].enabled or cs.cruiseState.enabled:
      self._stopped_seconds = 0.0
      self._closest_lead = float('inf')
      self._path_confirm.clear()
      self._lead_confirm.clear()
      return

    lead = sm['radarState'].leadOne
    self._stopped_seconds += DT_MDL
    if lead.status:
      self._closest_lead = min(self._closest_lead, lead.dRel)
    if self._stopped_seconds < SETTLE_S:
      return

    if self.path_enabled and not lead.status:
      self.path_alert = self._path_confirm.poll(self._horizon_speed(sm['modelV2']) > PATH_SPEED_MPS)
    elif self.lead_enabled and lead.status and self._closest_lead < LEAD_QUEUE_M:
      pulling = lead.vLead > LEAD_SPEED_MPS and lead.dRel - self._closest_lead > LEAD_GAP_M
      self.lead_alert = self._lead_confirm.poll(pulling)

    if self.path_alert or self.lead_alert:
      iq_events.add(custom.IQOnroadEvent.EventName.e2eChime)
