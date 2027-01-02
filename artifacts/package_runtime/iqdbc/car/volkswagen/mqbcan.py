from enum import Enum, auto

from iqdbc.car.crc import CRC8H2F


class ESPOverride(Enum):
  STOP = auto()
  START = auto()


def create_hca_steering_control(packer, bus, apply_torque, HCA_Status):
  values = {
    "HCA_01_Status_HCA": HCA_Status,
    "HCA_01_LM_Offset": abs(apply_torque),
    "HCA_01_LM_OffSign": 1 if apply_torque < 0 else 0,
    "HCA_01_Vib_Freq": 18,
    "HCA_01_Sendestatus": 1 if HCA_Status == 5 else 0,
    "EA_ACC_Wunschgeschwindigkeit": 327.36,
  }
  return packer.make_can_msg("HCA_01", bus, values)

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


def create_lka_hud_control(packer, bus, ldw_stock_values, lat_active, steering_pressed, hud_alert, hud_control, entering,
                          special_mode=False, special_active=False):
  values = {}
  if len(ldw_stock_values):
    values = {s: ldw_stock_values[s] for s in [
      "LDW_SW_Warnung_links",
      "LDW_SW_Warnung_rechts",
      "LDW_Seite_DLCTLC",
      "LDW_DLC",
      "LDW_TLC",
    ]}

  if entering:
    yellow_led = int(steering_pressed)
    green_led = int(not steering_pressed)
  else:
    yellow_led = 1 if lat_active and steering_pressed else 0
    green_led = 1 if lat_active and not steering_pressed else 0

  values.update({
    "LDW_Status_LED_gelb": yellow_led,
    "LDW_Status_LED_gruen": green_led,
    "LDW_Lernmodus_links": 3 if hud_control.leftLaneDepart else 1 + hud_control.leftLaneVisible,
    "LDW_Lernmodus_rechts": 3 if hud_control.rightLaneDepart else 1 + hud_control.rightLaneVisible,
    "LDW_Texte": hud_alert,
  })
  return packer.make_can_msg("LDW_02", bus, values)


def create_acc_buttons_control(packer, bus, gra_stock_values, cancel=False, resume=False, set_button=False):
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
    "GRA_Tip_Wiederaufnahme": resume,
  })

  return packer.make_can_msg("GRA_ACC_01", bus, values)


def acc_control_value(main_switch_on, long_active, cruiseOverride, accFaulted):
  if cruiseOverride:
    acc_control = 4
  elif long_active:
    acc_control = 3
  elif accFaulted:
    acc_control = 6
  elif main_switch_on:
    acc_control = 2
  else:
    acc_control = 0

  return acc_control


def acc_hud_status_value(main_switch_on, acc_faulted, longActive, longOverride):
  if longOverride:
    hud_status = 4
  elif longActive:
    hud_status = 3
  elif acc_faulted:
    hud_status = 6
  elif main_switch_on:
    hud_status = 2
  else:
    hud_status = 0
  return hud_status


def create_acc_accel_control(packer, bus, acc_type, accel, acc_control, stopping, starting, esp_hold, eBrakeActive,
                             esp_override=None, upper_jerk=4.0, lower_jerk=4.0, upper_control_limit=0.2, lower_control_limit=0.2):
  commands = []
  acc_enabled = acc_control in (3, 4)

  acc_06_values = {
    "ACC_Typ": acc_type,
    "ACC_Status_ACC": acc_control,
    "ACC_StartStopp_Info": acc_enabled,
    "ACC_Sollbeschleunigung_02": accel if acc_enabled else 3.01,
    "ACC_zul_Regelabw_unten": lower_control_limit if acc_enabled else 0,
    "ACC_zul_Regelabw_oben": upper_control_limit if acc_enabled else 0,
    "ACC_neg_Sollbeschl_Grad_02": lower_jerk if acc_enabled else 0,
    "ACC_pos_Sollbeschl_Grad_02": upper_jerk if acc_enabled else 0,
    "ACC_Anfahren": starting if acc_enabled else False,
    "ACC_Anhalten": stopping if acc_enabled else False,
  }
  commands.append(packer.make_can_msg("ACC_06", bus, acc_06_values))

  acc_07_starting = starting if esp_override is None else esp_override == ESPOverride.START
  acc_07_stopping = stopping if esp_override is None else esp_override == ESPOverride.STOP

  if acc_07_starting:
    acc_hold_type = 4
  elif esp_hold:
    acc_hold_type = 3
  elif acc_07_stopping:
    acc_hold_type = 1
  else:
    acc_hold_type = 0

  acc_07_values = {
    "ACC_Anhalteweg": 0.3 if acc_07_stopping and acc_enabled else 20.46,
    "ACC_Freilauf_Info": 2 if acc_enabled else 0,
    "ACC_Folgebeschl": 3.02,
    "ACC_Sollbeschleunigung_02": accel if acc_enabled else 3.01,
    "ACC_Anforderung_HMS": acc_hold_type if acc_enabled else 0,
    "ACC_Anfahren": acc_07_starting if acc_enabled else False,
    "ACC_Anhalten": acc_07_stopping if acc_enabled else False,
  }
  commands.append(packer.make_can_msg("ACC_07", bus, acc_07_values))

  return commands


