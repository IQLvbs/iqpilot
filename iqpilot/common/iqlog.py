"""
Copyright © IQ.Lvbs, apart of Project Teal Lvbs, All Rights Reserved, licensed under https://konn3kt.com/tos/
"""
import bisect
import copy
import hashlib
import heapq
import struct
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

import numpy as np
import zstandard as zstd

MAGIC = b"IQLG"
VERSION = 2
FLAG_HAS_SEQ = 1
CHUNK_TAG = 0x4B
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

CAN_SERVICES = ("can", "sendcan")
CLOG_SERVICES = frozenset(CAN_SERVICES)
PROCLOG_SERVICE = "procLog"
PROC_ROW = struct.Struct("<BiffffqiidQQi")
CPU_ROW = struct.Struct("<q7f")
MEM_ROW = struct.Struct("<8Q")

COMPRESSION_LEVEL = 6
WINDOW_LOG = 23
CHUNK_NANOS = 2_000_000_000
COMPACT_COMPRESSION_LEVEL = 19
COMPACT_WINDOW_LOG = 24
COMPACT = {"level": COMPACT_COMPRESSION_LEVEL, "window_log": COMPACT_WINDOW_LOG, "chunk_nanos": 0, "version": VERSION, "predict": True}

ROOT_POINTER = 0x0001000200000000
LIST_TAG_SHAPE = 0x00010001


class IqlogError(Exception):
  pass


def _put_varint(value: int, out: bytearray) -> None:
  while value > 0x7F:
    out.append((value & 0x7F) | 0x80)
    value >>= 7
  out.append(value)


def _zigzag(value: int) -> int:
  value = ((value + (1 << 63)) & 0xFFFFFFFFFFFFFFFF) - (1 << 63)
  return ((value << 1) ^ (value >> 63)) & 0xFFFFFFFFFFFFFFFF


def _unzigzag(value: int) -> int:
  return (value >> 1) ^ -(value & 1)


class _Cursor:
  __slots__ = ("buf", "pos", "end")

  def __init__(self, buf, pos: int = 0, end: int | None = None):
    self.buf = buf
    self.pos = pos
    self.end = len(buf) if end is None else end

  def varint(self) -> int:
    result = 0
    shift = 0
    buf = self.buf
    pos = self.pos
    while True:
      if pos >= self.end:
        raise IqlogError("truncated varint")
      b = buf[pos]
      pos += 1
      result |= (b & 0x7F) << shift
      if b < 0x80:
        self.pos = pos
        return result
      shift += 7
      if shift > 63:
        raise IqlogError("varint overflow")

  def take(self, n: int):
    if self.pos + n > self.end:
      raise IqlogError("truncated block")
    view = self.buf[self.pos:self.pos + n]
    self.pos += n
    return view

  def block(self) -> "_Cursor":
    n = self.varint()
    if self.pos + n > self.end:
      raise IqlogError("truncated block")
    c = _Cursor(self.buf, self.pos, self.pos + n)
    self.pos += n
    return c

  def done(self) -> bool:
    return self.pos >= self.end


def _varints(c: _Cursor, count: int) -> np.ndarray:
  if count == 0:
    return np.zeros(0, dtype=np.uint64)
  buf = np.frombuffer(c.buf, dtype=np.uint8, count=c.end - c.pos, offset=c.pos)
  ends = np.flatnonzero(buf < 0x80)
  if len(ends) < count:
    raise IqlogError("truncated varint")
  ends = ends[:count]
  starts = np.empty(count, dtype=np.int64)
  starts[0] = 0
  starts[1:] = ends[:-1] + 1
  lengths = ends - starts + 1
  if lengths.max() > 10:
    raise IqlogError("varint overflow")
  used = int(ends[-1]) + 1
  if lengths.max() == 1:
    values = buf[:used].astype(np.uint64)
  else:
    within = np.arange(used, dtype=np.int64) - np.repeat(starts, lengths)
    shifted = (buf[:used].astype(np.uint64) & np.uint64(0x7F)) << (np.uint64(7) * within.astype(np.uint64))
    values = np.add.reduceat(shifted, starts)
  c.pos += used
  return values


def _delta_rows(rows: np.ndarray, prev: np.ndarray | None) -> np.ndarray:
  out = rows.copy()
  out[1:] -= rows[:-1]
  if prev is not None and len(rows):
    out[0] -= prev
  return out


def _undelta_columns(columns: np.ndarray, prev: np.ndarray | None) -> np.ndarray:
  if prev is not None and columns.shape[1]:
    columns = columns.copy()
    columns[:, 0] += prev
  return np.cumsum(columns, axis=1, dtype=np.uint8).T


def _unpack_rows(blob, count: int, width: int, prev: np.ndarray | None) -> tuple[np.ndarray, np.ndarray | None]:
  if width == 0 or count == 0:
    return np.zeros((count, width), dtype=np.uint8), prev
  columns = np.frombuffer(blob, dtype=np.uint8, count=count * width).reshape(width, count)
  rows = np.ascontiguousarray(_undelta_columns(columns, prev))
  return rows, rows[-1].copy()


