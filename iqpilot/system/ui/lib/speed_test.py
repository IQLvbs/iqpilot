"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import statistics
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from enum import IntEnum

DEFAULT_SERVER = "https://speed.cloudflare.com"
DOWN_PATH = "/__down"
UP_PATH = "/__up"
BUDGETS = {False: (5_000_000, 2_000_000), True: (2_000_000, 750_000)}
RUN_BYTE_CAP = 8_000_000
REQUEST_OVERHEAD = 1_000
STAGE_SECONDS = 8.0
MEASURE_SECONDS = 3.0
MIN_SAMPLE_SECONDS = 0.4
FIRST_REQUEST_BYTES = 100_000
MIN_REQUEST_BYTES = 16_000
GROWTH = 4
LATENCY_SAMPLES = 6
CHUNK = 16 * 1024
TIMEOUT_S = 10.0
STAGE_SPAN = {"latency": (0.0, 0.1), "download": (0.1, 0.6), "upload": (0.6, 1.0)}
SEPARATOR = " • "


class Phase(IntEnum):
  IDLE = 0
  LATENCY = 1
  DOWNLOAD = 2
  UPLOAD = 3
  DONE = 4
  FAILED = 5


@dataclass(frozen=True)
class SpeedTestState:
  phase: Phase = Phase.IDLE
  progress: float = 0.0
  latency_ms: float | None = None
  download_mbps: float | None = None
  upload_mbps: float | None = None
  live_mbps: float = 0.0
  metered: bool = False
  error: str = ""
  jitter_ms: float | None = None
  bytes_used: int = 0

  @property
  def running(self) -> bool:
    return self.phase in (Phase.LATENCY, Phase.DOWNLOAD, Phase.UPLOAD)


class Cancelled(Exception):
  pass


class DataCapReached(Exception):
  pass


def mbps(nbytes: int, seconds: float) -> float:
  return nbytes * 8 / max(seconds, 1e-6) / 1e6


def steady_mbps(samples: list[tuple[int, float]]) -> float:
  steady = [s for s in samples if s[1] >= MIN_SAMPLE_SECONDS] or [max(samples)]
  return mbps(sum(n for n, _ in steady), sum(t for _, t in steady))


def jitter(samples: list[float]) -> float:
  if len(samples) < 2:
    return 0.0
  return statistics.mean(abs(b - a) for a, b in zip(samples, samples[1:], strict=False))


def run_budget(metered: bool) -> int:
  return sum(BUDGETS[metered]) + LATENCY_SAMPLES * REQUEST_OVERHEAD


def _session():
  import requests
  session = requests.Session()
  session.headers["User-Agent"] = "IQ.Pilot speed test"
  return session


class _Stage:
  def __init__(self, cap: int, start: float):
    self.cap = cap
    self.start = start
    self.moved = 0
    self.samples: list[tuple[int, float]] = []
    self.size = FIRST_REQUEST_BYTES

  def measured_seconds(self) -> float:
    return sum(t for _, t in self.samples if t >= MIN_SAMPLE_SECONDS)

  def next_request(self) -> int:
    return min(self.size, self.cap - self.moved - REQUEST_OVERHEAD)

  def record(self, nbytes: int, seconds: float) -> None:
    if nbytes > 0 and seconds > 0:
      self.samples.append((nbytes, seconds))
    if seconds < MIN_SAMPLE_SECONDS:
      self.size *= GROWTH


