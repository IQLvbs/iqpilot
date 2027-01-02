#!/usr/bin/env python3
import hashlib
import subprocess
import sys
from pathlib import Path
import tomllib


PACKAGE_NAMES = ("msgq", "iqdbc", "panda", "pycapnp", "meowgrad", "raylib-nanobind")
def package_sources(root: Path) -> dict[str, Path]:
  declarations = tomllib.loads((root / "pyproject.toml").read_text()).get("tool", {}).get("uv", {}).get("sources", {})
  sources = {}
  for name, declaration in declarations.items():
    if isinstance(declaration, list):
      local = [entry for entry in declaration if isinstance(entry, dict) and "path" in entry]
      if len(local) != 1:
        raise RuntimeError(f"expected one local {name} package source")
      declaration = local[0]
    if not isinstance(declaration, dict) or "path" not in declaration:
      raise RuntimeError(f"missing local {name} package source")
    source = (root / declaration["path"]).resolve()
    if not source.is_dir():
      raise RuntimeError(f"missing {name} package source: {source}")
    sources[name] = source
  return sources


def sources_digest(sources: dict[str, Path]) -> str:
  digest = hashlib.sha256()
  for name, source in sorted(sources.items()):
    digest.update(name.encode() + b"\0")
    try:
      listing = subprocess.check_output(["git", "-C", str(source), "ls-files", "-s", "-z", "--", "."], stderr=subprocess.DEVNULL)
      if not listing:
        raise ValueError("source is not tracked")
      digest.update(listing)
      tracked = subprocess.check_output(["git", "-C", str(source), "diff", "--relative", "--name-only", "-z", "--", "."])
      others = subprocess.check_output(["git", "-C", str(source), "ls-files", "--others", "--exclude-standard", "-z", "--", "."])
      changed = [q.decode() for q in tracked.split(b"\0") if q]
      extra = [q.decode() for q in others.split(b"\0") if q
               if not set(Path(q.decode()).parts) & {".git", ".venv", "__pycache__", "build", "dist"} and not q.decode().endswith(".pyc")]
      files = [source / p for p in sorted(set(changed + extra))]
    except (subprocess.CalledProcessError, ValueError):
      files = sorted(path for path in source.rglob("*") if path.is_file()
                     and not set(path.relative_to(source).parts) & {".git", ".venv", "__pycache__", "build", "dist"}
                     and path.suffix != ".pyc")
    for path in files:
      digest.update(path.relative_to(source).as_posix().encode() + b"\0")
      digest.update(path.read_bytes() if path.is_file() else b"<deleted>")
  return digest.hexdigest()


def main() -> None:
  sources = package_sources(Path(sys.argv[1]).resolve())
  if "--digest" in sys.argv[2:]:
    print(sources_digest(sources))
  else:
    for name in PACKAGE_NAMES:
      print(f"{name}\t{sources[name]}")


if __name__ == "__main__":
  main()
