from iqdbc.car.volkswagen.mebutils import map_speed_to_acc_tempolimit
from iqdbc.car.volkswagen.values import VolkswagenFlags
from iqdbc.car.volkswagen.speed_limit_manager import PSD_TYPE_CURV_SPEED
from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car import structs

ACCEL_INACTIVE = 3.01
ACCEL_OVERRIDE = 0.00

ACC_CTRL_ERROR    = 6
ACC_CTRL_OVERRIDE = 4
ACC_CTRL_ACTIVE   = 3
ACC_CTRL_ENABLED  = 2
ACC_CTRL_DISABLED = 0

ACC_HMS_RAMP_RELEASE = 5
ACC_HMS_RELEASE      = 4
ACC_HMS_HOLD         = 1
ACC_HMS_NO_REQUEST   = 0
ACC_HMS_RAMP_FRAMES  = 5
ACC_HMS_RELEASE_SPEED = 5 * CV.KPH_TO_MS

TA_REQUEST_ENABLE = 4

ACC_HUD_ERROR    = 6
ACC_HUD_OVERRIDE = 4
ACC_HUD_ACTIVE   = 3
ACC_HUD_ENABLED  = 2
ACC_HUD_DISABLED = 0

  
def create_steering_control(packer, bus, apply_curvature, lkas_enabled, power):
  values = {
    "Curvature": abs(apply_curvature),
    "Curvature_VZ": 1 if apply_curvature > 0 and lkas_enabled else 0,
    "Power": power if lkas_enabled else 0,
    "RequestStatus": 4 if lkas_enabled else 2,
    "HighSendRate": lkas_enabled,
  }
  return packer.make_can_msg("HCA_03", bus, values)


def create_eps_update(packer, bus, eps_stock_values, ea_simulated_torque):
  values = {s: eps_stock_values[s] for s in [
    "COUNTER",
    "EPS_Lenkungstyp",
    "EPS_Berechneter_LW",
    "EPS_VZ_BLW",
    "EPS_HCA_Status",
  ]}

  values.update({
    "EPS_Lenkmoment": abs(ea_simulated_torque),
    "EPS_VZ_Lenkmoment": 1 if ea_simulated_torque < 0 else 0,
  })

  return packer.make_can_msg("LH_EPS_03", bus, values)


def create_blinker_control(packer, bus, ea_hud_stock_values, ea_control_stock_values, left_blinker, right_blinker, hide_error, counter=None):
  values = {s: ea_hud_stock_values[s] for s in [
    "COUNTER",
    "EA_Texte",
    "ACF_Lampe_Hands_Off",
    "EA_Infotainment_Anf",
    "EA_Tueren_Anf",
    "EA_Innenraumlicht_Anf",
    "zFAS_Warnblinken",
    "STP_Primaeranz",
    "EA_Bremslichtblinken",
    "EA_Blinken",
    "EA_Unknown",
  ]}

  if counter is not None:
    values["COUNTER"] = counter

  if ea_hud_stock_values["EA_Blinken"] == 0:
    values.update({
      "EA_Blinken": 1 if left_blinker else (2 if right_blinker else ea_hud_stock_values["EA_Blinken"]),
    })

  if hide_error and ea_control_stock_values["EA_Funktionsstatus"] in (0, 1, 7, 8):
    values.update({
      "EA_Texte": 0,
      "EA_Unknown": 1,
    })

  return packer.make_can_msg("EA_02", bus, values)


def create_lka_hud_control(packer, bus, ldw_stock_values, lat_active, steering_pressed, hud_alert, hud_control, sound_alert):
  display_mode = 1 if lat_active else 0
  
  values = {}
  if len(ldw_stock_values):
    values = {s: ldw_stock_values[s] for s in [
      "LDW_SW_Warnung_links",
      "LDW_SW_Warnung_rechts",
      "LDW_Seite_DLCTLC",
      "LDW_DLC",
      "LDW_TLC",
    ]}

  values.update({
    "LDW_Gong": sound_alert,
    "LDW_Status_LED_gelb": 1 if lat_active and steering_pressed else 0,
    "LDW_Status_LED_gruen": 1 if lat_active and not steering_pressed else 0,
    "LDW_Lernmodus_links": 3 + display_mode if hud_control.leftLaneDepart else 1 + hud_control.leftLaneVisible + display_mode,
    "LDW_Lernmodus_rechts": 3 + display_mode if hud_control.rightLaneDepart else 1 + hud_control.rightLaneVisible + display_mode,
    "LDW_Texte": hud_alert,
  })
  return packer.make_can_msg("LDW_02", bus, values)
  

