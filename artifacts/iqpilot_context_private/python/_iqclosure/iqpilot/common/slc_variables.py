EARTH_RADIUS = 6378137

MAPBOX_MONTHLY_CAP = 35_000
TOMTOM_MONTHLY_CAP = 40_000
ONLINE_LIMIT_SPACING_S = 15.0
ONLINE_LIMIT_SHOWN_MAX_S = 25.0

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
