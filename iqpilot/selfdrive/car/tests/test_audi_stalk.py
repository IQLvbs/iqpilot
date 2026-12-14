from types import SimpleNamespace

import pytest

from iqdbc.can import CANPacker, CANParser
from iqdbc.car import Bus, structs
from iqdbc.car.volkswagen.carstate import CarState
from iqdbc.car.volkswagen.values import DBC
from iqpilot.cereal import car, custom, log
from iqpilot.common.constants import CV
from iqpilot.common.params import Params
from iqpilot.sab.behavior import SteeringAssistanceBehavior
from iqpilot.selfdrive.car.gap_button_actions import GapButtonActions
from iqpilot.selfdrive.car.cruise import CRUISE_LONG_PRESS, VCruiseHelper, V_CRUISE_MIN, V_CRUISE_MAX
from iqpilot.selfdrive.controls.lib.helpers.blinker_pause import IQSignalPauseController
from iqpilot.selfdrive.controls.lib.latcontrol_torque_v0 import LatControlTorqueV0
from iqpilot.selfdrive.controls.tests.lateral_control_scenarios import CONTROL_CASES, build_controls, load_controls_module, set_frame
from iqpilot.selfdrive.selfdrived.events import Events
from iqpilot.selfdrive.selfdrived.alertmanager import AlertManager
from iqpilot.selfdrive.selfdrived.iq_events import IQEvents
from iqpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from iqpilot.selfdrive.selfdrived.state import StateMachine


def cruise_helper(fingerprint="AUDI_A3_MK3", pcm=False):
  cp = car.CarParams(brand="volkswagen", carFingerprint=fingerprint, pcmCruise=pcm, openpilotLongitudinalControl=not pcm)
  return VCruiseHelper(cp, custom.IQCarParams(pcmCruiseSpeed=True))


def car_state(speed_kph, pressed, button="setCruise", gas_pressed=False):
  events = [] if pressed is None else [car.CarState.ButtonEvent(type=button, pressed=pressed)]
  return car.CarState(vEgo=speed_kph * CV.KPH_TO_MS, cruiseState={"available": True, "speed": 20, "speedCluster": 20},
                      buttonEvents=events, gasPressed=gas_pressed)


@pytest.mark.parametrize("speed,expected", [(96, 96), (52, 52), (0, V_CRUISE_MIN), (215, V_CRUISE_MAX)])
def test_active_set_captures_speed_once(speed, expected):
  helper = cruise_helper()
  helper.initialize_v_cruise(car_state(80, False), False, False)
  helper.update_v_cruise(car_state(speed, True), True, False)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == expected
  helper.update_v_cruise(car_state(speed + 5, False), True, False)
  assert helper.v_cruise_kph == expected


@pytest.mark.parametrize("fingerprint,button,hold,expected", [
  ("AUDI_A3_MK3", "decelCruise", False, 79),
  ("AUDI_A3_MK3", "decelCruise", True, 75),
  ("AUDI_A3_MK3", "setCruise", False, 95),
  ("VOLKSWAGEN_GOLF_MK7", "decelCruise", False, 95),
])
def test_stalk_with_accelerator_held(fingerprint, button, hold, expected):
  helper = cruise_helper(fingerprint)
  helper.initialize_v_cruise(car_state(80, False), False, False)
  helper.update_v_cruise(car_state(95, True, button, gas_pressed=True), True, True)
  if hold:
    for _ in range(CRUISE_LONG_PRESS):
      helper.update_v_cruise(car_state(95, None, button, gas_pressed=True), True, True)
  helper.update_v_cruise(car_state(95, False, button, gas_pressed=True), True, True)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == expected


def test_set_preserves_standby_engagement_and_limit_confirmation():
  helper = cruise_helper()
  helper.update_v_cruise(car_state(50, True), False, False)
  assert not helper.v_cruise_initialized
  helper.initialize_v_cruise(car_state(52, False), False, False)
  assert helper.v_cruise_kph == 52
  helper.speed_limit_state = custom.IQPlan.SpeedLimit.AssistState.preActive
  helper.update_v_cruise(car_state(65, True), True, False)
  helper.update_v_cruise(car_state(65, False), True, False)
  assert helper.v_cruise_kph == 52


