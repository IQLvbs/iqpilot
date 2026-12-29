from iqdbc.car import CanBusBase, structs

HUDControl = structs.CarControl.HUDControl


class CanBus(CanBusBase):
  def __init__(self, CP=None, fingerprint=None) -> None:
    super().__init__(CP, fingerprint)

  @property
  def main(self) -> int:
    return self.offset

  @property
  def radar(self) -> int:
    return self.offset + 1

  @property
  def camera(self) -> int:
    return self.offset + 2


def calculate_lat_ctl2_checksum(mode: int, counter: int, dat: bytearray) -> int:
  curvature = (dat[2] << 3) | ((dat[3]) >> 5)
  curvature_rate = (dat[6] << 3) | ((dat[7]) >> 5)
  path_angle = ((dat[3] & 0x1F) << 6) | ((dat[4]) >> 2)
  path_offset = ((dat[4] & 0x3) << 8) | dat[5]

  checksum = mode + counter
  for sig_val in (curvature, curvature_rate, path_angle, path_offset):
    checksum += sig_val + (sig_val >> 8)

  return 0xFF - (checksum & 0xFF)


def create_lka_msg(packer, CAN: CanBus):

  return packer.make_can_msg("Lane_Assist_Data1", CAN.main, {})


def create_lat_ctl_msg(packer, CAN: CanBus, lat_active: bool, path_offset: float, path_angle: float, curvature: float,
                       curvature_rate: float):

  values = {
    "LatCtlRng_L_Max": 0,
    "HandsOffCnfm_B_Rq": 0,
    "LatCtl_D_Rq": 1 if lat_active else 0,
    "LatCtlRampType_D_Rq": 0,
    "LatCtlPrecision_D_Rq": 1,
    "LatCtlPathOffst_L_Actl": path_offset,
    "LatCtlPath_An_Actl": path_angle,
    "LatCtlCurv_NoRate_Actl": curvature_rate,
    "LatCtlCurv_No_Actl": curvature,
  }
  return packer.make_can_msg("LateralMotionControl", CAN.main, values)


def create_lat_ctl2_msg(packer, CAN: CanBus, mode: int, path_offset: float, path_angle: float, curvature: float,
                        curvature_rate: float, counter: int):

  values = {
    "LatCtl_D2_Rq": mode,
    "LatCtlRampType_D_Rq": 0,
    "LatCtlPrecision_D_Rq": 1,
    "LatCtlPathOffst_L_Actl": path_offset,
    "LatCtlPath_An_Actl": path_angle,
    "LatCtlCurv_No_Actl": curvature,
    "LatCtlCrv_NoRate2_Actl": curvature_rate,
    "HandsOffCnfm_B_Rq": 0,
    "LatCtlPath_No_Cnt": counter,
    "LatCtlPath_No_Cs": 0,
  }

  dat = packer.make_can_msg("LateralMotionControl2", 0, values)[1]
  values["LatCtlPath_No_Cs"] = calculate_lat_ctl2_checksum(mode, counter, dat)

  return packer.make_can_msg("LateralMotionControl2", CAN.main, values)


def create_acc_msg(packer, CAN: CanBus, long_active: bool, gas: float, accel: float, stopping: bool, brake_request, v_ego_kph: float):
  values = {
    "AccBrkTot_A_Rq": accel,
    "Cmbb_B_Enbl": 1 if long_active else 0,
    "AccPrpl_A_Rq": gas,
    "AccPrpl_A_Pred": -5.0,
    "AccResumEnbl_B_Rq": 1 if long_active else 0,
    "AccVeh_V_Trg": v_ego_kph,
    "AccBrkPrchg_B_Rq": 1 if brake_request else 0,
    "AccBrkDecel_B_Rq": 1 if brake_request else 0,
    "AccStopStat_B_Rq": 1 if stopping else 0,
  }
  return packer.make_can_msg("ACCDATA", CAN.main, values)


