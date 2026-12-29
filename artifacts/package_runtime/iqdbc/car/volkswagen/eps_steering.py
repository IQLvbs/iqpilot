"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqdbc.car import structs

EpsSteering = structs.IQCarState.EpsSteering


def eps_module_report(module_present: bool, steering: bool, aborted: bool):
  if not module_present:
    return EpsSteering.unknown
  if steering:
    return EpsSteering.steering
  return EpsSteering.refused if aborted else EpsSteering.notSteering


def eps_steering(angle_car: bool, module_report, steer_fault: bool):
  if not angle_car:
    return EpsSteering.unknown
  if module_report == EpsSteering.notSteering and steer_fault:
    return EpsSteering.refused
  return module_report
