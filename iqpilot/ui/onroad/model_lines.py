# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import numpy as np


def padded(values, count: int, fill: float) -> np.ndarray:
  out = np.full(count, fill, dtype=np.float32)
  values = np.asarray(values, dtype=np.float32).reshape(-1)[:count]
  out[:len(values)] = values
  return out


def assign_line_points(targets, lines) -> None:
  lines = list(lines)
  for i, target in enumerate(targets):
    if i < len(lines):
      target.raw_points = np.column_stack((lines[i].x, lines[i].y, lines[i].z)).astype(np.float32)
    else:
      target.raw_points = np.empty((0, 3), dtype=np.float32)


def model_line_points(path, lane_lines, road_edges, model) -> tuple[np.ndarray, np.ndarray]:
  for targets, lines in (([path], [model.position]), (lane_lines, model.laneLines), (road_edges, model.roadEdges)):
    assign_line_points(targets, lines)
  return padded(model.laneLineProbs, len(lane_lines), 0.0), padded(model.roadEdgeStds, len(road_edges), 1.0)
