# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
from iqpilot._proprietary_loader import ProprietaryModuleMissing, load_private_module

try:
  load_private_module(__name__, "iqpilot_private.context.temporal_state")
except ProprietaryModuleMissing:
  import numpy as np

  from iqpilot.talos.iqmodeld import temporal_history
  from iqpilot.talos.iqmodeld.temporal_history import (
    DEFAULT_FRAME_SKIP as DEFAULT_FRAME_SKIP, MODEL_INPUT_SPEC as MODEL_INPUT_SPEC,
    _fit_columns as _fit_columns, spec_from_meta as spec_from_meta,
  )

  def extra_policy_inputs(input_shapes):
    return [name for name in input_shapes if name not in MODEL_INPUT_SPEC]

  def packed_policy_layout(input_shapes):
    return temporal_history.packed_layout(input_shapes, extra_policy_inputs(input_shapes))

  def packed_input_casts(meta):
    return {}

  def copy_policy_input(target, value, dtype="float32"):
    target[:] = np.asarray(value)

  def supercombo_metadata(metadata):
    return metadata

  class TemporalInputState(temporal_history.TemporalInputState):
    pass

  class SplitTemporalState(temporal_history.SplitTemporalState):
    pass