@pytest.mark.parametrize("button,expected", [("setCruise", 70), ("resumeCruise", 100)])
def test_reengage_after_coasting(button, expected):
  helper = cruise_helper()
  decoder = CarState(helper.CP, structs.IQCarParams())
  helper.initialize_v_cruise(car_state(100, False), False, False)

  def frame(speed, pressed=None):
    events = [] if pressed is None else [car.CarState.ButtonEvent(type=button, pressed=pressed)]
    return car.CarState(vEgo=speed * CV.KPH_TO_MS, cruiseState={"available": True},
                        buttonEvents=events, buttonEnable=decoder.update_button_enable(events))

  helper.update_v_cruise(frame(100), True, False)
  helper.update_v_cruise(frame(80), False, False)
  helper.update_v_cruise(frame(71, True), False, False)
  assert helper.v_cruise_kph == 100
  helper.update_v_cruise(frame(70, False), False, False)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == expected

  # carControl can acknowledge engagement several carState frames after release.
  coasting = frame(69)
  helper.update_v_cruise(coasting, False, False)
  helper.update_v_cruise(frame(68), True, False)
  helper.initialize_v_cruise(coasting, False, False)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == expected


@pytest.mark.parametrize("fingerprint,pcm,expected", [("AUDI_A3_MK3", True, 72), ("VOLKSWAGEN_GOLF_MK7", False, 80)])
def test_factory_cruise_and_other_platforms(fingerprint, pcm, expected):
  helper = cruise_helper(fingerprint, pcm)
  helper.initialize_v_cruise(car_state(80, False), False, False)
  helper.update_v_cruise(car_state(95, True), True, False)
  assert helper.v_cruise_kph == expected


def rocker_frames(cp, values):
  decoder = CarState(cp, structs.IQCarParams())
  dbc = DBC[cp.carFingerprint][Bus.pt]
  packer = CANPacker(dbc)
  parser = CANParser(dbc, [("GRA_ACC_01", 33)], 0)
  for i, value in enumerate(values, start=1):
    frame = packer.make_can_msg("GRA_ACC_01", 0, {"GRA_Verstellung_Zeitluecke": value})
    parser.update([(i * 30_000_000, [frame])])
    yield car.CarState(canValid=True, vEgo=20, cruiseState={"available": True}, lateralAvailable=True,
                       buttonEvents=decoder.create_button_events(parser, decoder.CCP.BUTTONS))


@pytest.mark.parametrize("platform,op_long,minus", [
  ("AUDI_A3_MK3", True, "laneCenteringToggle"), ("AUDI_A3_MK3", False, "gapAdjustCruise"),
  ("VOLKSWAGEN_GOLF_MK7", True, "gapAdjustCruise"),
])
def test_distance_rocker_decoding(platform, op_long, minus):
  cp = car.CarParams(brand="volkswagen", carFingerprint=platform, openpilotLongitudinalControl=op_long)
  frames = rocker_frames(cp, [2, 0, 1, 1, 0, 3, 0])
  assert [[(str(b.type), b.pressed) for b in cs.buttonEvents] for cs in frames] == [
    [("gapAdjustCruise", True)], [("gapAdjustCruise", False)], [(minus, True)], [], [(minus, False)],
    [("gapAdjustCruise", True)], [("gapAdjustCruise", False)],
  ]


@pytest.mark.parametrize("platform,expected", [("AUDI_A3_MK3", 0), ("VOLKSWAGEN_GOLF_MK7", 2)])
def test_replayed_gap_release_only_deduplicated_for_audi_stalk(platform, expected, mocker):
  sd = SelfdriveD.__new__(SelfdriveD)
  sd.CP = car.CarParams(brand="volkswagen", carFingerprint=platform, openpilotLongitudinalControl=True)
  GapButtonActions.__init__(sd, sd.CP)
  sd.params = mocker.Mock()
  sd.events, sd.events_iq = Events(), IQEvents()
  sd.personality, sd.experimental_mode = 1, False
  sd.CS_prev, release = rocker_frames(sd.CP, [2, 0])
  sd._update_gap_button(release)
  sd.CS_prev = release
  sd._update_gap_button(release)
  assert sd.personality == expected