def _list32_ranges(msg: bytes) -> list[tuple[int, int]] | None:
  if len(msg) < 16 or len(msg) % 8:
    return None
  count = struct.unpack_from("<I", msg)[0] + 1
  header = (4 + 4 * count + 7) & ~7
  if count > 512 or header + 8 > len(msg):
    return None
  sizes = struct.unpack_from(f"<{count}I", msg, 4)
  bases = [header]
  for size in sizes:
    bases.append(bases[-1] + 8 * size)
  if bases[-1] != len(msg):
    return None
  pending = [header]
  seen = set()
  queued = 0
  ranges = set()
  protected = [(0, header)]
  while pending:
    p = pending.pop()
    if p in seen:
      continue
    if p < header or p + 8 > len(msg) or p % 8:
      return None
    seen.add(p)
    protected.append((p, p + 8))
    word = struct.unpack_from("<Q", msg, p)[0]
    if not word:
      continue
    kind = word & 3
    if kind == 2:
      segment = word >> 32
      if word & 4 or segment >= count:
        return None
      landing = bases[segment] + ((word & 0xFFFFFFFF) >> 3) * 8
      queued += 1
      if landing + 8 > bases[segment + 1] or queued > len(msg) // 8:
        return None
      pending.append(landing)
      continue
    offset = (word & 0xFFFFFFFF) >> 2
    if offset & (1 << 29):
      offset -= 1 << 30
    start = p + 8 + 8 * offset
    segment = next((i for i in range(count) if bases[i] <= p < bases[i + 1]), None)
    if segment is None or start < bases[segment] or start > bases[segment + 1]:
      return None
    if kind == 0:
      data_words, pointer_words = (word >> 32) & 0xFFFF, word >> 48
      end = start + 8 * (data_words + pointer_words)
      queued += pointer_words
      if end > bases[segment + 1] or queued > len(msg) // 8:
        return None
      protected.append((start, end))
      pending.extend(start + 8 * (data_words + j) for j in range(pointer_words))
    elif kind == 1:
      element, length = (word >> 32) & 7, word >> 35
      if element == 7:
        end = start + 8 * (length + 1)
        if end > bases[segment + 1]:
          return None
        tag = struct.unpack_from("<Q", msg, start)[0]
        n, data_words, pointer_words = (tag & 0xFFFFFFFF) >> 2, (tag >> 32) & 0xFFFF, tag >> 48
        queued += n * pointer_words
        if tag & 3 or n > len(msg) // 8 or n * (data_words + pointer_words) != length or queued > len(msg) // 8:
          return None
        protected.append((start, end))
        pending.extend(start + 8 * (1 + i * (data_words + pointer_words) + data_words + j)
                       for i in range(n if pointer_words else 0) for j in range(pointer_words))
      else:
        bits = (0, 1, 8, 16, 32, 64, 64)[element]
        end = start + ((bits * length + 63) // 64) * 8
        if end > bases[segment + 1]:
          return None
        if element == 4 and length >= 3:
          ranges.add((start, length))
        else:
          protected.append((start, end))
        if element == 6:
          queued += length
          if queued > len(msg) // 8:
            return None
          pending.extend(start + 8 * j for j in range(length))
    else:
      return None
  ordered = sorted(ranges)
  for i, (start, length) in enumerate(ordered):
    end = start + 4 * length
    if i and ordered[i - 1][0] + 4 * ordered[i - 1][1] > start:
      return None
    if any(start < hi and end > lo for lo, hi in protected):
      return None
  return ordered


def _predict_float32(previous: np.ndarray, before: np.ndarray) -> np.ndarray:
  a, b = previous.astype(np.uint64), before.astype(np.uint64)
  ea, eb = (a >> np.uint64(23)) & np.uint64(255), (b >> np.uint64(23)) & np.uint64(255)
  invalid = (ea >= 254) | (eb == 255)
  doubled = np.where(ea == 0, (a & np.uint64(0x80000000)) | ((a & np.uint64(0x7FFFFF)) << np.uint64(1)),
                     a + np.uint64(1 << 23))
  ea = (doubled >> np.uint64(23)) & np.uint64(255)
  sa = ((doubled & np.uint64(0x7FFFFF)) | np.where(ea != 0, np.uint64(1 << 23), np.uint64(0))) << np.uint64(3)
  sb = ((b & np.uint64(0x7FFFFF)) | np.where(eb != 0, np.uint64(1 << 23), np.uint64(0))) << np.uint64(3)
  ea, eb = np.maximum(ea, 1), np.maximum(eb, 1)
  exponent = np.maximum(ea, eb)

  def align(value, delta):
    shift = np.minimum(delta, np.uint64(63))
    mask = (np.uint64(1) << shift) - np.uint64(1)
    return (value >> shift) | ((value & mask) != 0).astype(np.uint64)

  sa, sb = align(sa, exponent - ea), align(sb, exponent - eb)
  signed_a = np.where(doubled & np.uint64(0x80000000), -sa.astype(np.int64), sa.astype(np.int64))
  signed_b = np.where(b & np.uint64(0x80000000), sb.astype(np.int64), -sb.astype(np.int64))
  total = signed_a + signed_b
  sign = np.where(total < 0, np.uint64(0x80000000), np.uint64(0))
  magnitude = np.abs(total).astype(np.uint64)
  overflow = magnitude >= np.uint64(1 << 27)
  magnitude = np.where(overflow, (magnitude >> np.uint64(1)) | (magnitude & np.uint64(1)), magnitude)
  exponent += overflow.astype(np.uint64)
  for shift in (16, 8, 4, 2, 1):
    use = (magnitude != 0) & (magnitude < np.uint64(1 << (27 - shift))) & (exponent > shift)
    magnitude = np.where(use, magnitude << np.uint64(shift), magnitude)
    exponent -= np.where(use, np.uint64(shift), np.uint64(0))
  remainder = magnitude & np.uint64(7)
  rounded = (magnitude >> np.uint64(3)) + ((remainder > 4) | ((remainder == 4) & ((magnitude >> np.uint64(3)) & 1 != 0)))
  carry = rounded >= np.uint64(1 << 24)
  rounded = np.where(carry, rounded >> np.uint64(1), rounded)
  exponent += carry.astype(np.uint64)
  result = sign | (np.where(rounded >= (1 << 23), exponent, np.uint64(0)) << np.uint64(23)) | (rounded & np.uint64(0x7FFFFF))
  negative_zero = ((magnitude == 0) & ((doubled & np.uint64(0x7FFFFFFF)) == 0) & ((b & np.uint64(0x7FFFFFFF)) == 0) &
                   ((doubled & np.uint64(0x80000000)) != 0) & ((b & np.uint64(0x80000000)) == 0))
  result = np.where(negative_zero, np.uint64(0x80000000), result)
  return np.where(invalid | (exponent >= 255), np.uint64(0), result).astype("<u4")


def _predict_grid_float32(previous: np.ndarray, before: np.ndarray, points) -> np.ndarray:
  shape = previous.shape
  a = previous.ravel().tolist()
  b = before.ravel().tolist()
  points = np.broadcast_to(points, shape).ravel().tolist()
  out = []
  for pa, pb, point in zip(a, b, points, strict=True):
    ea, eb = (pa >> 23) & 255, (pb >> 23) & 255
    if ea == 255 or eb == 255:
      out.append(0)
      continue
    ea, eb = max(ea, 1) - 150, max(eb, 1) - 150
    exponent = max(ea, eb) - 24

    def fixed(bits, e, exponent=exponent):
      significand = (bits & 0x7FFFFF) | (1 << 23 if bits & 0x7F800000 else 0)
      shift = e - exponent
      value = (significand << shift) if shift >= 0 else (significand >> -shift)
      return -value if bits & 0x80000000 else value

    va, vb = fixed(pa, ea), fixed(pb, eb)
    numerator, denominator = 2 * point - 1, 2 * point - 3
    value = va * denominator + (va - vb) * numerator
    value = (abs(value) // denominator) * (-1 if value < 0 else 1)
    out.append(_fixed_to_float32(value, exponent))
  return np.asarray(out, dtype="<u4").reshape(shape)


def _spatial_rows(rows: np.ndarray, mode: int, inverse: bool = False) -> np.ndarray | None:
  if mode == 0:
    return rows
  if mode not in (1, 2, 3, 4, 5) or not len(rows):
    return None
  ranges = _list32_ranges(rows[0].tobytes())
  if ranges is None or (mode == 5 and any(count > 128 for _, count in ranges)) or any(
    _list32_ranges(row.tobytes()) != ranges for row in rows[1:]
  ):
    return None
  out = rows.copy()
  grouped = defaultdict(list)
  for start, count in ranges:
    grouped[count].append(start)
  for count, starts in grouped.items():
    values = np.concatenate([np.ascontiguousarray(rows[:, start:start + 4 * count]).view("<u4") for start in starts])
    result = values.copy()
    if inverse:
      result[:, 1] += result[:, 0]
      for j in range(2, count):
        if mode == 1:
          prediction = result[:, j - 1]
        elif mode == 2:
          prediction = 2 * result[:, j - 1] - result[:, j - 2]
        elif mode == 3:
          prediction = _predict_float32(result[:, j - 1], result[:, j - 2])
        elif mode == 5:
          prediction = _predict_grid_float32(result[:, j - 1], result[:, j - 2], j)
        else:
          delta = (result[:, j - 1].astype(np.int64) - result[:, j - 2].astype(np.int64)) * (2 * j - 1)
          prediction = (result[:, j - 1].astype(np.int64) + (np.abs(delta) // (2 * j - 3)) * np.sign(delta)).astype("<u4")
        result[:, j] += prediction
    else:
      result[:, 1] -= values[:, 0]
      if mode == 1:
        prediction = values[:, 1:-1]
      elif mode == 2:
        prediction = 2 * values[:, 1:-1] - values[:, :-2]
      elif mode == 3:
        prediction = _predict_float32(values[:, 1:-1], values[:, :-2])
      elif mode == 5:
        prediction = _predict_grid_float32(values[:, 1:-1], values[:, :-2], np.arange(2, count))
      else:
        j = np.arange(2, count, dtype=np.int64)
        delta = (values[:, 1:-1].astype(np.int64) - values[:, :-2].astype(np.int64)) * (2 * j - 1)
        prediction = (values[:, 1:-1].astype(np.int64) + (np.abs(delta) // (2 * j - 3)) * np.sign(delta)).astype("<u4")
      result[:, 2:] -= prediction
    for i, start in enumerate(starts):
      out[:, start:start + 4 * count] = result[i * len(rows):(i + 1) * len(rows)].view(np.uint8).reshape(len(rows), 4 * count)
  return out


def _packed_generic(rows: list[bytes], width: int, prev: np.ndarray | None, mode: int) -> bytes | None:
  a = np.frombuffer(b"".join(rows), dtype=np.uint8).reshape(len(rows), width)
  a = _spatial_rows(a, mode)
  if a is None:
    return None
  if prev is not None:
    p = _spatial_rows(prev.reshape(1, width), mode)
    if p is None:
      return None
    prev = p[0]
  return _delta_rows(a, prev).T.tobytes()


def _generic_mode(service: str) -> int:
  return 3 if service == "modelV2" else (5 if service == "longitudinalPlan" else 0)


def parse_can_event(msg: bytes):
  n_bytes = len(msg)
  if n_bytes < 48 or n_bytes % 8:
    return None
  seg_count, seg_words, root, mono, word1, list_ptr, tag = struct.unpack_from("<IIQQQQQ", msg, 0)
  if seg_count != 0 or seg_words * 8 + 8 != n_bytes or root != ROOT_POINTER:
    return None
  n = (tag & 0xFFFFFFFF) >> 2
  if tag & 3 or tag >> 32 != LIST_TAG_SHAPE or list_ptr != (1 | (7 << 32) | ((2 * n) << 35)):
    return None
  frames = []
  blob = 48 + 16 * n
  if blob > n_bytes:
    return None
  for i in range(n):
    p = 48 + 16 * i
    address, bus_time, src, pad, data_ptr = struct.unpack_from("<IHBBQ", msg, p)
    length = data_ptr >> 35
    if pad or data_ptr & 0x7FFFFFFFF != (1 | (((blob - p - 16) >> 3) << 2) | (2 << 32)) or length > 255:
      return None
    padded = (length + 7) & ~7
    if blob + padded > n_bytes or any(msg[blob + length:blob + padded]):
      return None
    frames.append((address, src, bus_time, bytes(msg[blob:blob + length])))
    blob += padded
  if blob != n_bytes:
    return None
  return mono, word1, frames


def build_can_event(mono: int, word1: int, frames) -> bytes:
  n = len(frames)
  data_words = sum((len(f[3]) + 7) >> 3 for f in frames)
  out = bytearray(struct.pack("<IIQQQQQ", 0, 5 + 2 * n + data_words, ROOT_POINTER, mono, word1,
                              1 | (7 << 32) | ((2 * n) << 35), (n << 2) | (LIST_TAG_SHAPE << 32)))
  blobs = bytearray()
  blob_words = 0
  for i, (address, src, bus_time, data) in enumerate(frames):
    length = len(data)
    offset = 2 * (n - i - 1) + blob_words
    out += struct.pack("<IHBBQ", address, bus_time, src, 0, 1 | (offset << 2) | (2 << 32) | (length << 35))
    blobs += data
    pad = (-length) & 7
    if pad:
      blobs += bytes(pad)
    blob_words += (length + 7) >> 3
  out += blobs
  return bytes(out)


def split_capnp_stream(raw: bytes) -> list[bytes]:
  out = []
  pos = 0
  n = len(raw)
  while pos + 8 <= n:
    seg_count = struct.unpack_from("<I", raw, pos)[0] + 1
    header = (4 + 4 * seg_count + 7) & ~7
    if pos + header > n:
      break
    size = header + 8 * sum(struct.unpack_from(f"<{seg_count}I", raw, pos + 4))
    if pos + size > n:
      break
    out.append(raw[pos:pos + size])
    pos += size
  return out


def event_mono_time(msg: bytes) -> int:
  try:
    seg_count = struct.unpack_from("<I", msg, 0)[0] + 1
    header = (4 + 4 * seg_count + 7) & ~7
    root = struct.unpack_from("<Q", msg, header)[0]
    if root & 3 or not (root >> 32) & 0xFFFF:
      return 0
    offset = header + 8 + 8 * ((root & 0xFFFFFFFF) >> 2)
    return struct.unpack_from("<Q", msg, offset)[0]
  except struct.error:
    return 0


@dataclass
class _CanState:
  keys: dict = field(default_factory=dict)
  key_list: list = field(default_factory=list)
  last_rows: dict = field(default_factory=dict)
  prev_mono: int = 0


def _pack_can_rows(rows: list[bytes], width: int, prev: np.ndarray | None, mode: int) -> bytes:
  if not width or not rows:
    return b""
  a = np.frombuffer(b"".join(rows), dtype=np.uint8).reshape(len(rows), width)
  operation = mode % 3
  if operation == 0:
    a = _delta_rows(a, prev)
  elif operation == 1:
    original = a
    a = a.copy()
    a[1:] ^= original[:-1]
    if prev is not None:
      a[0] ^= prev
  if mode >= 3:
    return np.packbits(np.unpackbits(a, axis=1, bitorder="little").T, axis=1, bitorder="little").tobytes()
  return a.T.tobytes()


def _unpack_can_rows(blob, count: int, width: int, prev: np.ndarray | None, mode: int) -> tuple[np.ndarray, np.ndarray | None]:
  if mode > 5:
    raise IqlogError("unknown CAN prediction")
  if not width or not count:
    return np.zeros((count, width), dtype=np.uint8), prev
  if mode >= 3:
    planes = np.frombuffer(blob, dtype=np.uint8).reshape(width * 8, (count + 7) // 8)
    bits = np.unpackbits(planes, axis=1, count=count, bitorder="little").T
    rows = np.packbits(bits, axis=1, bitorder="little")
  else:
    rows = np.frombuffer(blob, dtype=np.uint8).reshape(width, count).T.copy()
  operation = mode % 3
  if operation == 0:
    if prev is not None:
      rows[0] += prev
    rows = np.cumsum(rows, axis=0, dtype=np.uint8)
  elif operation == 1:
    if prev is not None:
      rows[0] ^= prev
    rows = np.bitwise_xor.accumulate(rows, axis=0)
  return rows, rows[-1].copy()


def _pack_can_echo(rows: list[bytes], key: tuple, aliases: dict) -> bytes | None:
  if key[1] >= 128:
    return None
  source_key = (key[0], key[1] + 128, key[2], key[3])
  source = aliases.get(source_key)
  if not source:
    return None
  lookup = defaultdict(list)
  for i, row in enumerate(source):
    lookup[row].append(i)
  references = bytearray()
  literals = []
  previous = -1
  hits = 0
  for row in rows:
    indexes = lookup.get(row)
    if not indexes:
      _put_varint(0, references)
      literals.append(row)
      continue
    position = bisect.bisect_left(indexes, previous + 1)
    index = indexes[position] if position < len(indexes) else indexes[-1]
    _put_varint(_zigzag(index - previous) + 1, references)
    previous = index
    hits += 1
  if not hits:
    return None
  out = bytearray(struct.pack("<IBHB", *source_key))
  residual = _pack_can_rows(literals, key[3], None, 0)
  for column in (references, residual):
    _put_varint(len(column), out)
    out += column
  out += hashlib.sha256(b"".join(rows)).digest()
  return bytes(out)


def _unpack_can_echo(c: _Cursor, count: int, width: int, aliases: dict) -> tuple[np.ndarray, np.ndarray | None]:
  source_key = struct.unpack("<IBHB", c.take(8))
  if source_key[3] != width:
    raise IqlogError("CAN echo width mismatch")
  references = c.block()
  residual = c.block()
  expected = bytes(c.take(32))
  indexes = []
  previous = -1
  missing = 0
  for _ in range(count):
    value = references.varint()
    if value == 0:
      indexes.append(None)
      missing += 1
    else:
      previous += _unzigzag(value - 1)
      indexes.append(previous)
  literals, _ = _unpack_can_rows(residual.take(missing * width), missing, width, None, 0)
  if not references.done() or not residual.done():
    raise IqlogError("CAN echo column mismatch")
  source = aliases.get(source_key, [])
  rows = []
  position = 0
  for index in indexes:
    if index is None:
      rows.append(literals[position].tobytes())
      position += 1
    elif index < 0 or index >= len(source):
      raise IqlogError("missing CAN echo input")
    else:
      rows.append(source[index])
  raw = b"".join(rows)
  if hashlib.sha256(raw).digest() != expected:
    raise IqlogError("CAN echo hash mismatch")
  out = np.frombuffer(raw, dtype=np.uint8).reshape(count, width)
  return out, out[-1].copy() if count and width else None


def _encode_can_block(state: _CanState, events: list, version: int = 1, predict: bool = False, aliases: dict | None = None) -> bytes:
  monos = []
  words = []
  counts = bytearray()
  key_col = bytearray()
  new_keys = bytearray()
  n_new = 0
  per_key: dict[int, list[bytes]] = {}
  for mono, word1, frames in events:
    monos.append(_zigzag(mono - state.prev_mono))
    state.prev_mono = mono
    words.append(word1)
    _put_varint(len(frames), counts)
    for address, src, bus_time, data in frames:
      k = (address, src, bus_time, len(data))
      idx = state.keys.get(k)
      if idx is None:
        idx = len(state.key_list)
        state.keys[k] = idx
        state.key_list.append(k)
        new_keys += struct.pack("<IBHB", address, src, bus_time, len(data))
        n_new += 1
      _put_varint(idx, key_col)
      per_key.setdefault(idx, []).append(data)

  data_col = bytearray()
  for idx, rows in per_key.items():
    width = state.key_list[idx][3]
    prev = state.last_rows.get(idx)
    packed = _pack_can_rows(rows, width, prev, 0)
    mode = 0
    if predict and width and len(rows) >= 16:
      selector = zstd.ZstdCompressor(level=3)
      best = len(selector.compress(packed))
      for candidate_mode in range(1, 6):
        candidate = _pack_can_rows(rows, width, prev, candidate_mode)
        size = len(selector.compress(candidate))
        if size + 8 < best:
          packed, mode, best = candidate, candidate_mode, size
      if aliases:
        candidate = _pack_can_echo(rows, state.key_list[idx], aliases)
        if candidate is not None and len(selector.compress(candidate)) + 8 < best:
          packed, mode = candidate, 6
    if version >= 2:
      _put_varint(mode, data_col)
    data_col += packed
    if width and rows:
      state.last_rows[idx] = np.frombuffer(rows[-1], dtype=np.uint8).copy()

  out = bytearray()
  _put_varint(len(events), out)
  _put_varint(n_new, out)
  out += new_keys
  out += np.array(monos, dtype="<u8").view(np.uint8).reshape(-1, 8).T.tobytes()
  out += np.array(words, dtype="<u8").view(np.uint8).reshape(-1, 8).T.tobytes()
  for col in (counts, key_col, data_col):
    _put_varint(len(col), out)
    out += col
  return bytes(out)


def _decode_can_block(state: _CanState, c: _Cursor, version: int = 1, aliases: dict | None = None) -> list[bytes]:
  n_events = c.varint()
  n_new = c.varint()
  for _ in range(n_new):
    address, src, bus_time, length = struct.unpack("<IBHB", c.take(8))
    k = (address, src, bus_time, length)
    state.keys[k] = len(state.key_list)
    state.key_list.append(k)
  monos = np.frombuffer(c.take(8 * n_events), dtype=np.uint8).reshape(8, n_events).T.copy().view("<u8").ravel()
  words = np.frombuffer(c.take(8 * n_events), dtype=np.uint8).reshape(8, n_events).T.copy().view("<u8").ravel()
  counts = _varints(c.block(), n_events).astype(np.int64)
  n_frames = int(counts.sum())
  key_ids = _varints(c.block(), n_frames).astype(np.int64)
  data_c = c.block()
  if n_frames and int(key_ids.max()) >= len(state.key_list):
    raise IqlogError("unknown CAN key")

  keys = np.array(state.key_list, dtype=np.uint64).reshape(-1, 4) if state.key_list else np.zeros((0, 4), dtype=np.uint64)
  order_keys, first_pos, key_counts = np.unique(key_ids, return_index=True, return_counts=True)
  appearance = np.argsort(first_pos, kind="stable")
  row_base = np.zeros(len(state.key_list) + 1, dtype=np.int64)
  chunks = []
  pos = 0
  for k_i in appearance:
    idx = int(order_keys[k_i])
    count = int(key_counts[k_i])
    width = state.key_list[idx][3]
    mode = data_c.varint() if version >= 2 else 0
    if mode == 6:
      rows, state.last_rows[idx] = _unpack_can_echo(data_c, count, width, aliases or {})
    else:
      size = width * 8 * ((count + 7) // 8) if mode >= 3 else count * width
      rows, state.last_rows[idx] = _unpack_can_rows(data_c.take(size), count, width, state.last_rows.get(idx), mode)
    row_base[idx] = pos
    chunks.append(rows.reshape(-1))
    pos += count * width
  payload = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.uint8)

  rank = np.empty(n_frames, dtype=np.int64)
  if n_frames:
    sort = np.argsort(key_ids, kind="stable")
    sorted_ids = key_ids[sort]
    group_start = np.r_[0, np.flatnonzero(np.diff(sorted_ids)) + 1]
    rank[sort] = np.arange(n_frames) - np.repeat(group_start, np.diff(np.r_[group_start, n_frames]))

  frame_keys = keys[key_ids] if n_frames else np.zeros((0, 4), dtype=np.uint64)
  lengths = frame_keys[:, 3].astype(np.int64)
  data_words = (lengths + 7) >> 3
  event_of_frame = np.repeat(np.arange(n_events), counts)
  frame_start = np.r_[0, np.cumsum(counts)[:-1]] if n_events else np.zeros(0, dtype=np.int64)
  index_in_event = np.arange(n_frames) - frame_start[event_of_frame] if n_frames else np.zeros(0, dtype=np.int64)
  event_data_words = np.zeros(n_events, dtype=np.int64)
  if n_frames:
    np.add.at(event_data_words, event_of_frame, data_words)
  event_words_start = np.cumsum(event_data_words) - event_data_words
  blob_words_before = np.cumsum(data_words) - data_words - (event_words_start[event_of_frame] if n_frames else 0)
  event_words = 6 + 2 * counts + event_data_words
  event_start = np.r_[0, np.cumsum(event_words)[:-1]] if n_events else np.zeros(0, dtype=np.int64)

  out = np.zeros(int(event_words.sum()), dtype="<u8")
  deltas = (monos >> np.uint64(1)) ^ (np.uint64(0) - (monos & np.uint64(1)))
  mono_values = np.cumsum(np.r_[np.uint64(state.prev_mono), deltas].astype(np.uint64), dtype=np.uint64)[1:]
  if n_events:
    state.prev_mono = int(mono_values[-1])
  n_u = counts.astype(np.uint64)
  out[event_start] = (5 + 2 * n_u + event_data_words.astype(np.uint64)) << np.uint64(32)
  out[event_start + 1] = np.uint64(ROOT_POINTER)
  out[event_start + 2] = mono_values
  out[event_start + 3] = words
  out[event_start + 4] = np.uint64(1 | (7 << 32)) | ((2 * n_u) << np.uint64(35))
  out[event_start + 5] = (n_u << np.uint64(2)) | np.uint64(LIST_TAG_SHAPE << 32)
  if n_frames:
    struct_pos = event_start[event_of_frame] + 6 + 2 * index_in_event
    out[struct_pos] = frame_keys[:, 0] | (frame_keys[:, 2] << np.uint64(32)) | (frame_keys[:, 1] << np.uint64(48))
    offsets = (2 * (counts[event_of_frame] - index_in_event - 1) + blob_words_before).astype(np.uint64)
    out[struct_pos + 1] = np.uint64(1 | (2 << 32)) | (offsets << np.uint64(2)) | (frame_keys[:, 3] << np.uint64(35))
    raw_out = out.view(np.uint8)
    total = int(lengths.sum())
    if total:
      dest_start = 8 * (event_start[event_of_frame] + 6 + 2 * counts[event_of_frame] + blob_words_before)
      src_start = row_base[key_ids] + rank * lengths
      within = np.arange(total) - np.repeat(np.cumsum(lengths) - lengths, lengths)
      raw_out[np.repeat(dest_start, lengths) + within] = payload[np.repeat(src_start, lengths) + within]

  buf = out.tobytes()
  bounds = (8 * event_start).tolist()
  sizes = (8 * event_words).tolist()
  return [buf[b:b + n] for b, n in zip(bounds, sizes, strict=True)]


def parse_proclog_event(msg: bytes):
  from iqpilot.cereal import log as capnp_log
  try:
    with capnp_log.Event.from_bytes(msg) as evt:
      if evt.which() != PROCLOG_SERVICE:
        return None
      pl = evt.procLog
      cpus = [CPU_ROW.pack(c.cpuNum, c.user, c.nice, c.system, c.idle, c.iowait, c.irq, c.softirq) for c in pl.cpuTimes]
      m = pl.mem
      mem = MEM_ROW.pack(m.total, m.free, m.available, m.buffers, m.cached, m.active, m.inactive, m.shared)
      procs = []
      for p in pl.procs:
        row = PROC_ROW.pack(p.state, p.ppid, p.cpuUser, p.cpuSystem, p.cpuChildrenUser, p.cpuChildrenSystem, p.priority, p.nice,
                            p.numThreads, p.startTime, p.memVms, p.memRss, p.processor)
        procs.append((p.pid, row, (p.name.encode(), p.exe.encode(), tuple(a.encode() for a in p.cmdline))))
      return evt.logMonoTime, bool(evt.valid), cpus, mem, procs
  except Exception:
    return None


def build_proclog_event(mono: int, valid: bool, cpus: list[bytes], mem: bytes, procs: list) -> bytes:
  from iqpilot.cereal import log as capnp_log
  msg = capnp_log.Event.new_message(valid=valid, logMonoTime=mono)
  pl = msg.init(PROCLOG_SERVICE)
  lst = pl.init("procs", len(procs))
  for i, (pid, row, (name, exe, cmdline)) in enumerate(procs):
    p = lst[i]
    (p.state, p.ppid, p.cpuUser, p.cpuSystem, p.cpuChildrenUser, p.cpuChildrenSystem, p.priority, p.nice, p.numThreads,
     p.startTime, p.memVms, p.memRss, p.processor) = PROC_ROW.unpack(row)
    p.pid = pid
    p.name = name.decode()
    p.exe = exe.decode()
    args = p.init("cmdline", len(cmdline))
    for j, a in enumerate(cmdline):
      args[j] = a.decode()
  cl = pl.init("cpuTimes", len(cpus))
  for i, row in enumerate(cpus):
    c = cl[i]
    c.cpuNum, c.user, c.nice, c.system, c.idle, c.iowait, c.irq, c.softirq = CPU_ROW.unpack(row)
  m = pl.mem
  m.total, m.free, m.available, m.buffers, m.cached, m.active, m.inactive, m.shared = MEM_ROW.unpack(mem)
  return msg.to_bytes()


@dataclass
class _ProcLogState:
  prev_mono: int = 0
  rows: dict = field(default_factory=dict)
  texts: dict = field(default_factory=dict)
  cpu_rows: dict = field(default_factory=dict)
  mem_row: bytes | None = None


def _put_text(b: bytes, out: bytearray) -> None:
  _put_varint(len(b), out)
  out += b


def _delta_bytes(cur: bytes, prev: bytes | None) -> bytes:
  if prev is None:
    return cur
  return bytes((a - b) & 0xFF for a, b in zip(cur, prev, strict=True))


def _undelta_bytes(delta: bytes, prev: bytes | None) -> bytes:
  if prev is None:
    return bytes(delta)
  return bytes((a + b) & 0xFF for a, b in zip(delta, prev, strict=True))


def _transpose(rows: list[bytes], width: int) -> bytes:
  if not rows:
    return b""
  return np.frombuffer(b"".join(rows), dtype=np.uint8).reshape(len(rows), width).T.tobytes()


def _untranspose(blob, count: int, width: int) -> list[bytes]:
  if count == 0:
    return []
  a = np.frombuffer(blob, dtype=np.uint8, count=count * width).reshape(width, count).T
  return [a[i].tobytes() for i in range(count)]


def _encode_proclog_block(state: _ProcLogState, events: list) -> bytes:
  head = bytearray()
  pid_col = bytearray()
  flag_col = bytearray()
  text_col = bytearray()
  cpu_rows: list[bytes] = []
  mem_rows: list[bytes] = []
  proc_rows: list[bytes] = []
  for mono, valid, cpus, mem, procs in events:
    _put_varint(_zigzag(mono - state.prev_mono), head)
    state.prev_mono = mono
    head.append(1 if valid else 0)
    _put_varint(len(cpus), head)
    _put_varint(len(procs), head)
    for i, row in enumerate(cpus):
      cpu_rows.append(_delta_bytes(row, state.cpu_rows.get(i)))
      state.cpu_rows[i] = row
    mem_rows.append(_delta_bytes(mem, state.mem_row))
    state.mem_row = mem
    last_pid = 0
    rows, texts = {}, {}
    for pid, row, text in procs:
      _put_varint(_zigzag(pid - last_pid), pid_col)
      last_pid = pid
      if state.texts.get(pid) == text:
        flag_col.append(0)
      else:
        flag_col.append(1)
        name, exe, cmdline = text
        _put_text(name, text_col)
        _put_text(exe, text_col)
        _put_varint(len(cmdline), text_col)
        for a in cmdline:
          _put_text(a, text_col)
      proc_rows.append(_delta_bytes(row, state.rows.get(pid)))
      rows[pid] = row
      texts[pid] = text
    state.rows, state.texts = rows, texts

  out = bytearray()
  _put_varint(len(events), out)
  for col in (head, pid_col, flag_col, text_col, _transpose(cpu_rows, CPU_ROW.size), _transpose(mem_rows, MEM_ROW.size),
              _transpose(proc_rows, PROC_ROW.size)):
    _put_varint(len(col), out)
    out += col
  return bytes(out)


def _decode_proclog_block(state: _ProcLogState, c: _Cursor) -> list[bytes]:
  n_events = c.varint()
  head = c.block()
  pid_c = c.block()
  flag_c = c.block()
  text_c = c.block()
  cpu_c = c.block()
  mem_c = c.block()
  proc_c = c.block()
  shapes = []
  for _ in range(n_events):
    state.prev_mono = (state.prev_mono + _unzigzag(head.varint())) & 0xFFFFFFFFFFFFFFFF
    valid = bool(head.take(1)[0])
    shapes.append((state.prev_mono, valid, head.varint(), head.varint()))
  n_cpu = sum(s[2] for s in shapes)
  n_proc = sum(s[3] for s in shapes)
  cpu_rows = _untranspose(cpu_c.take(n_cpu * CPU_ROW.size), n_cpu, CPU_ROW.size)
  mem_rows = _untranspose(mem_c.take(n_events * MEM_ROW.size), n_events, MEM_ROW.size)
  proc_rows = _untranspose(proc_c.take(n_proc * PROC_ROW.size), n_proc, PROC_ROW.size)
  flags = flag_c.take(n_proc)

  def text() -> bytes:
    return bytes(text_c.take(text_c.varint()))

  out = []
  ci = pi = 0
  for k, (mono, valid, ncpu, nproc) in enumerate(shapes):
    cpus = []
    for i in range(ncpu):
      row = _undelta_bytes(cpu_rows[ci], state.cpu_rows.get(i))
      state.cpu_rows[i] = row
      cpus.append(row)
      ci += 1
    mem = _undelta_bytes(mem_rows[k], state.mem_row)
    state.mem_row = mem
    last_pid = 0
    procs, rows, texts = [], {}, {}
    for _ in range(nproc):
      pid = last_pid + _unzigzag(pid_c.varint())
      last_pid = pid
      if flags[pi]:
        name, exe = text(), text()
        cmdline = tuple(text() for _ in range(text_c.varint()))
        txt = (name, exe, cmdline)
      else:
        txt = state.texts[pid]
      row = _undelta_bytes(proc_rows[pi], state.rows.get(pid))
      pi += 1
      procs.append((pid, row, txt))
      rows[pid] = row
      texts[pid] = txt
    state.rows, state.texts = rows, texts
    out.append(build_proclog_event(mono, valid, cpus, mem, procs))
  return out


POLY_WEIGHTS = (
  (
    12322483703744888, 12150858311174946, 11643611854162028, 10823321869392434, 9726586730135736, 8402507003270964,
    6910614626798099, 5318305185511092, 3697844356127968, 2123035386796878, 665650269517670, -608256942360220,
    -1642020425780156, -2391866449357628, -2830084971470343, -2947687348412304, -2756352732342782, -2289449945140702,
    -1601905820652269, -768675214199332, 118447915406740, 955954739721272, 1635973292390081, 2056155674360289,
    2132424501818496, 1814918159718032, 1107490217379398, 91134156268177, -1048279646322459, -1987551940336812,
    -2228569101800357, -1055149782850402, 2516126405258486,
  ),
  (
    -17639903153576478, -17179789207938444, -15823987137464632, -13645021195567962, -10760144230829580, -7326008687087374,
    -3531410725057764, 411687813006485, 4278596382270562, 7843469952668665, 10891640267582360, 13232265454920852,
    14710800809816908, 15220735076300734, 14713978063452588, 13209226939680828, 10797580056912862, 7644608664632731,
    3988038381838580, 130133803139789, -3576178876646800, -6748474826896181, -9004361233921963, -10000516233281884,
    -9482435204707354, -7346142004579568, -3713181202734573, 979734117768629, 5874985947420180, 9570734781221764,
    9978472859632870, 4159838693434516, -11858974145411274,
  ),
  (
    6712536673820800, 6502589658969220, 5884955871728597, 4895683783837499, 3592959019853798, 2054317051179869,
    372851840767426, -1347468688425877, -2997237810139966, -4467621547564362, -5656740715008554, -6476185863340758,
    -6857395866023340, -6757599204555626, -6164985334112525, -5102741832148764, -3631561354717188, -1850190747231262,
    106437021620072, 2071979112115399, 3856889939233550, 5260613537226698, 6088347206404731, 6172994163522923,
    5402954595183862, 3756436191684502, 1342996916760996, -1546935553298754, -4383791609681742, -6331026920704636,
    -6166889603565537, -2194916212640245, 7857746279249171,
  ),
  (
    -935347264772641, -903402711458956, -809523531644651, -659478232655060, -462567236213150, -231161644985955,
    19923679699866, 274203924422287, 514420837228923, 723532398194320, 885760724232589, 987657912699677,
    1019144155590558, 974467083408232, 853025925052320, 659998697346477, 406705265094894, 110633739829642,
    -204947687318426, -511876755921036, -778569639750952, -972173966230901, -1061501747315184, -1020846990015099,
    -834798127507881, -504160784497652, -53111763225872, 462289490742867, 944100311104594, 1240868117185744,
    1134235226786638, 323627425457415, -1591126830563623,
  ),
  (
    43068627162784, 41519184333323, 36968898457794, 29707020288577, 20199517950886, 9065393971217,
    -2955487439663, -15042079406011, -26338073281775, -36002516009942, -43263297552116, -47471401010125,
    -48153527077676, -45060423476336, -38207969046347, -27907781179012, -14783834293651, 228703921664,
    15906492770115, 30787250555198, 43249834570892, 51630086288747, 54377639941489, 50259173686478,
    38613863516112, 19667081066063, -5091342544040, -32457683719107, -56986840144082, -70379626200553,
    -60777403974798, -11956322803833, 97586840677730,
  ),
)


def _round_binary(value: int, shift: int) -> int:
  if shift <= 0:
    return value << -shift
  high = value >> shift
  low = value - (high << shift)
  half = 1 << (shift - 1)
  return high + (low > half or (low == half and high & 1))


def _fixed_to_float32(value: int, exponent: int) -> int:
  sign = 0x80000000 if value < 0 else 0
  value = abs(value)
  if not value:
    return sign
  size = value.bit_length()
  actual = size - 1 + exponent
  if actual > 127:
    return sign | 0x7F800000
  if actual < -126:
    return sign | _round_binary(value, -149 - exponent)
  significand = _round_binary(value, size - 24)
  if significand >= 1 << 24:
    significand >>= 1
    actual += 1
  if actual > 127:
    return sign | 0x7F800000
  return sign | ((actual + 127) << 23) | (significand & 0x7FFFFF)


def _poly_coefficients(values) -> list[float]:
  if len(values) != 33:
    raise IqlogError("unsupported path shape")
  bits = np.asarray(values, dtype="<f4").view("<u4").tolist()
  if any((b >> 23) & 255 == 255 for b in bits):
    raise IqlogError("non-finite path")
  exponents = [max((b >> 23) & 255, 1) - 150 for b in bits]
  exponent = max(exponents) - 32
  fixed = []
  for b, e in zip(bits, exponents, strict=True):
    significand = (b & 0x7FFFFF) | (1 << 23 if b & 0x7F800000 else 0)
    shift = e - exponent
    value = (significand << shift) if shift >= 0 else (significand >> -shift)
    fixed.append(-value if b & 0x80000000 else value)
  coefficients = [_fixed_to_float32(sum(a * w for a, w in zip(fixed, row, strict=True)), exponent - 56) for row in POLY_WEIGHTS]
  return np.asarray(coefficients, dtype="<u4").view("<f4").tolist()


def _model_frame_id(raw: bytes) -> int | None:
  from iqpilot.cereal import log as capnp_log
  try:
    with capnp_log.Event.from_bytes(raw) as event:
      return event.modelV2.frameId
  except Exception:
    return None


def _regenerate_driving_model(raw: bytes, mono: int, word1: int) -> bytes | None:
  from iqpilot.cereal import log as capnp_log
  try:
    with capnp_log.Event.from_bytes(raw) as event:
      model = event.modelV2
      msg = capnp_log.Event.new_message(logMonoTime=mono, valid=True)
      driving = msg.init("drivingModelData")
      driving.frameId = model.frameId
      driving.frameIdExtra = model.frameIdExtra
      driving.frameDropPerc = model.frameDropPerc
      driving.modelExecutionTime = model.modelExecutionTime
      driving.big = model.big
      driving.action = model.action
      for axis in ("x", "y", "z"):
        setattr(driving.path, axis + "Coefficients", _poly_coefficients(getattr(model.position, axis)))
      if len(model.laneLines) != 4 or len(model.laneLineProbs) != 4:
        return None
      driving.laneLineMeta.leftY = model.laneLines[1].y[0]
      driving.laneLineMeta.leftProb = model.laneLineProbs[1]
      driving.laneLineMeta.rightY = model.laneLines[2].y[0]
      driving.laneLineMeta.rightProb = model.laneLineProbs[2]
      driving.meta.laneChangeState = model.meta.laneChangeState
      driving.meta.laneChangeDirection = model.meta.laneChangeDirection
      out = bytearray(msg.to_bytes())
      if len(out) != 240 or out[:4] != bytes(4):
        return None
      struct.pack_into("<Q", out, 24, word1)
      return bytes(out)
  except Exception:
    return None


@dataclass
class _DrivingModelState:
  prev_mono: int = 0


def _encode_driving_model_block(state: _DrivingModelState, events: list) -> bytes:
  monos, words, frames, originals = [], [], [], []
  for mono, word1, frame, raw in events:
    monos.append(_zigzag(mono - state.prev_mono))
    state.prev_mono = mono
    words.append(word1)
    frames.append(frame)
    originals.append(raw)
  out = bytearray()
  _put_varint(len(events), out)
  out += np.asarray(monos, dtype="<u8").view(np.uint8).reshape(-1, 8).T.tobytes()
  out += np.asarray(words, dtype="<u8").view(np.uint8).reshape(-1, 8).T.tobytes()
  out += np.asarray(frames, dtype="<u4").view(np.uint8).reshape(-1, 4).T.tobytes()
  out += hashlib.sha256(b"".join(originals)).digest()
  return bytes(out)


def _decode_driving_model_block(state: _DrivingModelState, c: _Cursor, models: dict[int, bytes]) -> list[bytes]:
  count = c.varint()
  monos = np.frombuffer(c.take(8 * count), dtype=np.uint8).reshape(8, count).T.copy().view("<u8").ravel()
  words = np.frombuffer(c.take(8 * count), dtype=np.uint8).reshape(8, count).T.copy().view("<u8").ravel()
  frames = np.frombuffer(c.take(4 * count), dtype=np.uint8).reshape(4, count).T.copy().view("<u4").ravel()
  expected = bytes(c.take(32))
  out = []
  for delta, word1, frame in zip(monos.tolist(), words.tolist(), frames.tolist(), strict=True):
    state.prev_mono = (state.prev_mono + _unzigzag(delta)) & 0xFFFFFFFFFFFFFFFF
    raw = models.get(frame)
    message = _regenerate_driving_model(raw, state.prev_mono, word1) if raw is not None else None
    if message is None:
      raise IqlogError("missing regeneration input")
    out.append(message)
  if not c.done() or hashlib.sha256(b"".join(out)).digest() != expected:
    raise IqlogError("regeneration hash mismatch")
  return out


def _parse_codec_event(service: str, msg: bytes):
  if service in CAN_SERVICES:
    parsed = parse_can_event(msg)
    return parsed if parsed is not None and build_can_event(*parsed) == msg else None
  if service == PROCLOG_SERVICE:
    parsed = parse_proclog_event(msg)
    return parsed if parsed is not None and build_proclog_event(*parsed) == msg else None
  return None


def _codec_state(service: str):
  if service == PROCLOG_SERVICE:
    return _ProcLogState()
  if service == "drivingModelData":
    return _DrivingModelState()
  return _CanState()


def _encode_codec_block(service: str, state, events: list, version: int = 1, predict: bool = False, aliases: dict | None = None) -> bytes:
  if service == PROCLOG_SERVICE:
    return _encode_proclog_block(state, events)
  if service == "drivingModelData":
    return _encode_driving_model_block(state, events)
  return _encode_can_block(state, events, version, predict, aliases if service == "sendcan" else None)


def _decode_codec_block(service: str, state, c: _Cursor, version: int = 1, models: dict | None = None, aliases: dict | None = None) -> list[bytes]:
  if service == PROCLOG_SERVICE:
    return _decode_proclog_block(state, c)
  if service in CAN_SERVICES:
    return _decode_can_block(state, c, version, aliases if service == "sendcan" else None)
  if service == "drivingModelData" and version >= 2:
    return _decode_driving_model_block(state, c, models or {})
  raise IqlogError(f"no codec for {service}")


class IqlogEncoder:
  def __init__(self, has_seq: bool, level: int = COMPRESSION_LEVEL, window_log: int = WINDOW_LOG,
               chunk_nanos: int = CHUNK_NANOS, version: int = 1, predict: bool = False):
    if version not in (1, VERSION):
      raise IqlogError("unsupported encoder version")
    self.version = version
    self.predict = predict and version >= 2
    self.has_seq = has_seq
    self.chunk_nanos = chunk_nanos
    params = zstd.ZstdCompressionParameters.from_level(level, window_log=window_log)
    self._cobj = zstd.ZstdCompressor(compression_params=params).compressobj()
    self._out = bytearray()
    self._params = params
    self._raw = bytearray(MAGIC + bytes([version, FLAG_HAS_SEQ if has_seq else 0])) if version >= 2 and chunk_nanos == 0 else None
    self._sids: dict[str, int] = {}
    self._new_streams: list[tuple[int, str]] = []
    self._last_rows: dict[tuple[int, int], np.ndarray] = {}
    self._can_states: dict[int, _CanState] = {}
    self._prev_seq = -1
    self._last_seq = -1
    self._pending: list[tuple[int, int, bytes, object]] = []
    self._chunk_start: int | None = None
    if self._raw is None:
      self._out += self._cobj.compress(MAGIC + bytes([version, FLAG_HAS_SEQ if has_seq else 0]))

  def add(self, service: str, msg: bytes, seq: int | None = None, mono: int | None = None) -> None:
    sid = self._sids.get(service)
    if sid is None:
      sid = len(self._sids)
      self._sids[service] = sid
      self._new_streams.append((sid, service))
    if self.has_seq:
      if seq is None or seq <= self._last_seq:
        raise IqlogError("sequence numbers must increase")
      self._last_seq = seq
    can = _parse_codec_event(service, msg)
    if mono is None:
      mono = event_mono_time(msg)
    if self._chunk_start is None:
      self._chunk_start = mono
    self._pending.append((sid, seq if seq is not None else 0, msg, can))
    if self.chunk_nanos and mono - self._chunk_start >= self.chunk_nanos:
      self.flush()

  def _build_chunk(self) -> bytes:
    pending = self._pending
    names = {v: k for k, v in self._sids.items()}
    models = {}
    if self.predict:
      for sid, _seq, raw, _codec in pending:
        if names[sid] == "modelV2":
          frame = _model_frame_id(raw)
          if frame is not None:
            models[frame] = raw
      if models:
        for i, (sid, seq, raw, _codec) in enumerate(pending):
          if names[sid] == "drivingModelData" and len(raw) >= 32:
            frame = None
            from iqpilot.cereal import log as capnp_log
            try:
              with capnp_log.Event.from_bytes(raw) as event:
                frame = event.drivingModelData.frameId
            except Exception:
              continue
            model = models.get(frame)
            if model is not None:
              mono, word1 = struct.unpack_from("<QQ", raw, 16)
              regenerated = _regenerate_driving_model(model, mono, word1)
              if regenerated == raw:
                pending[i] = (sid, seq, raw, (mono, word1, frame, raw))
    meta = bytearray()
    _put_varint(len(self._new_streams), meta)
    for sid, name in self._new_streams:
      _put_varint(sid, meta)
      encoded = name.encode()
      _put_varint(len(encoded), meta)
      meta += encoded
    self._new_streams = []

    sid_col = bytearray()
    seq_col = bytearray()
    len_col = bytearray()
    groups: dict[tuple[int, int], list[bytes]] = {}
    can_events: dict[int, list] = {}
    for sid, seq, msg, can in pending:
      _put_varint((sid << 1) | (can is not None), sid_col)
      if self.has_seq:
        _put_varint(seq - self._prev_seq - 1, seq_col)
        self._prev_seq = seq
      if can is not None:
        can_events.setdefault(sid, []).append(can)
      else:
        _put_varint(len(msg), len_col)
        groups.setdefault((sid, len(msg)), []).append(msg)

    gen_col = bytearray()
    selector = zstd.ZstdCompressor(level=1)
    for key, rows in groups.items():
      prev = self._last_rows.get(key)
      mode = 0
      packed = _packed_generic(rows, key[1], prev, 0)
      candidate_mode = _generic_mode(names[key[0]]) if self.predict and len(rows) >= 3 else 0
      if candidate_mode:
        candidate = _packed_generic(rows, key[1], prev, candidate_mode)
        if candidate is not None and len(selector.compress(candidate)) + 16 < len(selector.compress(packed)):
          packed, mode = candidate, candidate_mode
      if self.version >= 2:
        _put_varint(mode, gen_col)
      gen_col += packed
      if rows and key[1]:
        self._last_rows[key] = np.frombuffer(rows[-1], dtype=np.uint8).copy()

    aliases = defaultdict(list)
    if self.predict:
      for sid, events in can_events.items():
        if names[sid] == "can":
          for _mono, _word1, frames in events:
            for address, src, bus_time, data in frames:
              aliases[(address, src, bus_time, len(data))].append(data)
    can_col = bytearray()
    echo_col = bytearray()
    for sid, events in can_events.items():
      if sid not in self._can_states:
        self._can_states[sid] = _codec_state(names[sid])
      initial = copy.deepcopy(self._can_states[sid]) if self.predict and aliases and names[sid] == "sendcan" else None
      block = _encode_codec_block(names[sid], self._can_states[sid], events, self.version, self.predict)
      alternate = _encode_codec_block(names[sid], initial, events, self.version, self.predict, aliases) if initial is not None else block
      _put_varint(len(block), can_col)
      can_col += block
      _put_varint(len(alternate), echo_col)
      echo_col += alternate

    def chunk(codec_column):
      out = bytearray([CHUNK_TAG])
      _put_varint(len(pending), out)
      for col in (meta, sid_col, seq_col, len_col, gen_col, codec_column):
        _put_varint(len(col), out)
        out += col
      return bytes(out)

    out = chunk(can_col)
    if echo_col != can_col:
      alternate = chunk(echo_col)
      header = MAGIC + bytes([self.version, FLAG_HAS_SEQ if self.has_seq else 0])
      selector = zstd.ZstdCompressor(level=19)
      if len(selector.compress(header + alternate)) + 256 < len(selector.compress(header + out)):
        out = alternate
    return out

  def flush(self) -> None:
    if self._pending:
      chunk = self._build_chunk()
      if self._raw is not None:
        self._raw += chunk
      else:
        self._out += self._cobj.compress(chunk)
        self._out += self._cobj.flush(zstd.COMPRESSOBJ_FLUSH_BLOCK)
      self._pending = []
    self._chunk_start = None

  def take(self) -> bytes:
    out = bytes(self._out)
    self._out.clear()
    return out

  def finish(self) -> bytes:
    self.flush()
    if self._raw is not None:
      obj = zstd.ZstdCompressor(compression_params=self._params).compressobj(size=len(self._raw))
      for start in range(0, len(self._raw), 1 << 20):
        self._out += obj.compress(self._raw[start:start + (1 << 20)])
      self._out += obj.flush(zstd.COMPRESSOBJ_FLUSH_FINISH)
      self._raw = None
    else:
      self._out += self._cobj.flush(zstd.COMPRESSOBJ_FLUSH_FINISH)
    return self.take()


@dataclass
class IqlogMessage:
  service: str
  data: bytes
  seq: int | None


def decompress(data: bytes) -> bytes:
  dctx = zstd.ZstdDecompressor(max_window_size=1 << 31)
  out = bytearray()
  obj = dctx.decompressobj()
  pos = 0
  while pos < len(data):
    try:
      out += obj.decompress(data[pos:pos + (1 << 20)])
    except zstd.ZstdError:
      break
    pos += 1 << 20
    if obj.eof:
      rest = obj.unused_data + data[pos:]
      if not rest:
        break
      obj = dctx.decompressobj()
      data, pos = rest, 0
  return bytes(out)


def is_iqlog(raw: bytes) -> bool:
  return raw[:4] == MAGIC


def decode_raw(raw: bytes, strict: bool = False) -> Iterator[IqlogMessage]:
  if not is_iqlog(raw) or len(raw) < 6:
    raise IqlogError("not an iqlog stream")
  if raw[4] not in (1, VERSION):
    raise IqlogError(f"unsupported iqlog version {raw[4]}")
  version = raw[4]
  has_seq = bool(raw[5] & FLAG_HAS_SEQ)
  c = _Cursor(memoryview(raw), 6)
  names: dict[int, str] = {}
  last_rows: dict[tuple[int, int], np.ndarray] = {}
  can_states: dict[int, _CanState] = {}
  prev_seq = -1
  while not c.done():
    try:
      if c.buf[c.pos] != CHUNK_TAG:
        raise IqlogError("bad chunk tag")
      c.pos += 1
      n = c.varint()
      meta = c.block()
      for _ in range(meta.varint()):
        sid = meta.varint()
        names[sid] = bytes(meta.take(meta.varint())).decode()
      tagged = _varints(c.block(), n).astype(np.int64)
      seq_c = c.block()
      len_c = c.block()
      gen_c = c.block()
      can_c = c.block()

      seqs = None
      if has_seq:
        seqs = (np.cumsum(_varints(seq_c, n).astype(np.int64) + 1) + prev_seq).tolist()
        if seqs:
          prev_seq = seqs[-1]
      is_can = (tagged & 1).astype(bool)
      sids = (tagged >> 1).tolist()
      lens = _varints(len_c, int(n - is_can.sum())).astype(np.int64).tolist()

      group_counts: dict[tuple[int, int], int] = {}
      can_counts: dict[int, int] = {}
      li = 0
      for sid, can in zip(sids, is_can.tolist(), strict=True):
        if can:
          can_counts[sid] = can_counts.get(sid, 0) + 1
        else:
          key = (sid, lens[li])
          li += 1
          group_counts[key] = group_counts.get(key, 0) + 1

      group_bytes: dict[tuple[int, int], bytes] = {}
      for key, count in group_counts.items():
        mode = gen_c.varint() if version >= 2 else 0
        prev = last_rows.get(key)
        if mode and prev is not None:
          transformed = _spatial_rows(prev.reshape(1, key[1]), mode)
          if transformed is None:
            raise IqlogError("invalid prediction layout")
          prev = transformed[0]
        rows, _ = _unpack_rows(gen_c.take(count * key[1]), count, key[1], prev)
        rows = _spatial_rows(rows, mode, inverse=True)
        if rows is None:
          raise IqlogError("invalid prediction layout")
        if count and key[1]:
          last_rows[key] = rows[-1].copy()
        group_bytes[key] = rows.tobytes()
      models = {}
      if version >= 2:
        for (sid, width), blob in group_bytes.items():
          if names.get(sid) == "modelV2" and width:
            for start in range(0, len(blob), width):
              message = blob[start:start + width]
              frame = _model_frame_id(message)
              if frame is not None:
                models[frame] = message
      can_msgs: dict[int, list[bytes]] = {}
      blocks = {sid: can_c.block() for sid in can_counts}
      aliases = defaultdict(list)
      for sid in sorted(can_counts, key=lambda sid: names.get(sid) == "sendcan"):
        service = names.get(sid, "")
        if sid not in can_states:
          can_states[sid] = _codec_state(service)
        can_msgs[sid] = _decode_codec_block(service, can_states[sid], blocks[sid], version, models, aliases)
        if len(can_msgs[sid]) != can_counts[sid]:
          raise IqlogError("codec block count mismatch")
        if service == "can" and version >= 2:
          for message in can_msgs[sid]:
            parsed = parse_can_event(message)
            if parsed is not None:
              for address, src, bus_time, data in parsed[2]:
                aliases[(address, src, bus_time, len(data))].append(data)
    except (IqlogError, ValueError, struct.error, IndexError, KeyError):
      if strict:
        raise
      return

    group_pos = dict.fromkeys(group_bytes, 0)
    can_pos = dict.fromkeys(can_msgs, 0)
    li = 0
    for i, (sid, can) in enumerate(zip(sids, is_can.tolist(), strict=True)):
      if can:
        data = can_msgs[sid][can_pos[sid]]
        can_pos[sid] += 1
      else:
        length = lens[li]
        li += 1
        key = (sid, length)
        start = group_pos[key]
        data = group_bytes[key][start:start + length]
        group_pos[key] = start + length
      yield IqlogMessage(names.get(sid, ""), data, seqs[i] if seqs is not None else None)


def decode(data: bytes, strict: bool = False) -> Iterator[IqlogMessage]:
  raw = decompress(data) if data[:4] == ZSTD_MAGIC else data
  return decode_raw(raw, strict)


def encode(messages: Iterable[tuple[str, bytes]], has_seq: bool = False, seqs: Iterable[int] | None = None, **kwargs) -> bytes:
  enc = IqlogEncoder(has_seq, **kwargs)
  if seqs is None:
    for service, msg in messages:
      enc.add(service, msg)
  else:
    for (service, msg), seq in zip(messages, seqs, strict=True):
      enc.add(service, msg, seq)
  return enc.finish()


def split_messages(messages: Iterable[tuple[str, bytes]], compact_clog: bool = True, **kwargs) -> tuple[bytes, bytes]:
  clog = IqlogEncoder(True, **(COMPACT if compact_clog else kwargs))
  ilog = IqlogEncoder(True, **kwargs)
  for seq, (service, msg) in enumerate(messages):
    (clog if service in CLOG_SERVICES else ilog).add(service, msg, seq)
  return clog.finish(), ilog.finish()


def encode_slog(messages: Iterable[tuple[str, bytes]], compact: bool = True, **kwargs) -> bytes:
  return encode(messages, **(COMPACT if compact else kwargs))


def merge_messages(*streams: Iterable[IqlogMessage]) -> Iterator[IqlogMessage]:
  iters = [iter(s) for s in streams]
  heap = []
  for i, it in enumerate(iters):
    m = next(it, None)
    if m is not None:
      heap.append((m.seq, i, m))
  heapq.heapify(heap)
  while heap:
    _, i, m = heapq.heappop(heap)
    yield m
    nxt = next(iters[i], None)
    if nxt is not None:
      heapq.heappush(heap, (nxt.seq, i, nxt))