class SpeedTest:
  def __init__(self, server: str = DEFAULT_SERVER, stage_seconds: float = STAGE_SECONDS,
               session_factory: Callable = _session, clock: Callable[[], float] = lambda: time.monotonic()):
    self._server = server.rstrip("/")
    self._stage_seconds = stage_seconds
    self._session_factory = session_factory
    self._clock = clock
    self._lock = threading.Lock()
    self._state = SpeedTestState()
    self._cancel = threading.Event()
    self._thread: threading.Thread | None = None
    self._rtt_s = 0.0

  @property
  def state(self) -> SpeedTestState:
    with self._lock:
      return self._state

  def _update(self, **changes) -> None:
    with self._lock:
      self._state = replace(self._state, **changes)

  def _count(self, nbytes: int) -> None:
    with self._lock:
      used = self._state.bytes_used + nbytes
      self._state = replace(self._state, bytes_used=used)
    if used > RUN_BYTE_CAP:
      raise DataCapReached

  def start(self, metered: bool = False) -> bool:
    if self._thread is not None and self._thread.is_alive():
      return False
    self._cancel.clear()
    with self._lock:
      self._state = SpeedTestState(Phase.LATENCY, metered=metered)
    self._thread = threading.Thread(target=self._run, args=(metered,), daemon=True, name="speed-test")
    self._thread.start()
    return True

  def cancel(self) -> None:
    self._cancel.set()

  def join(self, timeout: float | None = None) -> None:
    if self._thread is not None:
      self._thread.join(timeout)

  def _stage_progress(self, stage: str, fraction: float) -> float:
    lo, hi = STAGE_SPAN[stage]
    return lo + (hi - lo) * max(0.0, min(1.0, fraction))

  def _check_cancel(self) -> None:
    if self._cancel.is_set():
      raise Cancelled

  def _run(self, metered: bool) -> None:
    down_cap, up_cap = BUDGETS[metered]
    try:
      with self._session_factory() as session:
        latency, spread = self._latency(session)
        self._update(phase=Phase.DOWNLOAD, latency_ms=latency, jitter_ms=spread, progress=self._stage_progress("download", 0.0))
        download = self._download(session, down_cap)
        self._update(phase=Phase.UPLOAD, download_mbps=download, live_mbps=0.0, progress=self._stage_progress("upload", 0.0))
        upload = self._upload(session, up_cap)
      self._update(phase=Phase.DONE, upload_mbps=upload, live_mbps=0.0, progress=1.0)
    except Cancelled:
      self._update(phase=Phase.IDLE, live_mbps=0.0, progress=0.0)
    except DataCapReached:
      self._update(phase=Phase.FAILED, live_mbps=0.0, error="data cap reached")
    except Exception as e:
      self._update(phase=Phase.FAILED, live_mbps=0.0, error=_describe(e))

  def _latency(self, session) -> tuple[float, float]:
    samples = []
    for i in range(LATENCY_SAMPLES):
      self._check_cancel()
      start = self._clock()
      response = session.get(f"{self._server}{DOWN_PATH}", params={"bytes": 0}, timeout=TIMEOUT_S)
      self._count(REQUEST_OVERHEAD)
      response.raise_for_status()
      samples.append((self._clock() - start) * 1000.0)
      self._update(progress=self._stage_progress("latency", (i + 1) / LATENCY_SAMPLES))
    warm = samples[1:]
    self._rtt_s = min(warm) / 1000.0
    return statistics.median(warm), jitter(warm)

  def _stage_done(self, stage: _Stage) -> bool:
    return (self._clock() - stage.start >= self._stage_seconds or stage.measured_seconds() >= MEASURE_SECONDS
            or stage.next_request() < MIN_REQUEST_BYTES)

  def _progress(self, name: str, stage: _Stage) -> float:
    return self._stage_progress(name, max((self._clock() - stage.start) / self._stage_seconds, stage.moved / stage.cap,
                                          stage.measured_seconds() / MEASURE_SECONDS))

  def _spend(self, stage: _Stage, nbytes: int) -> None:
    stage.moved += nbytes
    self._count(nbytes)

  def _download(self, session, cap: int) -> float:
    stage = _Stage(cap, self._clock())
    while not self._stage_done(stage):
      size = stage.next_request()
      self._spend(stage, REQUEST_OVERHEAD)
      got = timed = 0
      first = now = 0.0
      with session.get(f"{self._server}{DOWN_PATH}", params={"bytes": size}, stream=True, timeout=TIMEOUT_S) as response:
        response.raise_for_status()
        for chunk in response.iter_content(CHUNK):
          self._check_cancel()
          piece = len(chunk[:size - got])
          self._spend(stage, piece)
          now = self._clock()
          if got == 0:
            first = now
          else:
            timed += piece
          got += piece
          live = mbps(timed, now - first) if timed else self.state.live_mbps
          self._update(live_mbps=live, progress=self._progress("download", stage))
          if got >= size:
            break
      if got == 0:
        break
      stage.record(timed, now - first)
    if not stage.samples:
      raise RuntimeError("no data received")
    return steady_mbps(stage.samples)

  def _upload(self, session, cap: int) -> float:
    stage = _Stage(cap, self._clock())
    block = bytes(CHUNK)

    def body(size: int, started: float) -> Iterator[bytes]:
      sent = 0
      while sent < size:
        self._check_cancel()
        piece = block[:min(CHUNK, size - sent)]
        sent += len(piece)
        self._spend(stage, len(piece))
        elapsed = self._clock() - started
        live = mbps(sent, elapsed) if elapsed > 0 else self.state.live_mbps
        self._update(live_mbps=live, progress=self._progress("upload", stage))
        yield piece

    while not self._stage_done(stage):
      size = stage.next_request()
      self._spend(stage, REQUEST_OVERHEAD)
      started = self._clock()
      response = session.post(f"{self._server}{UP_PATH}", data=body(size, started), timeout=TIMEOUT_S)
      self._check_cancel()
      response.raise_for_status()
      elapsed = self._clock() - started
      stage.record(size, max(elapsed - self._rtt_s, elapsed / 2))
    if not stage.samples:
      raise RuntimeError("no data sent")
    return steady_mbps(stage.samples)


