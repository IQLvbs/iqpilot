#!/usr/bin/env bash
# Python env + proprietary runtime sync for the openpilot tree.
#
# Two callers, same steps:
#   - launch_iqpilot.sh sources this at boot and calls sync_python_env. When an
#     update was already prepared this is a warm no-op; when there is real work
#     (local dev edits, failed prep) it runs under the boot spinner as before.
#   - updated.py executes this standalone right after an update is applied to
#     disk, so the heavy uv/package work happens offroad with the stack idle
#     instead of at boot alongside everything else starting at once.
#
# Variables assigned here (VENV_SITE_PACKAGES, BASE_SITE_PACKAGES, ...) are
# intentionally global: the sourced caller composes PYTHONPATH from them.

# A stamp these leave behind can end up owned by root, because updated.py runs this same file as
# root while the boot runs it as the tree owner. A plain redirect then fails with EACCES and the
# work the stamp records is redone on every boot forever -- measured on a tizi:
# .iqpilot-package-lock-sha256 root owned, so every boot reinstalled all four packages, 4.5 s.
# Renaming only needs write permission on the directory, which the tree owner has, so this replaces
# the file whoever owns it, and atomically.
_write_stamp() {
  local path="$1" tmp
  tmp="$(mktemp "${path}.XXXXXX" 2>/dev/null)" || return 1
  # mktemp makes it 0600; these stamps are read by whichever user runs the next sync
  chmod 644 "$tmp" 2>/dev/null
  if printf '%s\n' "$2" > "$tmp" && mv -f "$tmp" "$path"; then return 0; fi
  rm -f "$tmp" 2>/dev/null
  return 1
}

_iq_maybe_sudo() {
  if [ -f /run/iqpilot-boot-prepare.done ]; then
    "$@"
  else
    sudo -n "$@"
  fi
}

# a package_runtime left behind by a release tree outranks the installed packages, so only a prebuilt tree may use it
iq_package_runtime_root() {
  if [ -f "$1/prebuilt" ] && [ -d "$1/artifacts/package_runtime" ]; then
    printf '%s\n' "$1/artifacts/package_runtime"
  fi
}

_iq_package_runtime_stamp_find() (
  set -o pipefail
  local listing
  [ -L "$1" ] && return 1
  listing="$(find "$1" -mindepth 1 \( -name __pycache__ -prune \) -o \( -name '*.pyc' \) -o -printf '%P\t%y\t%m\t%s\t%T@\n' 2>/dev/null | LC_ALL=C awk -F '\t' '
    BEGIN { t["f"] = 32768; t["d"] = 16384; t["l"] = 40960; t["p"] = 4096; t["s"] = 49152; t["c"] = 8192; t["b"] = 24576 }
    NF != 5 || !($2 in t) || $1 ~ /[^ -~]/ || $3 !~ /^[0-7]+$/ || $4 !~ /^[0-9]+$/ { exit 1 }
    $5 !~ /^[0-9]+\.[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]$/ { exit 1 }
    $2 == "d" { printf "%s\tdir\n", $1; next }
    {
      split($5, ts, ".")
      ns = ts[1] substr(ts[2], 1, 9)
      sub(/^0+/, "", ns)
      if (ns == "") ns = "0"
      printf "%s\t%d:%s:%s\n", $1, t[$2], $4, ns
    }')" || return 1
  [ -n "$listing" ] || return 1
  { [ -n "$2" ] && printf '%s\n' "$2"; printf '%s\n' "$listing" | LC_ALL=C sort | tr '\t\n' '\000\000'; } \
    | sha256sum | { read -r sum _ && [ -n "$sum" ] && printf 'verified-v5:%s\n' "$sum"; }
)

