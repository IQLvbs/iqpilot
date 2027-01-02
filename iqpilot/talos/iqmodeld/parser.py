from __future__ import annotations

import functools

import numpy as np


@functools.cache
def _publish():
  from iqpilot.talos.iqmodeld.native import publish_pyx
  return publish_pyx


class ArchiveParser:
  def __init__(self, ignore_missing: bool = False):
    self.ignore_missing = ignore_missing

  def parse_outputs(self, outputs: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    return _publish().parse_archive_outputs(outputs, self.ignore_missing)


class PhaseParser:
  def __init__(self, ignore_missing: bool = False):
    self.ignore_missing = ignore_missing

  def parse_vision_outputs(self, outputs: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    return _publish().parse_phase_outputs(outputs, True)

  def parse_policy_outputs(self, outputs: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    return _publish().parse_phase_outputs(outputs, False)

  def parse_outputs(self, outputs: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    return self.parse_policy_outputs(self.parse_vision_outputs(outputs))


__all__ = [
  "ArchiveParser",
  "PhaseParser",
]
