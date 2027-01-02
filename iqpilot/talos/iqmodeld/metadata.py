#!/usr/bin/env python3
import codecs
import json
import pathlib
import pickle
import sys

import numpy as np

from iqpilot.talos.iqmodeld.models.helpers import get_active_bundle
from iqpilot.talos.iqmodeld.config import Meta


def _load_model_io(model_path):
  from meowgrad.onnx import load_io
  return load_io(str(model_path))


class Meta20hz(Meta):
  ENGAGED = slice(0, 1)


def select_meta_layout():
  active_bundle = get_active_bundle()
  return Meta20hz if active_bundle is not None and active_bundle.is20hz else Meta


def declared_meta_layout(layout, runner):
  record = getattr(runner, "declared_contract", None)
  if record is None or record.get("iq_measured") is None:
    return layout
  from iqpilot.talos.iqmodeld.models.iqmodel_contract import MEASURABLE_FIELDS
  unpublished = frozenset(MEASURABLE_FIELDS) - frozenset(record["iq_measured"])
  return type(layout.__name__, (layout,), {"UNPUBLISHED": unpublished})


def _decoded_slices(props: dict[str, str]):
  named = props.get("iq_slices")
  if named is not None:
    return {name: slice(start, stop) for name, (start, stop) in json.loads(named).items()}
  encoded = props.get("output_slices")
  if encoded is None and props.get("iq_heads") is not None:
    return {}
  assert encoded is not None, "output_slices not found in metadata"
  return pickle.loads(codecs.decode(encoded.encode(), "base64"))


def _graph_shape_table(value_infos) -> dict[str, tuple[int, ...]]:
  return {item.name: tuple(int(axis) if isinstance(axis, int) else 0 for axis in item.shape) for item in value_infos}


def build_metadata_record(model_path):
  from meowgrad.onnx import TENSOR_DTYPES
  model_io = _load_model_io(model_path)
  props = model_io.metadata
  output_shapes = _graph_shape_table(model_io.outputs)
  output_len = props.get("output_len")
  if output_len is None:
    flat_name = next((name for name in ("outputs", "iq_out") if name in output_shapes), None)
    if flat_name is not None:
      output_len = output_shapes[flat_name][-1]
  heads = props.get("iq_heads")
  record = {
    "model_checkpoint": props.get("model_checkpoint"),
    "output_slices": _decoded_slices(props),
    "input_shapes": _graph_shape_table(model_io.inputs),
    "input_dtypes": {item.name: np.dtype(TENSOR_DTYPES[item.dtype]).name for item in model_io.inputs},
    "output_shapes": output_shapes,
    "output_len": int(output_len) if output_len is not None else None,
    **{name: props.get(name) for name in (
      "cot_decode", "cot_vocab", "cot_max_length", "reasoning_states",
      "map_tile_style", "map_tile_contract", "speed_limit_contract", "drive_profile_contract",
      "cot_decode_mode", "cot_constraint", "cot_templates", "cot_legality_mask", "cot_bank_sha256",
      "cot_display", "cot_bank", "reasoning_classes", "reasoning_output_contract",
    )},
  }
  contract = props.get("iq_contract")
  if contract is None:
    return record
  from iqpilot.talos.iqmodeld.models.iqmodel_contract import DECLARATIONS, translate_record
  record.update(
    iq_contract=contract,
    iq_interface=props.get("iq_interface"),
    iq_heads=json.loads(heads) if heads is not None else None,
  )
  record.update({key: props[key] for key in DECLARATIONS if props.get(key) is not None})
  return translate_record(record)


if __name__ == "__main__":
  model_path = pathlib.Path(sys.argv[1])
  metadata_path = model_path.parent / f"{model_path.stem}_metadata.pkl"
  with open(metadata_path, "wb") as handle:
    pickle.dump(build_metadata_record(model_path), handle)
  print(f"saved metadata to {metadata_path}")