# Version the proof so an import-only stamp from an older launcher is rechecked.
# Directory mtimes, permission bits and bytecode caches change on every boot, so only the file list and file size/mtime count.
iq_package_runtime_stamp() {
  local root head
  root="$(iq_package_runtime_root "$1")"
  [ -n "$root" ] || return 0
  head="$(git -C "$1" rev-parse HEAD 2>/dev/null)"
  _iq_package_runtime_stamp_find "$root" "$head" && return 0
  python3 -S - "$root" "$head" <<'PY_STAMP'
import hashlib
import os
import stat
import sys

root = sys.argv[1]
digest = hashlib.sha256((sys.argv[2] + "\n").encode() if sys.argv[2] else b"")
entries = []
pending = [""]
while pending:
  rel = pending.pop()
  with os.scandir(os.path.join(root, rel)) as it:
    for entry in it:
      if entry.name == "__pycache__" or entry.name.endswith(".pyc"):
        continue
      child = os.path.join(rel, entry.name)
      info = entry.stat(follow_symlinks=False)
      if stat.S_ISDIR(info.st_mode):
        pending.append(child)
      entries.append((child, info))
entries.sort(key=lambda item: item[0])
for rel, info in entries:
  digest.update(os.fsencode(rel))
  if stat.S_ISDIR(info.st_mode):
    digest.update(b"\0dir\0")
  else:
    digest.update(f"\0{stat.S_IFMT(info.st_mode)}:{info.st_size}:{info.st_mtime_ns}\0".encode())
print("verified-v5:" + digest.hexdigest())
PY_STAMP
}