def create_acc_hud_control(packer, bus, acc_hud_status, set_speed, lead_index, distanceBars, fcw_alert, leadVisible, unavailable, decel, d_unresponsive,
                           *, priority_boost, gap_selection_index=None):
  show_gap = gap_selection_index is not None and not fcw_alert
  priodisp = 0 if fcw_alert else 1 if priority_boost or show_gap else 2 if acc_hud_status in (3, 4) else 3
  leadDistanceBars = distanceBars + 1 if distanceBars in (1, 2, 3) else 2
  values = {
    "ACC_Status_Anzeige": acc_hud_status,
    "ACC_Wunschgeschw_02": set_speed if set_speed < 250 else 327.36,
    "ACC_Gesetzte_Zeitluecke": leadDistanceBars,
    "ACC_Anzeige_Zeitluecke": show_gap,
    "ACC_Optischer_Fahrerhinweis": 1 if fcw_alert else 0,
    "ACC_Display_Prio": priodisp,
    "ACC_Relevantes_Objekt": leadDistanceBars,
    "ACC_Abstandsindex": gap_selection_index if show_gap else lead_index if leadVisible else 0,
    "ACC_Akustik_02": fcw_alert,
  }

  return packer.make_can_msg("ACC_02", bus, values)


def create_aeb_control(packer, fcw_active, aeb_active, accel):
  values = {
    "AWV_Vorstufe": 0,
    "AWV1_Anf_Prefill": 0,
    "AWV1_HBA_Param": 0,
    "AWV2_Freigabe": 0,
    "AWV2_Ruckprofil": 0,
    "AWV2_Priowarnung": 0,
    "ANB_Notfallblinken": 0,
    "ANB_Teilbremsung_Freigabe": 0,
    "ANB_Zielbremsung_Freigabe": 0,
    "ANB_Zielbrems_Teilbrems_Verz_Anf": 0.0,
    "AWV_Halten": 0,
    "PCF_Time_to_collision": 0xFF,
  }

  return packer.make_can_msg("ACC_10", 0, values)


def create_aeb_hud(packer, aeb_supported, fcw_active):
  values = {
    "AWV_Texte": 5 if aeb_supported else 7,
    "AWV_Status_Anzeige": 1 if aeb_supported else 2,
  }

  return packer.make_can_msg("ACC_15", 0, values)


def crc_python(d, const: list[int] | None) -> int:
  crc = 0xFF
  for i in range(1, len(d)):
    crc ^= d[i]
    crc = CRC8H2F[crc]
  counter = d[1] & 0x0F
  if const:
    crc ^= const[counter]
    crc = CRC8H2F[crc]
  return crc ^ 0xFF


_crc_backend = crc_python


def set_crc_backend(backend) -> None:
  global _crc_backend
  _crc_backend = backend if backend is not None else crc_python


def volkswagen_mqb_meb_checksum(address: int, sig, d: bytearray, const: list[int] | None = None) -> int:
  if const is None:
    const = VOLKSWAGEN_MQB_MEB_CONSTANTS.get(address)
  return _crc_backend(d, const)


def volkswagen_mqb_meb_dyn_len_checksum(address: int, sig, d: bytearray, entry: dict | None = None) -> int:
  const = None
  if entry:
    d = d[:entry["length"]]
    const = entry["magic"]
  return volkswagen_mqb_meb_checksum(address, sig, d, const)


def volkswagen_mqb_meb_gen2_checksum(address: int, sig, d: bytearray) -> int:
  entry = VOLKSWAGEN_MQB_MEB_GEN2_CONSTANTS.get(address)
  if entry:
    checksum = volkswagen_mqb_meb_dyn_len_checksum(address, sig, d, entry)
    if checksum == d[0]:
      return checksum
  return volkswagen_mqb_meb_checksum(address, sig, d)


