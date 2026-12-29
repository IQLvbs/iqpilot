import os
import subprocess
import json
from functools import cache
from enum import IntEnum
from collections.abc import Iterator
from collections import OrderedDict

import numpy as np
from iqpilot.tools.lib.url_file import FileReader



DEBUG = int(os.getenv("DEBUG", "0"))



NAL_UNIT_START_CODE = b"\x00\x00\x01"
NAL_UNIT_START_CODE_SIZE = len(NAL_UNIT_START_CODE)
NAL_UNIT_HEADER_SIZE = 2

class HevcNalUnitType(IntEnum):
  TRAIL_N = 0
  TRAIL_R = 1
  TSA_N = 2
  TSA_R = 3
  STSA_N = 4
  STSA_R = 5
  RADL_N = 6
  RADL_R = 7
  RASL_N = 8
  RASL_R = 9
  RSV_VCL_N10 = 10
  RSV_VCL_R11 = 11
  RSV_VCL_N12 = 12
  RSV_VCL_R13 = 13
  RSV_VCL_N14 = 14
  RSV_VCL_R15 = 15
  BLA_W_LP = 16
  BLA_W_RADL = 17
  BLA_N_LP = 18
  IDR_W_RADL = 19
  IDR_N_LP = 20
  CRA_NUT = 21
  RSV_IRAP_VCL22 = 22
  RSV_IRAP_VCL23 = 23
  RSV_VCL24 = 24
  RSV_VCL25 = 25
  RSV_VCL26 = 26
  RSV_VCL27 = 27
  RSV_VCL28 = 28
  RSV_VCL29 = 29
  RSV_VCL30 = 30
  RSV_VCL31 = 31
  VPS_NUT = 32
  SPS_NUT = 33
  PPS_NUT = 34
  AUD_NUT = 35
  EOS_NUT = 36
  EOB_NUT = 37
  FD_NUT = 38
  PREFIX_SEI_NUT = 39
  SUFFIX_SEI_NUT = 40
  RSV_NVCL41 = 41
  RSV_NVCL42 = 42
  RSV_NVCL43 = 43
  RSV_NVCL44 = 44
  RSV_NVCL45 = 45
  RSV_NVCL46 = 46
  RSV_NVCL47 = 47
  UNSPEC48 = 48
  UNSPEC49 = 49
  UNSPEC50 = 50
  UNSPEC51 = 51
  UNSPEC52 = 52
  UNSPEC53 = 53
  UNSPEC54 = 54
  UNSPEC55 = 55
  UNSPEC56 = 56
  UNSPEC57 = 57
  UNSPEC58 = 58
  UNSPEC59 = 59
  UNSPEC60 = 60
  UNSPEC61 = 61
  UNSPEC62 = 62
  UNSPEC63 = 63

HEVC_PARAMETER_SET_NAL_UNITS = (
  HevcNalUnitType.VPS_NUT,
  HevcNalUnitType.SPS_NUT,
  HevcNalUnitType.PPS_NUT,
)

class VideoFileInvalid(Exception):
  pass

