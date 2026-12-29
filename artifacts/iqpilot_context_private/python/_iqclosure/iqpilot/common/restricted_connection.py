import os

RESTRICTED_CONNECTION_MARKER = "/run/iq-rk/restricted"


def restricted_connection(marker_path: str = RESTRICTED_CONNECTION_MARKER) -> bool:
  return os.path.exists(marker_path)