def xor_checksum(address: int, sig, d: bytearray, initial_value: int = 0) -> int:
  checksum = initial_value
  checksum_byte = sig.start_bit // 8
  for i in range(len(d)):
    if i != checksum_byte:
      checksum ^= d[i]
  return checksum


VOLKSWAGEN_MQB_MEB_CONSTANTS: dict[int, list[int]] = {
    0x40:  [0x40] * 16,
    0x86:  [0x86] * 16,
    0x9F:  [0xF5] * 16,
    0xAD:  [0x3F, 0x69, 0x39, 0xDC, 0x94, 0xF9, 0x14, 0x64,
            0xD8, 0x6A, 0x34, 0xCE, 0xA2, 0x55, 0xB5, 0x2C],
    0x0DB: [0x09, 0xFA, 0xCA, 0x8E, 0x62, 0xD5, 0xD1, 0xF0,
            0x31, 0xA0, 0xAF, 0xDA, 0x4D, 0x1A, 0x0A, 0x97],
    0xFC:  [0x77, 0x5C, 0xA0, 0x89, 0x4B, 0x7C, 0xBB, 0xD6,
            0x1F, 0x6C, 0x4F, 0xF6, 0x20, 0x2B, 0x43, 0xDD],
    0xFD:  [0xB4, 0xEF, 0xF8, 0x49, 0x1E, 0xE5, 0xC2, 0xC0,
            0x97, 0x19, 0x3C, 0xC9, 0xF1, 0x98, 0xD6, 0x61],
    0x101: [0xAA] * 16,
    0x102: [0xD7, 0x12, 0x85, 0x7E, 0x0B, 0x34, 0xFA, 0x16,
            0x7A, 0x25, 0x2D, 0x8F, 0x04, 0x8E, 0x5D, 0x35],
    0x106: [0x07] * 16,
    0x10B: [0x77, 0x5C, 0xA0, 0x89, 0x4B, 0x7C, 0xBB, 0xD6,
            0x1F, 0x6C, 0x4F, 0xF6, 0x20, 0x2B, 0x43, 0xDD],
    0x116: [0xAC] * 16,
    0x117: [0x16] * 16,
    0x120: [0xC4, 0xE2, 0x4F, 0xE4, 0xF8, 0x2F, 0x56, 0x81,
            0x9F, 0xE5, 0x83, 0x44, 0x05, 0x3F, 0x97, 0xDF],
    0x121: [0xE9, 0x65, 0xAE, 0x6B, 0x7B, 0x35, 0xE5, 0x5F,
            0x4E, 0xC7, 0x86, 0xA2, 0xBB, 0xDD, 0xEB, 0xB4],
    0x122: [0x37, 0x7D, 0xF3, 0xA9, 0x18, 0x46, 0x6D, 0x4D,
            0x3D, 0x71, 0x92, 0x9C, 0xE5, 0x32, 0x10, 0xB9],
    0x126: [0xDA] * 16,
    0x12B: [0x6A, 0x38, 0xB4, 0x27, 0x22, 0xEF, 0xE1, 0xBB,
            0xF8, 0x80, 0x84, 0x49, 0xC7, 0x9E, 0x1E, 0x2B],
    0x12E: [0xF8, 0xE5, 0x97, 0xC9, 0xD6, 0x07, 0x47, 0x21,
            0x66, 0xDD, 0xCF, 0x6F, 0xA1, 0x94, 0x74, 0x63],
    0x139: [0xED, 0x03, 0x1C, 0x13, 0xC6, 0x23, 0x78, 0x7A,
            0x8B, 0x40, 0x14, 0x51, 0xBF, 0x68, 0x32, 0xBA],
    0x13D: [0x20, 0xCA, 0x68, 0xD5, 0x1B, 0x31, 0xE2, 0xDA,
            0x08, 0x0A, 0xD4, 0xDE, 0x9C, 0xE4, 0x35, 0x5B],
    0x14C: [0x16, 0x35, 0x59, 0x15, 0x9A, 0x2A, 0x97, 0xB8,
            0x0E, 0x4E, 0x30, 0xCC, 0xB3, 0x07, 0x01, 0xAD],
    0x14D: [0x1A, 0x65, 0x81, 0x96, 0xC0, 0xDF, 0x11, 0x92,
            0xD3, 0x61, 0xC6, 0x95, 0x8C, 0x29, 0x21, 0xB5],
    0x187: [0x7F, 0xED, 0x17, 0xC2, 0x7C, 0xEB, 0x44, 0x21,
            0x01, 0xFA, 0xDB, 0x15, 0x4A, 0x6B, 0x23, 0x05],
    0x1A4: [0x69, 0xBB, 0x54, 0xE6, 0x4E, 0x46, 0x8D, 0x7B,
            0xEA, 0x87, 0xE9, 0xB3, 0x63, 0xCE, 0xF8, 0xBF],
    0x1AB: [0x13, 0x21, 0x9B, 0x6A, 0x9A, 0x62, 0xD4, 0x65,
            0x18, 0xF1, 0xAB, 0x16, 0x32, 0x89, 0xE7, 0x26],
    0x1F0: [0x2F, 0x3C, 0x22, 0x60, 0x18, 0xEB, 0x63, 0x76,
            0xC5, 0x91, 0x0F, 0x27, 0x34, 0x04, 0x7F, 0x02],
    0x20A: [0x9D, 0xE8, 0x36, 0xA1, 0xCA, 0x3B, 0x1D, 0x33,
            0xE0, 0xD5, 0xBB, 0x5F, 0xAE, 0x3C, 0x31, 0x9F],
    0x25D: [0xDA, 0x6B, 0x0E, 0xB2, 0x78, 0xBD, 0x5A, 0x81,
            0x7B, 0xD6, 0x41, 0x39, 0x76, 0xB6, 0xD7, 0x35],
    0x26B: [0xCE, 0xCC, 0xBD, 0x69, 0xA1, 0x3C, 0x18, 0x76,
            0x0F, 0x04, 0xF2, 0x3A, 0x93, 0x24, 0x19, 0x51],
    0x30C: [0x0F] * 16,
    0x30F: [0x0C] * 16,
    0x324: [0x27] * 16,
    0x3BE: [0x1F, 0x28, 0xC6, 0x85, 0xE6, 0xF8, 0xB0, 0x19,
            0x5B, 0x64, 0x35, 0x21, 0xE4, 0xF7, 0x9C, 0x24],
    0x3C0: [0xC3] * 16,
    0x3D5: [0xC5, 0x39, 0xC7, 0xF9, 0x92, 0xD8, 0x24, 0xCE,
            0xF1, 0xB5, 0x7A, 0xC4, 0xBC, 0x60, 0xE3, 0xD1],
    0x65D: [0xAC, 0xB3, 0xAB, 0xEB, 0x7A, 0xE1, 0x3B, 0xF7,
            0x73, 0xBA, 0x7C, 0x9E, 0x06, 0x5F, 0x02, 0xD9],
}


