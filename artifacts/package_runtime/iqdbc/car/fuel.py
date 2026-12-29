"""Optional informational CAN readings; never auto-subscribe through vl.__missing__."""
import math

STALE_NANOS = 30_000_000_000


def optional_signal(cp, message: str, signal: str) -> float | None:
  """Latest finite value of a signal received in the last 30 s, else None.

  Reads through .get() so an unsubscribed message stays unsubscribed and its
  alive check (or absence of one) is never changed by fuel telemetry.
  """
  timestamp = cp.ts_nanos.get(message, {}).get(signal, 0)
  if not timestamp or getattr(cp, '_last_update_nanos', timestamp) - timestamp > STALE_NANOS:
    return None
  value = cp.vl.get(message, {}).get(signal)
  return value if value is not None and math.isfinite(value) else None