def create_acc_buttons_control(packer, bus, gra_stock_values, cancel=False, resume=False, up=False, down=False, set_button=False):
  values = {s: gra_stock_values[s] for s in [
    "GRA_Hauptschalter",
    "GRA_Typ_Hauptschalter",
    "GRA_Codierung",
    "GRA_Tip_Stufe_2",
    "GRA_ButtonTypeInfo",
  ]}

  values.update({
    "COUNTER": (gra_stock_values["COUNTER"] + 1) % 16,
    "GRA_Abbrechen": cancel,
    "GRA_Tip_Wiederaufnahme": resume or up,
    "GRA_Tip_Setzen": down,
  })
  return packer.make_can_msg("GRA_ACC_01", bus, values)


def create_capacitive_wheel_touch(packer, bus, lat_active, klr_stock_values):
  values = {s: klr_stock_values[s] for s in [
    "COUNTER",
    "KLR_Touchintensitaet_1",
    "KLR_Touchintensitaet_2",
    "KLR_Touchintensitaet_3",
    "KLR_Touchauswertung",
  ]}

  if lat_active:
    values.update({
      "COUNTER": (klr_stock_values["COUNTER"] + 1) % 16,
      "KLR_Touchintensitaet_1": 80,
      "KLR_Touchintensitaet_2": 200,
      "KLR_Touchintensitaet_3": 10,
      "KLR_Touchauswertung": 10,
    })
  return packer.make_can_msg("KLR_01", bus, values)
  

def acc_control_value(main_switch_on, acc_faulted, long_active, override):

  if acc_faulted:
    acc_control = ACC_CTRL_ERROR
  elif long_active:
    if override:
      acc_control = ACC_CTRL_OVERRIDE
    else:
      acc_control = ACC_CTRL_ACTIVE
  elif main_switch_on:
    acc_control = ACC_CTRL_ENABLED
  else:
    acc_control = ACC_CTRL_DISABLED

  return acc_control


def acc_starting(long_active, long_control_state, accel, esp_hold, v_ego, override):
  return (long_active and not override and accel > 0.0
          and long_control_state == structs.CarControl.Actuators.LongControlState.pid
          and (esp_hold or v_ego < 0.25))


def meb_acc_hold_type(acc_faulted, enabled, starting, stopping, esp_hold, override, override_begin, disabling):
  if acc_faulted:
    return ACC_HMS_NO_REQUEST
  if not enabled:
    return ACC_HMS_RAMP_RELEASE if disabling else ACC_HMS_NO_REQUEST
  if override:
    return ACC_HMS_RAMP_RELEASE if override_begin else ACC_HMS_NO_REQUEST
  if starting:
    return ACC_HMS_RELEASE
  return ACC_HMS_HOLD if stopping or esp_hold else ACC_HMS_NO_REQUEST


def acc_hold_type(main_switch_on, acc_faulted, long_active, starting, stopping, esp_hold, v_ego,
                  prev_acc_hold_type, ramp_counter):
  active = long_active and not acc_faulted

  if not active:
    if ramp_counter > 0:
      acc_hold_type = ACC_HMS_RAMP_RELEASE
      ramp_counter -= 1
    else:
      acc_hold_type = ACC_HMS_NO_REQUEST
  else:
    was_active = ramp_counter == ACC_HMS_RAMP_FRAMES
    ramp_counter = ACC_HMS_RAMP_FRAMES

    if stopping:
      acc_hold_type = ACC_HMS_HOLD
    elif starting:
      acc_hold_type = ACC_HMS_RELEASE
    else:
      releasing = was_active and prev_acc_hold_type in (ACC_HMS_HOLD, ACC_HMS_RELEASE, ACC_HMS_RAMP_RELEASE)
      if releasing and v_ego < ACC_HMS_RELEASE_SPEED:
        acc_hold_type = ACC_HMS_RAMP_RELEASE
      else:
        acc_hold_type = ACC_HMS_NO_REQUEST

  return acc_hold_type, ramp_counter