VOLKSWAGEN_MQB_MEB_GEN2_CONSTANTS: dict[int, dict] = {
  0x0DB: {"length": 42,
          "magic": [0x09, 0xFA, 0xCA, 0x8E, 0x62, 0xD5, 0xD1, 0xF0,
                    0x31, 0xA0, 0xAF, 0xDA, 0x4D, 0x1A, 0x0A, 0x97]},
  0xFC:  {"length": 60,
          "magic": [0x69, 0xDC, 0xF9, 0x64, 0x6A, 0xCE, 0x55, 0x2C,
                    0xC4, 0x38, 0x8F, 0xD1, 0xC6, 0x43, 0xB4, 0xB1]},
  0x102: {"length": 44,
          "magic": [0xD7, 0x12, 0x85, 0x7E, 0x0B, 0x34, 0xFA, 0x16,
                    0x7A, 0x25, 0x2D, 0x8F, 0x04, 0x8E, 0x5D, 0x35]},
  0x10B: {"length": 44,
          "magic": [0x2C, 0xB1, 0x1A, 0x75, 0xBB, 0x65, 0x79, 0x47,
                    0x81, 0x2B, 0xCC, 0x96, 0x17, 0xDB, 0xC0, 0x94]},
  0x13D: {"length": 28,
          "magic": [0x18, 0x71, 0x10, 0x8D, 0xD7, 0xAA, 0xB0, 0x78,
                    0xAC, 0x12, 0xAE, 0x0C, 0xDD, 0xF1, 0x85, 0x68]},
  0x139: {"length": 28,
          "magic": [0x96, 0x92, 0x95, 0xB5, 0x6E, 0xE3, 0xBD, 0xB4,
                    0xFA, 0xAE, 0xBE, 0xCB, 0xCF, 0xA5, 0x77, 0xEF]},
}
