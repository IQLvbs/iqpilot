from __future__ import annotations

import functools
import os
import time
from dataclasses import dataclass, field

import capnp
import numpy as np

from iqpilot.cereal import log
from iqpilot.talos.iqmodeld.config import ModelConstants, Plan
from iqpilot.talos.controls.lib.drive_helpers import get_curvature_from_plan

SEND_RAW_PRED = os.getenv("SEND_RAW_PRED")
NO_POSE_STD = 10.0
LANE_CHANGE_GATE_SERVICE = "customReservedRawData0"
LANE_CHANGE_GATE_MARKER = b"LCG1"
LANE_CHANGE_GATE_MAX_AGE = 0.5
ConfidenceClass = log.ModelDataV2.ConfidenceClass
_CONFIDENCE_CLASSES = (ConfidenceClass.red, ConfidenceClass.yellow, ConfidenceClass.green)


@functools.cache
def _publish():
  from iqpilot.talos.iqmodeld.native import publish_pyx
  return publish_pyx


def lane_change_gate_blocked(sm) -> tuple[bool, bool]:
  if not sm.seen[LANE_CHANGE_GATE_SERVICE]:
    return False, False
  data = bytes(sm[LANE_CHANGE_GATE_SERVICE])
  sides = data.removeprefix(LANE_CHANGE_GATE_MARKER)
  fresh = time.monotonic() - sm.recv_time[LANE_CHANGE_GATE_SERVICE] < LANE_CHANGE_GATE_MAX_AGE
  readable = data.startswith(LANE_CHANGE_GATE_MARKER) and len(sides) == 2
  if not readable or not fresh or not sm.valid[LANE_CHANGE_GATE_SERVICE]:
    return True, True
  return sides[0] != 1, sides[1] != 1


def update_lane_change_messages(desire_logic, sm, model, driving, iq) -> None:
  desire = model.meta.desireState
  lane_change_prob = desire[log.Desire.laneChangeLeft] + desire[log.Desire.laneChangeRight]
  desire_logic.update(sm["carState"], sm["carControl"].latActive, lane_change_prob, sm["iqNavState"], model, sm["radarState"],
                      lane_change_blocked=lane_change_gate_blocked(sm))
  for meta in (model.meta, driving.meta):
    meta.laneChangeState = desire_logic.lane_change_state
    meta.laneChangeDirection = desire_logic.lane_change_direction
  iq.turnSignalDirection = desire_logic.lane_turn_direction


def pick_curvature(outputs: dict[str, np.ndarray], plan_rows: np.ndarray, vehicle_speed: float,
                   action_horizon: float, synthetic_lane_logic: bool) -> float:
  direct_signal = None if synthetic_lane_logic else outputs.get("desired_curvature")
  if direct_signal is not None:
    return float(direct_signal[0, 0])

  yaw_track = plan_rows[:, Plan.T_FROM_CURRENT_EULER][:, 2]
  yaw_rate_track = plan_rows[:, Plan.ORIENTATION_RATE][:, 2]
  return float(get_curvature_from_plan(yaw_track, yaw_rate_track, ModelConstants.T_IDXS, vehicle_speed, action_horizon))


@dataclass
class DrivePacketMemory:
  disengage_rollup: np.ndarray = field(default_factory=lambda: np.zeros(
    ModelConstants.CONFIDENCE_BUFFER_LEN * ModelConstants.DISENGAGE_WIDTH, dtype=np.float32))
  brake_watch_5: np.ndarray = field(default_factory=lambda: np.zeros(
    ModelConstants.FCW_5MS2_PROBS_WIDTH, dtype=np.float32))
  brake_watch_3: np.ndarray = field(default_factory=lambda: np.zeros(
    ModelConstants.FCW_3MS2_PROBS_WIDTH, dtype=np.float32))


def fill_lane_line_meta(builder, lane_lines, lane_probs: list[float]) -> None:
  builder.leftY = lane_lines[1].y[0]
  builder.leftProb = lane_probs[1]
  builder.rightY = lane_lines[2].y[0]
  builder.rightProb = lane_probs[2]


def _roll_brake_watch(outputs: dict[str, np.ndarray], memory: DrivePacketMemory, meta_layout) -> bool:
  return _publish().roll_brake_watch_native(outputs["meta"], memory, meta_layout)


def _confidence_bucket(outputs: dict[str, np.ndarray], memory: DrivePacketMemory, meta_layout, frame_id: int):
  return _CONFIDENCE_CLASSES[_publish().confidence_bucket_native(outputs["meta"], memory, meta_layout, frame_id)]


def populate_drive_messages(primary_msg: capnp._DynamicStructBuilder, extended_msg: capnp._DynamicStructBuilder,
                            outputs: dict[str, np.ndarray], action: log.ModelDataV2.Action,
                            memory: DrivePacketMemory, vipc_frame_id: int, vipc_frame_id_extra: int,
                            frame_id: int, frame_drop: float, timestamp_eof: int,
                            model_execution_time: float, valid: bool, meta_layout) -> None:
  driving_bytes, model_bytes = _publish().build_drive_bytes(
    outputs, memory, meta_layout, vipc_frame_id, vipc_frame_id_extra, frame_id, frame_drop,
    timestamp_eof, model_execution_time,
  )
  primary_msg.valid = valid
  extended_msg.valid = valid
  with log.Event.from_bytes(driving_bytes) as driving_event:
    primary_msg.drivingModelData = driving_event.drivingModelData
  primary_msg.drivingModelData.action = action
  with log.Event.from_bytes(model_bytes) as model_event:
    extended_msg.modelV2 = model_event.modelV2
  extended_msg.modelV2.action = action

  if SEND_RAW_PRED:
    extended_msg.modelV2.rawPredictions = outputs["raw_pred"].tobytes()


def populate_odometry_message(msg: capnp._DynamicStructBuilder, outputs: dict[str, np.ndarray],
                              vipc_frame_id: int, vipc_dropped_frames: int,
                              timestamp_eof: int, live_calib_seen: bool) -> None:
  odometry_bytes, valid = _publish().build_odometry_bytes(outputs, vipc_frame_id, vipc_dropped_frames, timestamp_eof, bool(live_calib_seen))
  with log.Event.from_bytes(odometry_bytes) as odometry_event:
    msg.cameraOdometry = odometry_event.cameraOdometry
  msg.valid = valid


__all__ = [
  "NO_POSE_STD",
  "DrivePacketMemory",
  "pick_curvature",
  "populate_drive_messages",
  "populate_odometry_message",
  "update_lane_change_messages",
]
