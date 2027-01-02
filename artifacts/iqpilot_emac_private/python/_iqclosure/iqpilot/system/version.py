#!/usr/bin/env python3
from dataclasses import asdict, dataclass, replace
from functools import cache
import datetime
import json
import os
import pathlib
import subprocess
import tempfile

from iqpilot.common.basedir import BASEDIR
from iqpilot.common.swaglog import cloudlog
from iqpilot.common.git import get_commit, get_origin, get_branch, get_short_branch, get_commit_date

RELEASE_IQ_BRANCHES = ['release', 'release-tici', 'release-new']
TESTED_BRANCHES = RELEASE_IQ_BRANCHES
IQ_BRANCH_MIGRATIONS: dict[tuple[str, str], str] = {}
DEFAULT_2_0_BRANCH = "zenith"
RETIRED_BRANCHES = frozenset({
  "iqpilot-two-point-o-void",
  "master-iqos-void",
  "master-mici-iqos-void",
  "master-iqos-void-fast-ci",
})

BUILD_METADATA_FILENAME = "build.json"
BUILD_METADATA_CACHE = "iqpilot_build_metadata.json"
INSTALLED_RELEASE_FILENAME = ".iqpilot-release.json"
INSTALLED_SIGNATURE_FILENAME = ".iqpilot-release.sig"
RELEASE_VERIFY_KEY_FILE = "/usr/share/iqos/release-verify.pub"

training_version: str = "0.2.0"
terms_version: str = "2"


UNKNOWN_VERSION = "0.0.0"


def installed_root() -> str:
  # sealed programs import a copy of this package without version.h; their start environment names the installed one
  if os.path.basename(BASEDIR) != "_iqclosure":
    return BASEDIR
  source = os.environ.get("IQPILOT_SOURCE_ROOT", "").rstrip("/")
  return os.path.dirname(source) if os.path.isabs(source) else BASEDIR


@cache
def get_version(path: str = "") -> str:
  root = path or installed_root()
  try:
    with open(os.path.join(root, "iqpilot", "common", "version.h")) as _versionf:
      return _versionf.read().split('"')[1]
  except (OSError, IndexError):
    cloudlog.error(f"the IQ.Pilot version cannot be read below {root}")
    return UNKNOWN_VERSION


def get_release_notes(path: str = BASEDIR) -> str:
  for rel in (("iqpilot", "docs", "CHANGELOG.md"), ("docs", "CHANGELOG.md")):
    try:
      with open(os.path.join(path, *rel)) as f:
        return f.read().split('\n\n', 1)[0]
    except OSError:
      continue
  return ""


@cache
def is_prebuilt(path: str = BASEDIR) -> bool:
  return os.path.exists(os.path.join(path, 'prebuilt'))


@cache
def is_dirty(cwd: str = BASEDIR) -> bool:
  if not get_origin() or not get_short_branch():
    return True

  dirty = False
  try:
    if not is_prebuilt(cwd):
      try:
        subprocess.check_call(["git", "update-index", "--refresh"], cwd=cwd)
      except subprocess.CalledProcessError:
        pass

      branch = get_branch()
      if not branch:
        return True
      dirty = (subprocess.call(["git", "diff-index", "--quiet", branch, "--"], cwd=cwd)) != 0
  except subprocess.CalledProcessError:
    cloudlog.exception("git subprocess failed while checking dirty")
    dirty = True

  return dirty


IQPILOT_REMOTES = (
  "git.konn3kt.com/IQ.Lvbs/IQ.Pilot",
  "git.konn3kt.com/IQ.Lvbs/IQ.Pilot-Preview",
  "gitlvb.teallvbs.xyz/IQ.Lvbs/IQ.Pilot",
  "gitlvb.teallvbs.xyz/IQ.Lvbs/IQ.Pilot-Preview",
  "ssh.gitlvb.teallvbs.xyz/IQ.Lvbs/IQ.Pilot",
  "ssh.gitlvb.teallvbs.xyz/IQ.Lvbs/IQ.Pilot-Preview",
)