def _describe(e: Exception) -> str:
  name = type(e).__name__
  if "Timeout" in name:
    return "timed out"
  if "Connection" in name:
    return "no connection"
  if "HTTPError" in name:
    return "server error"
  return str(e) or name


def format_mbps(value: float | None) -> str:
  if value is None:
    return "--"
  if value >= 1000:
    return f"{value / 1000:.2f} G"
  if value >= 100:
    return f"{value:.0f}"
  return f"{value:.1f}"


def format_latency(value: float | None) -> str:
  return "--" if value is None else f"{value:.0f}"


def format_bytes(value: int) -> str:
  return f"{value / 1e6:.1f} MB"


def summary(state: SpeedTestState) -> str:
  if state.phase == Phase.FAILED:
    return state.error
  if state.download_mbps is None:
    return ""
  parts = [f"down {format_mbps(state.download_mbps)} Mbps", f"up {format_mbps(state.upload_mbps)} Mbps"]
  if state.latency_ms is not None:
    parts.append(f"ping {format_latency(state.latency_ms)} ms")
  return SEPARATOR.join(parts)


def data_text(state: SpeedTestState, metered: bool = False) -> str:
  if state.bytes_used and not state.running:
    return f"{format_bytes(state.bytes_used)} used"
  return f"uses up to {format_bytes(run_budget(state.metered if state.running else metered))}"


_shared: SpeedTest | None = None


def shared_speed_test() -> SpeedTest:
  global _shared
  if _shared is None:
    _shared = SpeedTest()
  return _shared


def live_text(state: SpeedTestState) -> str:
  if state.phase == Phase.LATENCY:
    return "measuring ping"
  if state.phase == Phase.DOWNLOAD:
    return f"download {format_mbps(state.live_mbps)} Mbps"
  if state.phase == Phase.UPLOAD:
    return f"upload {format_mbps(state.live_mbps)} Mbps"
  return summary(state)


def compact_text(state: SpeedTestState) -> str:
  if state.phase in (Phase.DONE, Phase.IDLE) and state.download_mbps is not None:
    return f"{format_mbps(state.download_mbps)} / {format_mbps(state.upload_mbps)} Mbps"
  return live_text(state)
