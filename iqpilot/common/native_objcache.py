# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(os.environ.get("IQ_NATIVE_OBJ_CACHE") or Path(tempfile.gettempdir()) / "iqnative-objs")
OPT = os.environ.get("IQ_NATIVE_OPT", "-O2")
# a file edited within this window of being stamped can keep the same mtime and size, so its content is always rehashed
RACY_NS = 2_000_000_000
TAIL_LINES = 40
SOURCE_EXCERPT = re.compile(r"\s*\d*\s*\|")
KEY_FILE = re.compile(r"[^\s'\"]*(?:\.pem\b|\.key\b|\bid_(?:rsa|ecdsa|ed25519))[^\s'\"]*")


class BuildFailed(subprocess.CalledProcessError):
  def __str__(self) -> str:
    return f"{super().__str__()}\n{self.stderr}"


def _tail(text: str) -> str:
  lines = [line for line in text.splitlines() if not SOURCE_EXCERPT.match(line)]
  return KEY_FILE.sub("<key file>", "\n".join(lines[-TAIL_LINES:]))


def run(argv: list[str]) -> None:
  done = subprocess.run(argv, stderr=subprocess.PIPE, text=True, errors="replace", check=False)
  if done.returncode:
    raise BuildFailed(done.returncode, argv, stderr=_tail(done.stderr))
  sys.stderr.write(done.stderr)


def _sha(path: Path) -> str:
  return hashlib.sha256(path.read_bytes()).hexdigest()


def _deps(depfile: Path) -> list[str]:
  text = depfile.read_text().replace("\\\n", " ")
  return [p for p in text.split(":", 1)[1].split() if p]


def _stamp(path: Path) -> list:
  st = path.stat()
  recent = time.time_ns() - st.st_mtime_ns < RACY_NS
  return [None if recent else st.st_mtime_ns, st.st_size, _sha(path)]


def _unchanged(path: Path, recorded: list) -> bool:
  st = path.stat()
  if [st.st_mtime_ns, st.st_size] == recorded[:2]:
    return True
  return _sha(path) == recorded[2]


def _fresh(meta: Path, obj: Path) -> bool:
  if not (meta.is_file() and obj.is_file()):
    return False
  try:
    return all(_unchanged(Path(p), r) for p, r in json.loads(meta.read_text()).items())
  except (OSError, ValueError, IndexError):
    return False


def compile_one(argv: list[str], source: Path, root: Path | None = None, name: str | None = None) -> Path:
  root = root or ROOT
  ident = hashlib.sha256("\0".join([*argv, str(source)]).encode()).hexdigest()[:24]
  root.mkdir(parents=True, exist_ok=True)
  stem = name or source.name
  obj, meta = root / f"{stem}-{ident}.o", root / f"{stem}-{ident}.json"
  if _fresh(meta, obj):
    return obj
  before = {}
  fd, tmp = tempfile.mkstemp(dir=root, suffix=".o")
  os.close(fd)
  depfile = Path(tmp + ".d")
  try:
    before[str(source)] = _stamp(source)
    run([*argv, "-MD", "-MF", str(depfile), "-c", str(source), "-o", tmp])
    deps = {p: _stamp(Path(p)) for p in _deps(depfile)}
    deps.update(before)
    os.replace(tmp, obj)
    fd, meta_tmp = tempfile.mkstemp(dir=root, suffix=".json")
    with os.fdopen(fd, "w") as f:
      json.dump(deps, f)
    os.replace(meta_tmp, meta)
  finally:
    Path(tmp).unlink(missing_ok=True)
    depfile.unlink(missing_ok=True)
  return obj


def compile_all(jobs: list[tuple], root: Path | None = None, workers: int | None = None) -> list[Path]:
  with ThreadPoolExecutor(max_workers=workers or os.cpu_count() or 4) as pool:
    return list(pool.map(lambda job: compile_one(*job[:2], root, *job[2:]), jobs))