def create_acc_accel_control(packer, bus, CP, acc_type, acc_enabled, upper_jerk, lower_jerk, upper_control_limit, lower_control_limit,
                             accel, acc_control, acc_hold_type, stopping, starting, esp_hold, speed, override, travel_assist_available,
                             ta_stock_values=None):
  commands = []

  terminal_rollout = 0.5 if CP.flags & VolkswagenFlags.MQB_EVO else 0

  full_stop          = stopping and esp_hold
  full_stop_no_start = esp_hold and not starting
  actually_stopping  = stopping and not esp_hold

  if acc_enabled:
    if override:
      acceleration = ACCEL_OVERRIDE
    elif full_stop:
      acceleration = ACCEL_INACTIVE
    else:
      acceleration = accel
  else:
    acceleration = ACCEL_INACTIVE
  
  values = {
    "ACC_Typ":                    acc_type,
    "ACC_Status_ACC":             acc_control,
    "ACC_StartStopp_Info":        acc_enabled,
    "ACC_Sollbeschleunigung_02":  acceleration,
    "ACC_zul_Regelabw_unten":     lower_control_limit if acc_control in (ACC_CTRL_ACTIVE, ACC_CTRL_OVERRIDE) and not full_stop_no_start else 0,
    "ACC_zul_Regelabw_oben":      upper_control_limit if acc_control in (ACC_CTRL_ACTIVE, ACC_CTRL_OVERRIDE) and not full_stop_no_start else 0,
    "ACC_neg_Sollbeschl_Grad_02": lower_jerk if acc_control in (ACC_CTRL_ACTIVE, ACC_CTRL_OVERRIDE) and not full_stop_no_start else 0,
    "ACC_pos_Sollbeschl_Grad_02": upper_jerk if acc_control in (ACC_CTRL_ACTIVE, ACC_CTRL_OVERRIDE) and not full_stop_no_start else 0,
    "ACC_Anfahren":               starting,
    "ACC_Anhalten":               1 if actually_stopping else 0,
    "ACC_Anhalteweg":             terminal_rollout if actually_stopping else 20.46,
    "ACC_Anforderung_HMS":        acc_hold_type,
    "ACC_AKTIV_regelt":           1 if acc_control == ACC_CTRL_ACTIVE else 0,
    "Speed":                      speed,
    "SET_ME_0XFE":                0xFE,
    "SET_ME_0X1":                 0x1,
    "SET_ME_0X9":                 0x9,
  }

  if CP.flags & VolkswagenFlags.MEB_GEN2:
    values.update({
      "SET_ME_0x2FE": 0x2FE,
    })

  commands.append(packer.make_can_msg("ACC_18", bus, values))

  if travel_assist_available:
    values_ta = {
       "Travel_Assist_Status":    4 if acc_enabled else 2,
       "Travel_Assist_Request":   0,
       "Travel_Assist_Available": 1,
    }
    if ta_stock_values is not None:
      values_ta["Travel_Assist_Press_Ack"] = ta_stock_values["Travel_Assist_Press_Ack"]
      values_ta["Travel_Assist_Request"] = TA_REQUEST_ENABLE if ta_stock_values["Travel_Assist_Request"] == TA_REQUEST_ENABLE else 0

    commands.append(packer.make_can_msg("TA_01", bus, values_ta))

  return commands


def acc_hud_status_value(main_switch_on, acc_faulted, long_active, override):

  if acc_faulted:
    acc_hud_control = ACC_HUD_ERROR
  elif long_active:
    if override:
      acc_hud_control = ACC_HUD_OVERRIDE
    else:
      acc_hud_control = ACC_HUD_ACTIVE
  elif main_switch_on:
    acc_hud_control = ACC_HUD_ENABLED
  else:
    acc_hud_control = ACC_HUD_DISABLED

  return acc_hud_control


def acc_hud_event(acc_hud_control, esp_hold, speed_limit_predicative, speed_limit_predicative_type, speed_limit):
  acc_event = 0
  
  if esp_hold and acc_hud_control == ACC_HUD_ACTIVE:
    acc_event = 3
  elif acc_hud_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) and speed_limit_predicative:
    if speed_limit_predicative_type == PSD_TYPE_CURV_SPEED:
      acc_event = 6
    else:
      acc_event = 4
  elif acc_hud_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) and speed_limit:
    acc_event = 5

  return acc_event
  

