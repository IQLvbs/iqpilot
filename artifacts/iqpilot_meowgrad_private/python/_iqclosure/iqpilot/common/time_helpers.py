import math
import signal
import datetime
import os
import subprocess
import time
from pathlib import Path

MIN_DATE = datetime.datetime(year=2025, month=2, day=21)


def wall_time() -> float:
  return time.time()

def min_date():
  systemd_path = Path("/lib/systemd/systemd")
  if systemd_path.exists():
    d = datetime.datetime.fromtimestamp(systemd_path.stat().st_mtime)
    return max(MIN_DATE, d + datetime.timedelta(days=1))
  return MIN_DATE

def system_time_valid():
  return datetime.datetime.now() > min_date()

def set_system_time(epoch: float) -> bool:
  if os.path.exists("/usr/libexec/iqos/iq-settime"):
    result = subprocess.run(["sudo", "-n", "/usr/libexec/iqos/iq-settime"], input=f"{epoch:.3f}\n",
                            capture_output=True, text=True, check=False)
    return result.returncode == 0
  stamp = datetime.datetime.fromtimestamp(epoch, datetime.UTC).strftime("%Y-%m-%d %H:%M:%S")
  return subprocess.run(["date", "-u", "-s", stamp], capture_output=True, check=False).returncode == 0


def wait_for_valid_clock(timeout_s: float, poll_s: float = 1.0, valid=system_time_valid, sleep=time.sleep, now=lambda: time.monotonic()) -> bool:
  deadline = now() + timeout_s
  while not valid():
    if now() >= deadline:
      return False
    sleep(poll_s)
  return True


class TimeoutException(Exception):
  pass

class Timeout:
  def __init__(self, seconds, error_msg=None):
    if error_msg is None:
      error_msg = f'Timed out after {seconds} seconds'
    self.seconds = seconds
    self.error_msg = error_msg

  def handle_timeout(self, signume, frame):
    raise TimeoutException(self.error_msg)

  def __enter__(self):
    signal.signal(signal.SIGALRM, self.handle_timeout)
    signal.alarm(self.seconds)

  def __exit__(self, exc_type, exc_val, exc_tb):
    signal.alarm(0)


_J2000 = datetime.datetime(2000, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
SUNSET_ELEVATION_DEG = -0.833


def sun_elevation_deg(lat: float, lon: float, dt_utc: datetime.datetime | None = None) -> float:
  dt_utc = dt_utc or datetime.datetime.now(datetime.UTC)
  n = (dt_utc - _J2000).total_seconds() / 86400.0

  mean_lon = math.radians((280.460 + 0.9856474 * n) % 360)
  mean_anomaly = math.radians((357.528 + 0.9856003 * n) % 360)
  ecliptic_lon = (mean_lon + math.radians(1.915) * math.sin(mean_anomaly)
                  + math.radians(0.020) * math.sin(2 * mean_anomaly))
  obliquity = math.radians(23.439 - 0.0000004 * n)

  declination = math.asin(math.sin(obliquity) * math.sin(ecliptic_lon))
  right_ascension = math.atan2(math.cos(obliquity) * math.sin(ecliptic_lon), math.cos(ecliptic_lon))

  equation_of_time_deg = math.degrees(mean_lon - right_ascension)
  equation_of_time_deg = (equation_of_time_deg + 180) % 360 - 180

  utc_hours = dt_utc.hour + dt_utc.minute / 60 + dt_utc.second / 3600
  hour_angle = math.radians(15 * (utc_hours - 12) + lon + equation_of_time_deg)

  lat_rad = math.radians(lat)
  elevation = math.asin(math.sin(lat_rad) * math.sin(declination)
                         + math.cos(lat_rad) * math.cos(declination) * math.cos(hour_angle))
  return math.degrees(elevation)


def is_after_sunset(lat: float, lon: float, dt_utc: datetime.datetime | None = None) -> bool:
  return sun_elevation_deg(lat, lon, dt_utc) < SUNSET_ELEVATION_DEG


CLOCK_SET_INTERVAL_S = 10.0
MAX_CLOCK_UNCERTAINTY_MS = 5000
DEFAULT_LEAP_SECONDS = 18
GPS_EPOCH = datetime.datetime(1980, 1, 6, tzinfo=datetime.UTC)


class ClockSync:
  def __init__(self, clock_valid=system_time_valid, set_clock=set_system_time, now=lambda: time.monotonic()) -> None:
    self.clock_valid = clock_valid
    self.set_clock = set_clock
    self.now = now
    self.last_clock_set = -CLOCK_SET_INTERVAL_S

  def sync(self, week: int, milliseconds: int, leap_seconds: int, uncertainty_ms: float) -> bool:
    if self.clock_valid() or week <= 0 or uncertainty_ms > MAX_CLOCK_UNCERTAINTY_MS:
      return False
    if self.now() - self.last_clock_set < CLOCK_SET_INTERVAL_S:
      return False
    if not 10 <= leap_seconds <= 40:
      leap_seconds = DEFAULT_LEAP_SECONDS
    try:
      utc = (GPS_EPOCH + datetime.timedelta(weeks=week, milliseconds=milliseconds, seconds=-leap_seconds)).timestamp()
    except OverflowError:
      return False
    self.last_clock_set = self.now()
    return bool(self.set_clock(utc))
