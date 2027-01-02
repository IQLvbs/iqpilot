# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import glob
import os
import struct
from dataclasses import dataclass
from pathlib import Path

PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
DT_NULL, DT_NEEDED, DT_STRTAB, DT_RPATH, DT_RUNPATH = 0, 1, 5, 15, 29
DEFAULT_DIRS = ("/lib", "/usr/lib", "/lib64", "/usr/lib64")
LD_SO_CONF = "/etc/ld.so.conf"


@dataclass(frozen=True)
class Linkage:
  needed: tuple[str, ...]
  search: tuple[str, ...]


def is_executable(path: str | os.PathLike) -> bool:
  try:
    with open(path, "rb") as f:
      header = f.read(64)
      if len(header) < 64 or header[:4] != b"\x7fELF" or header[4] != 2 or header[5] != 1:
        return False
      phoff = struct.unpack_from("<Q", header, 32)[0]
      phentsize, phnum = struct.unpack_from("<HH", header, 54)
      f.seek(phoff)
      table = f.read(phentsize * phnum)
    return any(struct.unpack_from("<I", table, i * phentsize)[0] == PT_INTERP for i in range(phnum))
  except (OSError, struct.error):
    return False


def read_linkage(path: str | os.PathLike) -> Linkage | None:
  try:
    with open(path, "rb") as f:
      header = f.read(64)
      if len(header) < 64 or header[:4] != b"\x7fELF" or header[4] != 2 or header[5] != 1:
        return None
      phoff = struct.unpack_from("<Q", header, 32)[0]
      phentsize, phnum = struct.unpack_from("<HH", header, 54)
      f.seek(phoff)
      table = f.read(phentsize * phnum)
      segments = [struct.unpack_from("<IIQQQQQQ", table, i * phentsize) for i in range(phnum)]
      dynamic = next((s for s in segments if s[0] == PT_DYNAMIC), None)
      if dynamic is None:
        return Linkage((), ())
      f.seek(dynamic[2])
      raw = f.read(dynamic[5])
      entries = []
      for pos in range(0, len(raw) - 15, 16):
        tag, value = struct.unpack_from("<qQ", raw, pos)
        if tag == DT_NULL:
          break
        entries.append((tag, value))
      strtab = next((value for tag, value in entries if tag == DT_STRTAB), None)
      if strtab is None:
        return Linkage((), ())
      strtab_offset = next((offset + strtab - vaddr for p_type, _flags, offset, vaddr, _paddr, filesz, _memsz, _align in segments
                            if p_type == PT_LOAD and vaddr <= strtab < vaddr + filesz), None)
      if strtab_offset is None:
        return None

      def string(offset: int) -> str:
        f.seek(strtab_offset + offset)
        chunk = b""
        while b"\x00" not in chunk:
          block = f.read(256)
          if not block:
            break
          chunk += block
        return chunk.split(b"\x00", 1)[0].decode("latin1")

      needed = tuple(string(value) for tag, value in entries if tag == DT_NEEDED)
      runpath = [string(value) for tag, value in entries if tag == DT_RUNPATH]
      rpath = [] if runpath else [string(value) for tag, value in entries if tag == DT_RPATH]
      search = tuple(d for value in runpath + rpath for d in value.split(":") if d)
      return Linkage(needed, search)
  except (OSError, struct.error, ValueError):
    return None


def _conf_dirs(conf: str, root: str, seen: set[str]) -> list[str]:
  if conf in seen:
    return []
  seen.add(conf)
  try:
    lines = Path(root + conf).read_text(encoding="utf-8", errors="replace").splitlines()
  except OSError:
    return []
  out: list[str] = []
  for line in lines:
    line = line.split("#", 1)[0].strip()
    if not line:
      continue
    if line.startswith("include "):
      pattern = line.split(None, 1)[1].strip()
      if not pattern.startswith("/"):
        pattern = str(Path(conf).parent / pattern)
      for match in sorted(glob.glob(root + pattern)):
        out += _conf_dirs(match[len(root):] if root else match, root, seen)
    else:
      out.append(line)
  return out


def loader_dirs(root: str = "", environ: dict[str, str] | None = None) -> tuple[str, ...]:
  env = os.environ if environ is None else environ
  dirs = [d for d in env.get("LD_LIBRARY_PATH", "").split(":") if d]
  dirs += _conf_dirs(LD_SO_CONF, root.rstrip("/"), set())
  dirs += list(DEFAULT_DIRS)
  return tuple(dict.fromkeys(dirs))


class Resolver:
  def __init__(self, root: str = "", environ: dict[str, str] | None = None):
    self.root = root.rstrip("/")
    self.system = tuple(self.root + d for d in loader_dirs(self.root, environ))
    self._missing: dict[str, tuple[str, ...]] = {}

  def _search_dirs(self, linkage: Linkage, origin: str) -> tuple[str, ...]:
    dirs = []
    for entry in linkage.search:
      if "$ORIGIN" in entry or "${ORIGIN}" in entry:
        dirs.append(entry.replace("${ORIGIN}", origin).replace("$ORIGIN", origin))
      elif entry.startswith("/"):
        dirs.append(self.root + entry)
    return tuple(dirs)

  def find(self, soname: str, search: tuple[str, ...]) -> str | None:
    if "/" in soname:
      return self.root + soname if os.path.isfile(self.root + soname) else None
    for directory in (*search, *self.system):
      candidate = os.path.join(directory, soname)
      if os.path.isfile(candidate):
        return candidate
    return None

  def unresolved(self, path: str | os.PathLike, library_path: tuple[str, ...] = ()) -> tuple[str, ...]:
    return tuple(sorted(self._walk(os.path.realpath(path), set(), library_path)))

  def _walk(self, key: str, visiting: set[str], library_path: tuple[str, ...] = ()) -> set[str]:
    if key in self._missing and not library_path:
      return set(self._missing[key])
    if key in visiting:
      return set()
    visiting.add(key)
    linkage = read_linkage(key)
    missing: set[str] = set()
    if linkage is not None:
      search = library_path + self._search_dirs(linkage, os.path.dirname(key))
      for soname in linkage.needed:
        found = self.find(soname, search)
        if found is None:
          missing.add(soname)
        else:
          missing |= self._walk(os.path.realpath(found), visiting, library_path)
    if not library_path:
      self._missing[key] = tuple(sorted(missing))
    return missing