@pytest.mark.parametrize("aol_enabled,maneuver_mode", [(False, False), (True, False), (True, True)])
def test_distance_rocker_during_cruise(monkeypatch, tmp_path, aol_enabled, maneuver_mode):
  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path / "params"))
  sd = SelfdriveD.__new__(SelfdriveD)
  sd.CP = car.CarParams(brand="volkswagen", carFingerprint="AUDI_A3_MK3", openpilotLongitudinalControl=True)
  GapButtonActions.__init__(sd, sd.CP)
  sd.CP_IQ = structs.IQCarParams()
  sd.CS_prev = car.CarState(cruiseState={"available": True})
  sd.params = Params()
  sd.params.put_bool("AolEnabled", aol_enabled)
  sd.experimental_mode = False
  sd.personality = 1
  sd.events, sd.events_iq = Events(), IQEvents()
  sd.state_machine = StateMachine()
  sd.state_machine.state = log.SelfdriveState.OpenpilotState.enabled
  sd.initialized = sd.enabled = True
  sd.aol = guidance = SteeringAssistanceBehavior(sd)
  if aol_enabled:
    guidance.enabled = guidance.active = True
    guidance.state_machine.state = custom.AlwaysOnLateral.AlwaysOnLateralState.enabled

  monkeypatch.setitem(CONTROL_CASES, "audi_s3", ("AUDI_A3_MK3", LatControlTorqueV0))
  controls = build_controls(load_controls_module(monkeypatch), "audi_s3")
  del controls.iq_lateral_allowed  # exercise the real gate in state_control
  controls.blinker_pause_lateral = IQSignalPauseController()
  controls._maneuver_mode = maneuver_mode
  cp = controls.CP.as_builder()
  cp.openpilotLongitudinalControl = True
  controls.CP = cp.as_reader()
  set_frame(controls, 125)
  sd.AM = AlertManager()
  sd.sm = controls.sm
  sd.pm = SimpleNamespace(send=lambda topic, message: controls.sm.update({topic: getattr(message, topic)}))

  def cycle(cs, expect_lateral, personality, expect_long=True):
    sd.events.clear()
    sd.events_iq.clear()
    if cs.brakePressed:
      sd.events.add(log.OnroadEvent.EventName.pedalPressed)
    sd._update_gap_button(cs)
    sd.enabled, sd.active = sd.state_machine.update(sd.events)
    guidance.update(cs)
    sd.publish_selfdriveState(cs)
    sd.CS_prev = cs
    controls.sm["carState"] = cs
    cc, _ = controls.state_control()
    assert (cc.latActive, cc.longActive) == (expect_lateral, expect_long)
    assert sd.personality == personality
    assert not sd.events.has(log.OnroadEvent.EventName.buttonCancel)

  minus, held, released, plus, plus_release, minus_again = rocker_frames(sd.CP, [1, 1, 0, 2, 0, 1])
  cycle(minus, False, 1)
  assert sd.events_iq.has(custom.IQOnroadEvent.EventName.laneCenteringOff)
  cycle(minus, False, 1)  # receive timeout repeats the last carState
  cycle(held, False, 1)
  cycle(released, False, 1)
  cycle(plus, False, 1)
  cycle(plus_release, False, 0)
  cycle(plus_release, False, 0)
  cycle(minus_again, True, 0)
  assert sd.events_iq.has(custom.IQOnroadEvent.EventName.laneCenteringSelected)

  # Turn steering off, then brake out of cruise and request steering alone.
  release, off, brake, select = rocker_frames(sd.CP, [0, 1, 0, 1])
  cycle(release, True, 0)
  cycle(off, False, 0)
  brake.brakePressed = select.brakePressed = True
  cycle(brake, False, 0, expect_long=False)
  cycle(select, aol_enabled, 0, expect_long=False)