@dataclass
class OpenpilotMetadata:
  version: str
  release_notes: str
  git_commit: str
  git_origin: str
  git_commit_date: str
  build_style: str
  is_dirty: bool

  @property
  def iqpilot_remote(self) -> bool:
    return self.git_normalized_origin in IQPILOT_REMOTES

  @property
  def git_normalized_origin(self) -> str:
    origin = self.git_origin.replace("git@", "", 1).replace("https://", "", 1).replace(":", "/", 1)
    return origin.removesuffix(".git")


@dataclass
class BuildMetadata:
  channel: str
  openpilot: OpenpilotMetadata
  unverified: bool = False

  @property
  def tested_channel(self) -> bool:
    return not self.unverified and self.channel in TESTED_BRANCHES

  @property
  def release_channel(self) -> bool:
    return self.unverified or self.channel in RELEASE_IQ_BRANCHES

  @property
  def canonical(self) -> str:
    return f"{self.openpilot.version}-{self.openpilot.git_commit}-{self.openpilot.build_style}"

  @property
  def development_channel(self) -> bool:
    return self.channel == "dev" or self.channel.startswith("dev-") or self.channel.endswith("-prebuilt")

def build_metadata_from_dict(build_metadata: dict) -> BuildMetadata:
  channel = build_metadata.get("channel", "unknown")
  openpilot_metadata = build_metadata.get("openpilot", {})
  version = openpilot_metadata.get("version", "unknown")
  release_notes = openpilot_metadata.get("release_notes", "unknown")
  git_commit = openpilot_metadata.get("git_commit", "unknown")
  git_origin = openpilot_metadata.get("git_origin", "unknown")
  git_commit_date = openpilot_metadata.get("git_commit_date", "unknown")
  build_style = openpilot_metadata.get("build_style", "unknown")
  return BuildMetadata(channel,
            OpenpilotMetadata(
              version=version,
              release_notes=release_notes,
              git_commit=git_commit,
              git_origin=git_origin,
              git_commit_date=git_commit_date,
              build_style=build_style,
              is_dirty=False))


def git_state_key(path: str) -> list | None:
  git_dir = os.path.join(path, ".git")
  try:
    with open(os.path.join(git_dir, "HEAD"), "rb") as f:
      head = f.read()
  except OSError:
    return None
  watched = [os.path.join(git_dir, name) for name in ("HEAD", "config", "packed-refs")]
  if head.startswith(b"ref: "):
    watched.append(os.path.join(git_dir, head[5:].strip().decode(errors="replace")))
  watched += [os.path.join(path, "iqpilot", "common", "version.h"), os.path.join(path, "iqpilot", "docs", "CHANGELOG.md"),
              os.path.join(path, "docs", "CHANGELOG.md"), os.path.join(path, "prebuilt")]
  key: list = [os.path.realpath(path), head.decode(errors="replace")]
  for name in watched:
    try:
      st = os.stat(name)
      key.append([name, st.st_ino, st.st_size, st.st_mtime_ns])
    except FileNotFoundError:
      key.append([name, None])
    except OSError:
      return None
  return key


def _read_cached_metadata(cache_path: str, key: list) -> BuildMetadata | None:
  try:
    with open(cache_path) as f:
      cached = json.load(f)
    if cached.get("key") != key:
      return None
    meta = cached["metadata"]
    return BuildMetadata(meta["channel"], OpenpilotMetadata(**meta["openpilot"]))
  except (OSError, ValueError, KeyError, TypeError):
    return None


def _write_cached_metadata(cache_path: str, key: list, metadata: BuildMetadata) -> None:
  try:
    fd, tmp = tempfile.mkstemp(prefix=".build_metadata.", dir=os.path.dirname(cache_path))
  except OSError:
    return
  try:
    with os.fdopen(fd, "w") as f:
      json.dump({"key": key, "metadata": asdict(metadata)}, f)
    os.replace(tmp, cache_path)
  except OSError:
    try:
      os.unlink(tmp)
    except OSError:
      pass


def installed_release(path: str) -> dict | None:
  try:
    manifest = json.loads((pathlib.Path(path) / INSTALLED_RELEASE_FILENAME).read_bytes())
  except (OSError, ValueError):
    return None
  if not isinstance(manifest, dict) or not isinstance(manifest.get("commit"), str):
    return None
  return manifest