def get_desired_gap(distance_bars, desired_gap, current_gap_signal):
  gap = 0
  
  if distance_bars == current_gap_signal:
    gap = desired_gap 

  return gap


def create_acc_hud_control(packer, bus, acc_control, set_speed, lead_visible, distance_bars, show_distance_bars, esp_hold, distance, desired_gap, fcw_alert, acc_event, speed_limit):

  values = {
    "ACC_Status_ACC":                acc_control,
    "ACC_Tempolimit":                map_speed_to_acc_tempolimit(speed_limit) if acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 0,
    "ACC_Wunschgeschw_02":           set_speed if set_speed < 250 else 327.36,
    "ACC_Gesetzte_Zeitluecke":       distance_bars,
    "ACC_Display_Prio":              0 if fcw_alert and acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 1,
    "ACC_Optischer_Fahrerhinweis":   1 if fcw_alert and acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 0,
    "ACC_Akustischer_Fahrerhinweis": 3 if fcw_alert and acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 0,
    "ACC_Texte_Zusatzanz_02":        11 if fcw_alert and acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 0,
    "ACC_Abstandsindex_02":          569,
    "ACC_EGO_Fahrzeug":              2 if fcw_alert and acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else (1 if acc_control == ACC_HUD_ACTIVE else 0),
    "Lead_Type_Detected":            1 if lead_visible else 0,
    "Lead_Type":                     3 if lead_visible else 0,
    "Lead_Distance":                 distance if lead_visible else 0,
    "ACC_Enabled":                   1 if acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 0,
    "ACC_Standby_Override":          1 if acc_control != ACC_HUD_ACTIVE else 0,
    "Street_Color":                  1 if acc_control in (ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 0,
    "Lead_Brightness":               3 if acc_control == ACC_HUD_ACTIVE else 0,
    "ACC_Events":                    acc_event,
    "ACC_Event_Wunschgeschw":        speed_limit * CV.MS_TO_KPH,
    "Zeitluecke_1":                  get_desired_gap(distance_bars, desired_gap, 1),
    "Zeitluecke_2":                  get_desired_gap(distance_bars, desired_gap, 2),
    "Zeitluecke_3":                  get_desired_gap(distance_bars, desired_gap, 3),
    "Zeitluecke_4":                  get_desired_gap(distance_bars, desired_gap, 4),
    "Zeitluecke_5":                  get_desired_gap(distance_bars, desired_gap, 5),
    "Zeitluecke_Farbe":              1 if acc_control in (ACC_HUD_ENABLED, ACC_HUD_ACTIVE, ACC_HUD_OVERRIDE) else 0,
    "ACC_Anzeige_Zeitluecke":        show_distance_bars if acc_control != ACC_HUD_DISABLED else 0,
    "SET_ME_0X1":                    0x1,
    "SET_ME_0X6A":                   0x6A,
    "SET_ME_0XFFFF":                 0xFFFF,
    "SET_ME_0X7FFF":                 0x7FFF,
  }

  return packer.make_can_msg("MEB_ACC_01", bus, values)


def create_ea_control(packer, bus):
  values = {
    "EA_Funktionsstatus": 1,
    "EA_Sollbeschleunigung": 2046,
  }

  return packer.make_can_msg("EA_01", bus, values)


def create_ea_hud(packer, bus):
  values = {
    "EA_Unknown": 1,
  }

  return packer.make_can_msg("EA_02", bus, values)


def create_aeb_control(packer, bus, CP):
  values = {
    "SET_ME_63":    63,
    "SET_ME_30":    30,
    "SET_ME_127":   127,
    "SET_ME_127_2": 127,
    "SET_ME_63_2":  63,
    "SET_ME_15_1":  15,
    "SET_ME_255":   255,
    "SET_ME_1023":  1023,
    "SET_ME_1":     1,
  }
  if CP.flags & VolkswagenFlags.MQB_EVO:
    values.update({"SET_ME_1_2": 1})
  return packer.make_can_msg("AWV_03", bus, values)


def create_aeb_hud(packer, bus, disabled):
  values = {
    "AWV_Enabled": not disabled,
    "AWV_Init":    1,
    "SET_ME_1":    1,
    "SET_ME_511":  511,
  }
  return packer.make_can_msg("MEB_AWV_01", bus, values)


def create_radar_objects(packer, bus):
  return packer.make_can_msg("MEB_Distance_01", bus, {})