def get_ue(dat: bytes, start_idx: int, skip_bits: int) -> tuple[int, int]:
  bit = start_idx * 8 + skip_bits
  end = len(dat) * 8
  first = bit
  while bit < end and not (dat[bit // 8] & (0x80 >> (bit % 8))):
    bit += 1
  zeros = bit - first
  if bit + zeros < end:
    value = 1
    for pos in range(bit + 1, bit + zeros + 1):
      value = (value << 1) | ((dat[pos // 8] >> (7 - pos % 8)) & 1)
    return value - 1, 2 * zeros + 1
  raise VideoFileInvalid("invalid exponential-golomb code")

def require_nal_unit_start(dat: bytes, nal_unit_start: int) -> None:
  if nal_unit_start < 1:
    raise ValueError("start index must be greater than zero")

  if dat[nal_unit_start:nal_unit_start + NAL_UNIT_START_CODE_SIZE] != NAL_UNIT_START_CODE:
    raise VideoFileInvalid("data must begin with start code")

def get_hevc_nal_unit_length(dat: bytes, nal_unit_start: int) -> int:
  pos = dat.find(NAL_UNIT_START_CODE, nal_unit_start + NAL_UNIT_START_CODE_SIZE)

  nal_unit_len = (pos if pos != -1 else len(dat)) - nal_unit_start
  if DEBUG:
    print("  nal_unit_len:", nal_unit_len)
  return nal_unit_len

def get_hevc_nal_unit_type(dat: bytes, nal_unit_start: int) -> HevcNalUnitType:
  header_start = nal_unit_start + NAL_UNIT_START_CODE_SIZE
  nal_unit_header = dat[header_start:header_start + NAL_UNIT_HEADER_SIZE]
  if len(nal_unit_header) != 2:
    raise VideoFileInvalid("data to short to contain nal unit header")
  nal_unit_type = HevcNalUnitType((nal_unit_header[0] >> 1) & 0x3F)
  if DEBUG:
    print("  nal_unit_type:", nal_unit_type.name, f"({nal_unit_type.value})")
  return nal_unit_type

def get_hevc_slice_type(dat: bytes, nal_unit_start: int, nal_unit_type: HevcNalUnitType) -> tuple[int, bool]:

  rbsp_start = nal_unit_start + NAL_UNIT_START_CODE_SIZE + NAL_UNIT_HEADER_SIZE

  is_first_slice = dat[rbsp_start] >> 7 & 1 == 1
  if not is_first_slice:
    return (-1, is_first_slice)
  skip_bits = 2 if HevcNalUnitType.BLA_W_LP <= nal_unit_type <= HevcNalUnitType.RSV_IRAP_VCL23 else 1

  _, size = get_ue(dat, rbsp_start, skip_bits)
  skip_bits += size

  slice_type, _ = get_ue(dat, rbsp_start, skip_bits)
  if DEBUG:
    print("  slice_type:", slice_type, f"(first slice: {is_first_slice})")
  if slice_type > 2:
    raise VideoFileInvalid("slice_type must be 0, 1, or 2")
  return slice_type, is_first_slice

def index_hevc_bytes(dat: bytes, allow_corrupt: bool = False) -> tuple[list, int, bytes]:

  if len(dat) < NAL_UNIT_START_CODE_SIZE + 1:
    raise VideoFileInvalid("data is too short")

  if dat[0] != 0x00:
    raise VideoFileInvalid("first byte must be 0x00")

  prefix_dat = b""
  frame_types = list()

  i = 1
  try:
    while i < len(dat):
      require_nal_unit_start(dat, i)
      nal_unit_len = get_hevc_nal_unit_length(dat, i)
      nal_unit_type = get_hevc_nal_unit_type(dat, i)
      if nal_unit_type in HEVC_PARAMETER_SET_NAL_UNITS:
        prefix_dat += dat[i:i+nal_unit_len]
      elif nal_unit_type <= HevcNalUnitType.RASL_R or HevcNalUnitType.BLA_W_LP <= nal_unit_type <= HevcNalUnitType.CRA_NUT:
        slice_type, is_first_slice = get_hevc_slice_type(dat, i, nal_unit_type)
        if is_first_slice:
          frame_types.append((slice_type, i))
      i += nal_unit_len
  except Exception as e:
    if not allow_corrupt:
      raise
    print(f"ERROR: NAL unit skipped @ {i}\n", str(e))

  return frame_types, len(dat), prefix_dat

class DataUnreadableError(Exception):
  pass

HEVC_SLICE_I = 2

@cache
def ffmpeg_passthrough_args():
  options = subprocess.check_output(["ffmpeg", "-hide_banner", "-h", "full"])
  return ["-fps_mode", "passthrough"] if b"-fps_mode" in options else ["-vsync", "0"]

def iter_clip_frames(video, first, last):
  cmd = ["ffmpeg", "-loglevel", "error", "-i", video, "-vf", f"trim=start_frame={first}:end_frame={last + 1}",
         *ffmpeg_passthrough_args(), "-c:v", "ppm", "-f", "image2pipe", "-"]
  with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc, proc.stdout as stream:
    while magic := stream.readline():
      if magic != b"P6\n":
        raise DataUnreadableError(f"Invalid RGB frame in {video}")
      width, height = map(int, stream.readline().split())
      depth = stream.readline().strip()
      dtype = {b"255": np.dtype("u1"), b"65535": np.dtype(">u2")}[depth]
      size = width * height * 3 * dtype.itemsize
      data = stream.read(size)
      if len(data) != size:
        raise DataUnreadableError(f"Incomplete RGB frame in {video}")
      rgb = np.frombuffer(data, dtype).reshape(height, width, 3)
      if dtype.itemsize == 2:
        rgb = rgb >> 8
      yield rgb.astype(np.float32) / 255
    if proc.wait():
      raise subprocess.CalledProcessError(proc.returncode, cmd)


def encode_clip(frame_pattern, frame_count, output):
  subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", "20", "-i", frame_pattern,
                  "-frames:v", str(frame_count), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", output], check=True)


def decompress_video_data(rawdat, w, h, pix_fmt="rgb24", vid_fmt='hevc', hwaccel="auto", loglevel="info") -> np.ndarray:
  threads = os.getenv("FFMPEG_THREADS", "0")
  args = ["ffmpeg", "-v", loglevel,
          "-threads", threads,
          "-hwaccel", hwaccel,
          "-c:v", "hevc",
          "-f", vid_fmt,
          "-flags2", "showall",
          "-i", "-",
          *ffmpeg_passthrough_args(),
          "-f", "rawvideo",
          "-pix_fmt", pix_fmt,
          "-"]
  dat = subprocess.check_output(args, input=rawdat)

  ret: np.ndarray
  if pix_fmt == "rgb24":
    ret = np.frombuffer(dat, dtype=np.uint8).reshape(-1, h, w, 3)
  elif pix_fmt in ["nv12", "yuv420p"]:
    ret = np.frombuffer(dat, dtype=np.uint8).reshape(-1, (h*w*3//2))
  else:
    raise NotImplementedError(f"Unsupported pixel format: {pix_fmt}")
  return ret


def _probe_header(header, fn, fmt):
  cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams"]
  if fmt:
    cmd += ["-f", fmt]
  cmd += ["-i", "-"]

  try:
    ffprobe_output = subprocess.check_output(cmd, input=header)
  except subprocess.CalledProcessError as e:
    raise DataUnreadableError(fn) from e
  return json.loads(ffprobe_output)

def get_video_index(fn):
  with FileReader(fn) as f:
    data = f.read()
  if not data:
    raise DataUnreadableError(f"{fn} is empty")
  if data.startswith(b"\x00\x00\x00\x01") and "hevc" not in fn:
    raise NotImplementedError(fn)
  frame_types, dat_len, prefix = index_hevc_bytes(data)
  index = np.array(frame_types + [(0xFFFFFFFF, dat_len)], dtype=np.uint32)
  probe = _probe_header(data[:4096], fn, "hevc")
  return {
    'index': index,
    'global_prefix': prefix,
    'probe': probe
  }

class FfmpegDecoder:
  def __init__(self, fn: str, index_data: dict|None = None,
               pix_fmt: str = "rgb24", hwaccel="auto", loglevel="quiet"):
    self.fn = fn
    index_data = get_video_index(fn) if index_data is None else index_data
    stream = index_data["probe"]["streams"][0]
    self.index, self.prefix = index_data["index"], index_data["global_prefix"]
    self.w, self.h = stream["width"], stream["height"]
    self.frame_count = len(self.index) - 1
    self.iframes = np.where(self.index[:, 0] == HEVC_SLICE_I)[0]
    self.pix_fmt = pix_fmt
    self.loglevel, self.hwaccel = loglevel, hwaccel

  def get_gop_start(self, frame_idx: int):
    idx = self.iframes.searchsorted(frame_idx, side="right")
    return self.iframes[idx - 1] if idx else 0

  def get_iterator(self, start_fidx: int = 0, end_fidx: int|None = None,
                   frame_skip: int = 1) -> Iterator[tuple[int, np.ndarray]]:
    end_fidx = self.frame_count if end_fidx is None else min(end_fidx, self.frame_count)
    if start_fidx >= end_fidx:
      return
    next_key = self.iframes.searchsorted(start_fidx, side="right")
    f_b = self.iframes[next_key - 1] if next_key else 0
    while f_b < end_fidx:
      f_e = self.iframes[next_key] if next_key < len(self.iframes) else self.frame_count
      off_b, off_e = self.index[f_b, 1], self.index[f_e, 1]
      with FileReader(self.fn) as f:
        f.seek(off_b)
        raw = self.prefix + f.read(off_e - off_b)
      frames = decompress_video_data(raw, self.w, self.h, self.pix_fmt, hwaccel=self.hwaccel, loglevel=self.loglevel)
      if len(frames) != f_e - f_b:
        raise DataUnreadableError(f"GOP {f_b}:{f_e}: decoded {len(frames)} frames, expected {f_e - f_b}")
      for idx in range(max(start_fidx, f_b), min(end_fidx, f_e)):
        if (idx - start_fidx) % frame_skip == 0:
          yield idx, frames[idx - f_b]
      f_b = f_e
      next_key += 1

class FrameReader:
  def __init__(self, fn: str, index_data: dict|None = None, cache_size: int = 30,
               pix_fmt: str = "rgb24", hwaccel="auto", loglevel="quiet"):
    self.decoder = FfmpegDecoder(fn, index_data=index_data, pix_fmt=pix_fmt, hwaccel=hwaccel, loglevel=loglevel)
    self.iframes = self.decoder.iframes
    self._cache = OrderedDict()
    self._cache_size = cache_size
    self.w, self.h, self.frame_count, = self.decoder.w, self.decoder.h, self.decoder.frame_count
    self.pix_fmt = pix_fmt

    self.it: Iterator[tuple[int, np.ndarray]] | None = None
    self.fidx = -1

  def get(self, fidx: int):
    if not 0 <= fidx < self.frame_count:
      raise IndexError(fidx)
    if fidx in self._cache:
      self._cache.move_to_end(fidx)
      return self._cache[fidx]
    read_start = self.decoder.get_gop_start(fidx)
    if not self.it or fidx <= self.fidx or read_start != self.decoder.get_gop_start(self.fidx):
      self.it = self.decoder.get_iterator(read_start)
      self.fidx = -1
    while self.fidx < fidx:
      self.fidx, frame = next(self.it)
      if self._cache_size > 0:
        self._cache[self.fidx] = frame
        if len(self._cache) > self._cache_size:
          self._cache.popitem(last=False)
    return frame