def release_signature_valid(path: str) -> bool:
  from cryptography.exceptions import InvalidSignature
  from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
  try:
    manifest = (pathlib.Path(path) / INSTALLED_RELEASE_FILENAME).read_bytes()
    signature = bytes.fromhex((pathlib.Path(path) / INSTALLED_SIGNATURE_FILENAME).read_text().strip())
    keys = pathlib.Path(RELEASE_VERIFY_KEY_FILE).read_text().replace(",", "\n").split()
  except (OSError, ValueError):
    return False
  for key in keys:
    try:
      Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(signature, manifest)
      return True
    except (InvalidSignature, ValueError):
      continue
  return False


def build_mark(path: str) -> str | None:
  try:
    mark = next(pathlib.Path(path).glob("*_COMMIT")).read_text().strip()
  except (OSError, StopIteration, ValueError):
    return None
  # the mark is not the published commit, so it never travels unmarked
  return "source-" + mark if len(mark) in (40, 64) and set(mark) <= set("0123456789abcdef") else None


def _unnamed_metadata(path: str) -> BuildMetadata:
  return BuildMetadata("unknown", OpenpilotMetadata(version=get_version(path), release_notes=get_release_notes(path), git_commit="unknown",
                                                   git_origin="unknown", git_commit_date="unknown", build_style="release", is_dirty=False))


def get_build_metadata(path: str = BASEDIR) -> BuildMetadata:
  if not os.path.lexists(os.path.join(path, INSTALLED_RELEASE_FILENAME)):
    commit = build_mark(path)
    if commit is None or any(os.path.lexists(os.path.join(path, name)) for name in (".git", BUILD_METADATA_FILENAME)):
      return _checkout_build_metadata(path)
    metadata = _unnamed_metadata(path)
    return replace(metadata, openpilot=replace(metadata.openpilot, git_commit=commit))
  release = installed_release(path)
  verified = release is not None and release_signature_valid(path)
  try:
    metadata = _checkout_build_metadata(path)
  except Exception:
    metadata = _unnamed_metadata(path)
  stamp = (release or {}).get("mtime") or (release or {}).get("created")
  commit_date = metadata.openpilot.git_commit_date if verified else "unknown"
  if isinstance(stamp, int) and stamp > 0:
    commit_date = f"'{stamp} {datetime.datetime.fromtimestamp(stamp, datetime.UTC).strftime('%Y-%m-%d %H:%M:%S')} +0000'"
  commit = release["commit"] if release is not None else build_mark(path) or "unknown"
  openpilot = replace(metadata.openpilot, git_commit=commit, git_commit_date=commit_date, is_dirty=not verified)
  if not verified:
    cloudlog.warning("the installed release record does not verify, the branch counts as unknown")
    return replace(metadata, channel="unknown", openpilot=openpilot, unverified=True)
  return replace(metadata, channel=release.get("branch") or metadata.channel, openpilot=openpilot)


def _checkout_build_metadata(path: str) -> BuildMetadata:
  build_metadata_path = pathlib.Path(path) / BUILD_METADATA_FILENAME

  if build_metadata_path.exists():
    build_metadata = json.loads(build_metadata_path.read_text())
    return build_metadata_from_dict(build_metadata)

  git_folder = pathlib.Path(path) / ".git"

  if git_folder.exists():
    key = git_state_key(path) if is_prebuilt(path) else None
    cache_path = os.path.join(path, ".git", BUILD_METADATA_CACHE)
    if key is not None and (cached := _read_cached_metadata(cache_path, key)) is not None:
      return cached
    metadata = _git_build_metadata(path)
    if key is not None and key == git_state_key(path):
      _write_cached_metadata(cache_path, key, metadata)
    return metadata

  cloudlog.exception("unable to get build metadata")
  raise Exception("invalid build metadata")


def _git_build_metadata(path: str) -> BuildMetadata:
  return BuildMetadata(get_short_branch(path),
                       OpenpilotMetadata(
                         version=get_version(path),
                         release_notes=get_release_notes(path),
                         git_commit=get_commit(path),
                         git_origin=get_origin(path),
                         git_commit_date=get_commit_date(path),
                         build_style="unknown",
                         is_dirty=is_dirty(path)))


if __name__ == "__main__":
  print(get_build_metadata())
