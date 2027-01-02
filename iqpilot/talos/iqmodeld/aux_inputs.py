"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqpilot._proprietary_loader import ProprietaryModuleMissing, load_private_module

try:
  load_private_module(__name__, "iqpilot_private.context.aux_inputs")
except ProprietaryModuleMissing:
  def nav_geometry_contract(metadata) -> str:
    return ""

  class AuxModelInputs:
    def __init__(self, input_spec: dict, geometry_contract: str = ""):
      self.active = False

    def poll(self) -> None:
      pass

    def extras(self) -> dict:
      return {}
