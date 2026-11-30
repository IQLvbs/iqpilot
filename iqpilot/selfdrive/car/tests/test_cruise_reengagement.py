import pytest

from iqpilot.cereal import car, custom
from iqpilot.common.constants import CV
from iqpilot.selfdrive.car.cruise import VCruiseHelper


def state(speed, button=None, *, pressed=False, enable_request=False, gas=False):
  cs = car.CarState(vEgo=speed * CV.KPH_TO_MS, gasPressed=gas, buttonEnable=enable_request, cruiseState={"available": True})
  if button:
    cs.buttonEvents = [car.CarState.ButtonEvent(type=button, pressed=pressed)]
  return cs


@pytest.mark.parametrize("brand,fingerprint,set_button,res_button,res_on_press", [
  ("hyundai", "", "decelCruise", "accelCruise", False),
  ("hyundai", "HYUNDAI_TUCSON_4TH_GEN", "decelCruise", "accelCruise", False),
  ("honda", "", "decelCruise", "accelCruise", False),
  ("gm", "", "decelCruise", "accelCruise", True),
  ("volkswagen", "", "setCruise", "resumeCruise", False),
])
def test_set_resume_and_active_minus(brand, fingerprint, set_button, res_button, res_on_press):
  cp = car.CarParams(brand=brand, carFingerprint=fingerprint, pcmCruise=False, openpilotLongitudinalControl=True)
  helper = VCruiseHelper(cp, custom.IQCarParams(pcmCruiseSpeed=True))
  helper.set_speed_to_limit = False

  def update(cs, enabled):
    helper.update_v_cruise(cs, enabled, is_metric=True)

  def engage():
    prev = state(57)
    update(prev, False)
    update(state(56), True)
    helper.initialize_v_cruise(prev, experimental_mode=False, iq_dynamic_mode=False)

  def assert_target(expected):
    assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == expected

  update(state(70, set_button, enable_request=True), False)
  engage()
  assert_target(70)

  update(state(45, set_button, enable_request=True), False)
  assert_target(70)
  update(state(51, res_button, pressed=res_on_press, enable_request=True), False)
  engage()
  assert_target(70)
  if res_on_press:
    update(state(56, res_button), True)
    assert_target(70)

  update(state(32.4, set_button, enable_request=True), False)
  engage()
  assert_target(32.4)

  update(state(83, "decelCruise", pressed=True, gas=True), True)
  update(state(83, "decelCruise", gas=True), True)
  assert_target(31.4)