def create_acc_ui_msg(packer, CAN: CanBus, CP, main_on: bool, enabled: bool, fcw_alert: bool, standstill: bool,
                      show_distance_bars: bool, hud_control, stock_values: dict):

  if enabled:
    if hud_control.leftLaneDepart:
      status = 3
    elif hud_control.rightLaneDepart:
      status = 4
    else:
      status = 2
  elif main_on:
    if hud_control.leftLaneDepart:
      status = 5
    elif hud_control.rightLaneDepart:
      status = 6
    else:
      status = 1
  else:
    status = 0

  values = {s: stock_values[s] for s in [
    "HaDsply_No_Cs",
    "HaDsply_No_Cnt",
    "AccStopStat_D_Dsply",
    "AccTrgDist2_D_Dsply",
    "AccStopRes_B_Dsply",
    "TjaWarn_D_Rq",
    "TjaMsgTxt_D_Dsply",
    "IaccLamp_D_Rq",
    "AccMsgTxt_D2_Rq",
    "FcwDeny_B_Dsply",
    "FcwMemStat_B_Actl",
    "AccTGap_B_Dsply",
    "CadsAlignIncplt_B_Actl",
    "AccFllwMde_B_Dsply",
    "CadsRadrBlck_B_Actl",
    "CmbbPostEvnt_B_Dsply",
    "AccStopMde_B_Dsply",
    "FcwMemSens_D_Actl",
    "FcwMsgTxt_D_Rq",
    "AccWarn_D_Dsply",
    "FcwVisblWarn_B_Rq",
    "FcwAudioWarn_B_Rq",
    "AccTGap_D_Dsply",
    "AccMemEnbl_B_RqDrv",
    "FdaMem_B_Stat",
  ]}

  values.update({
    "Tja_D_Stat": status,
  })

  if CP.openpilotLongitudinalControl:
    values.update({
      "AccStopStat_D_Dsply": 2 if standstill else 0,
      "AccMsgTxt_D2_Rq": 0,
      "AccTGap_B_Dsply": 1 if show_distance_bars else 0,
      "AccFllwMde_B_Dsply": 1 if hud_control.leadVisible else 0,
      "AccStopMde_B_Dsply": 1 if standstill else 0,
      "AccWarn_D_Dsply": 0,
      "AccTGap_D_Dsply": hud_control.leadDistanceBars,
    })

  if fcw_alert:
    values["FcwVisblWarn_B_Rq"] = 1

  return packer.make_can_msg("ACCDATA_3", CAN.main, values)


def create_lkas_ui_msg(packer, CAN: CanBus, main_on: bool, enabled: bool, steer_alert: bool, hud_control,
                       stock_values: dict):

  if enabled:
    lines = 0
    if hud_control.leftLaneDepart:
      lines += 4
    elif hud_control.leftLaneVisible:
      lines += 1
    if hud_control.rightLaneDepart:
      lines += 20
    elif hud_control.rightLaneVisible:
      lines += 5
  elif main_on:
    lines = 0
  else:
    if hud_control.leftLaneDepart:
      lines = 3
    elif hud_control.rightLaneDepart:
      lines = 15
    else:
      lines = 30

  hands_on_wheel_dsply = 1 if steer_alert else 0

  values = {s: stock_values[s] for s in [
    "FeatConfigIpmaActl",
    "FeatNoIpmaActl",
    "PersIndexIpma_D_Actl",
    "AhbcRampingV_D_Rq",
    "LaDenyStats_B_Dsply",
    "CamraDefog_B_Req",
    "CamraStats_D_Dsply",
    "DasAlrtLvl_D_Dsply",
    "DasStats_D_Dsply",
    "DasWarn_D_Dsply",
    "AhbHiBeam_D_Rq",
    "Passthru_63",
    "Passthru_48",
  ]}

  values.update({
    "LaActvStats_D_Dsply": lines,
    "LaHandsOff_D_Dsply": hands_on_wheel_dsply,
  })
  return packer.make_can_msg("IPMA_Data", CAN.main, values)


def create_button_msg(packer, bus: int, stock_values: dict, cancel=False, resume=False, tja_toggle=False):

  values = {s: stock_values[s] for s in [
    "HeadLghtHiFlash_D_Stat",
    "TurnLghtSwtch_D_Stat",
    "WiprFront_D_Stat",
    "LghtAmb_D_Sns",
    "AccButtnGapDecPress",
    "AccButtnGapIncPress",
    "AslButtnOnOffCnclPress",
    "AslButtnOnOffPress",
    "LaSwtchPos_D_Stat",
    "CcAslButtnCnclResPress",
    "CcAslButtnDeny_B_Actl",
    "CcAslButtnIndxDecPress",
    "CcAslButtnIndxIncPress",
    "CcAslButtnOffCnclPress",
    "CcAslButtnOnOffCncl",
    "CcAslButtnOnPress",
    "CcAslButtnResDecPress",
    "CcAslButtnResIncPress",
    "CcAslButtnSetDecPress",
    "CcAslButtnSetIncPress",
    "CcAslButtnSetPress",
    "CcButtnOffPress",
    "CcButtnOnOffCnclPress",
    "CcButtnOnOffPress",
    "CcButtnOnPress",
    "HeadLghtHiFlash_D_Actl",
    "HeadLghtHiOn_B_StatAhb",
    "AhbStat_B_Dsply",
    "AccButtnGapTogglePress",
    "WiprFrontSwtch_D_Stat",
    "HeadLghtHiCtrl_D_RqAhb",
  ]}

  values.update({
    "CcAslButtnCnclPress": 1 if cancel else 0,
    "CcAsllButtnResPress": 1 if resume else 0,
    "TjaButtnOnOffPress": 1 if tja_toggle else 0,
  })
  return packer.make_can_msg("Steering_Data_FD1", bus, values)