sync_python_env() {
  local DIR
  DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )/../.." >/dev/null && pwd )"

  # Best-effort: install the verified runtime before anything starts the services that
  # need it. This only succeeds on a tree that has built _verified_import.so, so on a
  # prebuilt release install it is a no-op -- there the runtime arrives with the IQ.OS
  # flash, whose image bakes it in. What actually fixes the 20+ minute first-install hang
  # is --no-block on the service starts below: hephaestusd/ble-transportd/flockd each
  # ExecStartPre-wait up to 600s for /usr/libexec/iqpilot/iqpilot_bundle_runner.
  if [ -x "$DIR/iqpilot/system/proprietary_runtime/install_verified_runtime.sh" ]; then
    "$DIR/iqpilot/system/proprietary_runtime/install_verified_runtime.sh" || true
  fi
  type boot_phase >/dev/null 2>&1 && boot_phase "env_sync: verified runtime done"

  # Install/update proprietary runtime bundles.
  if [ -f "$DIR/artifacts/runtime/ensure_private_installed.sh" ]; then
    bash "$DIR/artifacts/runtime/ensure_private_installed.sh" || true
  fi

  type boot_phase >/dev/null 2>&1 && boot_phase "env_sync: private bundles done"
  # the helper only changes when the credential blob or the remote does
  GIT_CREDS_KEY="$({ stat -c '%s %Y' /data/params/d/GitAuthBlob; git -C "$DIR" config --get remote.origin.url; test -f /data/konn3kt/git_credential_helper.py && echo helper; } 2>/dev/null | cksum)"
  if [ "$GIT_CREDS_KEY" != "$(cat "$DIR/.iqpilot-git-creds-key" 2>/dev/null)" ]; then
    PYTHONPATH="$DIR" /usr/local/venv/bin/python3 -c "from iqpilot.common.git_creds import install_credential_helper; install_credential_helper('$DIR')" 2>/dev/null || true
    GIT_CREDS_KEY="$({ stat -c '%s %Y' /data/params/d/GitAuthBlob; git -C "$DIR" config --get remote.origin.url; test -f /data/konn3kt/git_credential_helper.py && echo helper; } 2>/dev/null | cksum)"
    _write_stamp "$DIR/.iqpilot-git-creds-key" "$GIT_CREDS_KEY" || true
  fi
  type boot_phase >/dev/null 2>&1 && boot_phase "env_sync: git creds done"
  if [ -n "$(iq_package_runtime_root "$DIR")" ] && [ ! -e "$DIR/.venv" ] && [ ! -L "$DIR/.venv" ]; then
    # the import probe costs ~3 s of boot (panda pulls capnp+numpy); it is only repeated when the
    # checkout or the vendored runtime tree changed since the last successful probe
    PACKAGE_RUNTIME_STAMP="${IQ_VERIFIED_PACKAGE_RUNTIME_STAMP:-}"
    unset IQ_VERIFIED_PACKAGE_RUNTIME_STAMP
    [ -n "$PACKAGE_RUNTIME_STAMP" ] || PACKAGE_RUNTIME_STAMP="$(iq_package_runtime_stamp "$DIR")" || PACKAGE_RUNTIME_STAMP=""
    if [ -n "$PACKAGE_RUNTIME_STAMP" ] && [ "$PACKAGE_RUNTIME_STAMP" = "$(cat "$DIR/.iqpilot-package-runtime-ok" 2>/dev/null)" ]; then
      VENV_SITE_PACKAGES=""
      return 0
    fi
    # the import probe writes __pycache__ and moves directory mtimes, so the stamp is taken again after it
    if BASE_SITE_PACKAGES="$(PYTHONPATH="$DIR/artifacts/package_runtime" /usr/local/venv/bin/python3 -c 'import iqdbc, msgq, panda, capnp, raylib_nb, site; print(site.getsitepackages()[0])' 2>/dev/null)" \
        && PYTHONPATH="$DIR:$DIR/artifacts/package_runtime" /usr/local/venv/bin/python3 "$DIR/iqpilot/system/runtime_packages_verify.py" 2>/dev/null; then
      PACKAGE_RUNTIME_STAMP="$(iq_package_runtime_stamp "$DIR")" || PACKAGE_RUNTIME_STAMP=""
      if [ -n "$PACKAGE_RUNTIME_STAMP" ]; then
        _write_stamp "$DIR/.iqpilot-package-runtime-ok" "$PACKAGE_RUNTIME_STAMP" || true
      fi
      VENV_SITE_PACKAGES=""
      return 0
    fi
  fi
  PACKAGE_SOURCES_ID="$(/usr/local/venv/bin/python3 "$DIR/iqpilot/system/runtime_package_sources.py" "$DIR" --digest)" || return 1
  # Keep the final empty field so installed package stamps remain valid.
  PACKAGE_LOCK_SHA="$(printf '%s\n%s\n\n' "$(sha256sum "$DIR/uv.lock" | awk '{print $1}')" "$PACKAGE_SOURCES_ID" | sha256sum | awk '{print $1}')"
  INSTALLED_PACKAGE_LOCK_SHA="$(cat "$DIR/.iqpilot-package-lock-sha256" 2>/dev/null || true)"
  printf '%s\n' "$PACKAGE_LOCK_SHA" > "$DIR/.iqpilot-package-lock-cache" 2>/dev/null || true
  BASE_SITE_PACKAGES="$(/usr/local/venv/bin/python3 -c 'import site; print(site.getsitepackages()[0])')"
  # The legacy cffi raylib distribution belongs to the OS venv; remove stale project copies.
  # Keep the canonical raylib_nanobind binding. Checking dist-info names avoids the cost of
  # another interpreter and importlib.metadata scan at every boot.
  PROJECT_RAYLIB=""
  for _ri in "$DIR"/.venv/lib/python*/site-packages/raylib-[0-9]*.dist-info; do
    [ -e "$_ri" ] && { PROJECT_RAYLIB="$DIR/.venv"; break; }
  done
  if [[ "$PROJECT_RAYLIB" = "$DIR/.venv"* ]]; then
    _iq_maybe_sudo rm -rf "$DIR/.venv"
    rm -f "$DIR/.iqpilot-package-lock-sha256"
    INSTALLED_PACKAGE_LOCK_SHA=""
  fi
  VENV_SITE_PACKAGES="$("$DIR/.venv/bin/python3" -c 'import site; print(site.getsitepackages()[0])' 2>/dev/null || true)"
  REQUIRED_IMPORTS="iqdbc, msgq, panda, capnp, raylib_nb"
  [ -f "$DIR/prebuilt" ] || REQUIRED_IMPORTS="$REQUIRED_IMPORTS, meowgrad"
  PACKAGES_READY=0
  if [ -n "$(iq_package_runtime_root "$DIR")" ] && PYTHONPATH="$DIR/artifacts/package_runtime" /usr/local/venv/bin/python3 -c "import $REQUIRED_IMPORTS" 2>/dev/null \
      && PYTHONPATH="$DIR/artifacts/package_runtime" /usr/local/venv/bin/python3 "$DIR/iqpilot/system/runtime_packages_verify.py" 2>/dev/null; then
    PACKAGES_READY=1
  elif [ "$PACKAGE_LOCK_SHA" = "$INSTALLED_PACKAGE_LOCK_SHA" ] && "$DIR/.venv/bin/python3" -c "import $REQUIRED_IMPORTS" 2>/dev/null \
      && "$DIR/.venv/bin/python3" "$DIR/iqpilot/system/runtime_packages_verify.py"; then
    # a top-level import passes on a partially extracted install (lazy backends),
    # so readiness also requires every wheel RECORD file to exist on disk
    PACKAGES_READY=1
  fi
  if [ ! -f "$DIR/prebuilt" ] && [ ! -x "$DIR/.venv/bin/python3" ]; then
    PACKAGES_READY=0
  fi
  if [ "$PACKAGES_READY" != "1" ]; then
    UV_CACHE_DIR="$DIR/.uv-cache"
    mkdir -p "$UV_CACHE_DIR" "$DIR/.uv-tmp" || return 1
    # Our packages are local sources. Legacy source installs may still need the Git host;
    # bound the TLS/RTC readiness wait and use the credential helper installed above.
    if grep -q 'git+https://git.konn3kt.com' "$DIR/pyproject.toml"; then
      for _ in $(seq 1 12); do
        curl -sS --connect-timeout 2 --max-time 3 -o /dev/null https://git.konn3kt.com/ 2>/dev/null && break
        sleep 1
      done
    fi
    if [ ! -x "$DIR/.venv/bin/python3" ]; then
      UV_CACHE_DIR="$UV_CACHE_DIR" TMPDIR="$DIR/.uv-tmp" PATH="/usr/local/venv/bin:/usr/bin:$PATH" uv venv --python /usr/local/venv/bin/python3 "$DIR/.venv" || return 1
      VENV_SITE_PACKAGES="$("$DIR/.venv/bin/python3" -c 'import site; print(site.getsitepackages()[0])')"
    fi
    _iq_maybe_sudo chown -R "$(id -u):$(id -g)" "$DIR/.venv" "$UV_CACHE_DIR" "$DIR/artifacts/package_sources" 2>/dev/null || true
    if [ "$PACKAGES_READY" != "1" ]; then
      IQDBC_PACKAGE_SOURCE=""
      PYCAPNP_PACKAGE_SOURCE=""
      RAYLIB_PACKAGE_SOURCE=""
      PACKAGE_SOURCES=()
      while IFS=$'\t' read -r package_name package_source; do
        if [ "$package_name" = "iqdbc" ]; then
          IQDBC_PACKAGE_SOURCE="$package_source"
          PACKAGE_SOURCES+=("$package_source")
        elif [ "$package_name" = "pycapnp" ]; then
          PYCAPNP_PACKAGE_SOURCE="$package_source"
        elif [ "$package_name" = "raylib-nanobind" ]; then
          RAYLIB_PACKAGE_SOURCE="$package_source"
        else
          PACKAGE_SOURCES+=("$package_source")
        fi
      done < <(/usr/local/venv/bin/python3 "$DIR/iqpilot/system/runtime_package_sources.py" "$DIR")
      if [ "${#PACKAGE_SOURCES[@]}" = "0" ] || [ -z "$IQDBC_PACKAGE_SOURCE" ] || [ -z "$PYCAPNP_PACKAGE_SOURCE" ] || [ -z "$RAYLIB_PACKAGE_SOURCE" ]; then
        return 1
      fi
      # Panda imports iqdbc to find its safety headers, so the project's packages
      # must win over any copy in the OS venv.
      PACKAGE_BUILD_PYTHONPATH="$VENV_SITE_PACKAGES:$BASE_SITE_PACKAGES"
      # The base AGNOS venv ships Eigen as a Python package instead of under
      # /usr/include, so source-package builds need its install directory on the compiler include path.
      # Resolve it through Python rather than pinning the Python minor version.
      EIGEN_INCLUDE_ROOT="$(/usr/local/venv/bin/python3 -c \
        'from pathlib import Path; import eigen; root = Path(eigen.__file__).resolve().parent / "install"; assert (root / "eigen3/Eigen/Dense").is_file(); print(root)' \
        2>/dev/null || true)"
      PACKAGE_BUILD_CPATH="${CPATH:-}"
      if [ -n "$EIGEN_INCLUDE_ROOT" ]; then
        PACKAGE_BUILD_CPATH="$EIGEN_INCLUDE_ROOT${PACKAGE_BUILD_CPATH:+:$PACKAGE_BUILD_CPATH}"
      fi
      # pycapnp builds its bundled Cap'n Proto with cmake, declared in build-system.requires.
      # Honor those requirements: the device base venv does not supply that build tool.
      UV_CACHE_DIR="$UV_CACHE_DIR" TMPDIR="$DIR/.uv-tmp" PYTHONPATH="$PACKAGE_BUILD_PYTHONPATH" PATH="/usr/local/venv/bin:/usr/bin:$PATH" \
        uv pip install --python "$DIR/.venv/bin/python" --no-deps --reinstall "$PYCAPNP_PACKAGE_SOURCE" || return 1
      # The native UI binding declares its pinned nanobind headers in build-system.requires.
      # Keep this build isolated rather than assuming those headers exist in the OS venv.
      UV_CACHE_DIR="$UV_CACHE_DIR" TMPDIR="$DIR/.uv-tmp" PYTHONPATH="$PACKAGE_BUILD_PYTHONPATH" PATH="/usr/local/venv/bin:/usr/bin:$PATH" \
        uv pip install --python "$DIR/.venv/bin/python" --no-deps --reinstall "$RAYLIB_PACKAGE_SOURCE" || return 1
      UV_CACHE_DIR="$UV_CACHE_DIR" TMPDIR="$DIR/.uv-tmp" PYTHONPATH="$PACKAGE_BUILD_PYTHONPATH" CPATH="$PACKAGE_BUILD_CPATH" PATH="/usr/local/venv/bin:/usr/bin:$PATH" \
        uv pip install --python "$DIR/.venv/bin/python" --no-build-isolation --no-deps --reinstall "$IQDBC_PACKAGE_SOURCE" || return 1
      UV_CACHE_DIR="$UV_CACHE_DIR" TMPDIR="$DIR/.uv-tmp" PYTHONPATH="$PACKAGE_BUILD_PYTHONPATH" CPATH="$PACKAGE_BUILD_CPATH" PATH="/usr/local/venv/bin:/usr/bin:$PATH" \
        uv pip install --python "$DIR/.venv/bin/python" --no-build-isolation --no-deps --reinstall "${PACKAGE_SOURCES[@]}" || return 1
      _write_stamp "$DIR/.iqpilot-package-lock-sha256" "$PACKAGE_LOCK_SHA" \
        || echo "WARNING: could not record the package lock stamp; packages will reinstall next boot" >&2
    fi
  fi
  if [ ! -f "$DIR/prebuilt" ] && [ ! -x "$DIR/.venv/bin/python3" ]; then
    return 1
  fi
  if [ -n "$VENV_SITE_PACKAGES" ]; then
    printf 'import site; site.addsitedir("%s")\n' "$BASE_SITE_PACKAGES" | _iq_maybe_sudo tee "$VENV_SITE_PACKAGES/iqpilot-system-venv.pth" >/dev/null
  fi
}

# A 1.0 updater runs this on IQ.OS 4, which cannot prepare this prebuilt tree, and holds its reboot until this succeeds.
iq_prebuilt_on_iqos4() {
  local version
  version="$(cat "${IQOS_VERSION_FILE:-/VERSION}" 2>/dev/null)"
  [ -f "$1/prebuilt" ] && [[ "${version#IQ.OS }" == 4.* ]]
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  if iq_prebuilt_on_iqos4 "$(dirname "${BASH_SOURCE[0]}")/../.."; then
    echo "env_sync: skipped on IQ.OS 4, the launcher moves the system after the reboot"
    exit 0
  fi
  sync_python_env
  exit $?
fi

# NOTE: keep this file in lockstep with the launch-time expectations above --
# updated.py invokes it standalone and launch_iqpilot.sh sources it.
