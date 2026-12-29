EARTH_RADIUS = 6378137

FREE_MAPBOX_REQUESTS = 100_000

OFFSET_PERCENT_MAX = 50.0

OFFSET_MAP_IMPERIAL = [
  (0, 8.94, "speed_limit_offset1"),
  (8.94, 17.88, "speed_limit_offset2"),
  (17.88, float("inf"), "speed_limit_offset3"),
]

OFFSET_MAP_METRIC = [
  (0, 8.33, "speed_limit_offset1"),
  (8.33, 16.67, "speed_limit_offset2"),
  (16.67, float("inf"), "speed_limit_offset3"),
]
