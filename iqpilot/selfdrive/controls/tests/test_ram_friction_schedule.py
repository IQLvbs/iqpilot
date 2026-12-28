# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import pytest

from iqpilot.cereal import car


def friction_at(controller, speed):
  state = car.CarState.new_message(vEgo=speed)
  controller._friction_lateral_accel(state, 0.3, 0.3, 0.0, 0.0)
  return controller._fric_torque_params.friction


@pytest.mark.parametrize("speed, expected", [(10.0, 0.15), (17.0, 0.15), (19.0, 0.1125), (21.0, 0.075), (30.0, 0.075)])
def test_ram_1500_friction_tapers_out_by_highway_speed(controller_factory, speed, expected):
  controller, _, _ = controller_factory("RAM_1500_5TH_GEN")
  assert friction_at(controller, speed) == pytest.approx(expected)


def test_ram_1500_friction_schedule_keeps_learned_offset(controller_factory):
  controller, _, _ = controller_factory("RAM_1500_5TH_GEN")
  controller.update_live_torque_params(1.6, -0.43, 0.075)
  friction_at(controller, 15.0)
  assert controller._fric_torque_params.latAccelOffset == pytest.approx(-0.43)
  assert controller._fric_torque_params.latAccelFactor == pytest.approx(1.6)
  assert controller.torque_params.friction == pytest.approx(0.075)


@pytest.mark.parametrize("platform", ["RAM_HD_5TH_GEN", "TOYOTA_RAV4_TSS2", "HYUNDAI_KONA_EV"])
def test_friction_schedule_is_ram_1500_only(controller_factory, platform):
  controller, _, _ = controller_factory(platform)
  assert controller.v7 is None
