#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )/../.." >/dev/null && pwd )"
exec 9>"${ROOT_DIR}/.iqpilot-install.lock"
flock -x 9
INSTALL_ROOT="${ROOT_DIR}/.iqpilot"
BUNDLES_ROOT="${INSTALL_ROOT}/bundles"
VERIFY_SCRIPT="${ROOT_DIR}/artifacts/runtime/verify_proprietary_bundle.py"

request_label_pass() {
  local version
  version="$(cat "${IQOS_VERSION_FILE:-/VERSION}" 2>/dev/null || true)"
  [[ "${version#IQ.OS }" == 4.* ]] || return 0
  # IQ.OS 5 labels a slot only while its root has no label, and whatever IQ.OS 4 creates in it has none
  python3 -I -c 'import os, sys; sys.exit("security.selinux" not in os.listxattr(sys.argv[1]))' "${ROOT_DIR}" || return 0
  sudo -n python3 -I -c 'import os, sys; os.removexattr(sys.argv[1], "security.selinux")' "${ROOT_DIR}" \
    || echo "private bundles: ${ROOT_DIR} keeps its label, IQ.OS 5 will not label what was written here" >&2
}

ensure_runtime_access() {
  python3 - "$1" <<'PYACCESS'
from pathlib import Path
import stat
import sys

root = Path(sys.argv[1])
for directory in (root, root / "bundles"):
  mode = stat.S_IMODE(directory.stat().st_mode)
  if mode & 0o555 != 0o555:
    directory.chmod(mode | 0o555)
PYACCESS
}

link_tree() {
  copy_without_labels -al "$1"/. "$2"/ 2>/dev/null || copy_without_labels -a "$1"/. "$2"/
}

copy_without_labels() {
  if cp --version >/dev/null 2>&1; then
    cp "$1" --no-preserve=context,xattr "${@:2}"
  else
    cp "$@"
  fi
}

share_installed_files() {
  local source_root="$1" installed_root="$2" relative
  [ -d "${source_root}" ] && [ -d "${installed_root}" ] || return 0
  while IFS= read -r -d '' relative; do
    [ -f "${source_root}/${relative}" ] || continue
    [ "$(stat -c %i "${source_root}/${relative}")" = "$(stat -c %i "${installed_root}/${relative}")" ] && continue
    [ "$(stat -c %a "${source_root}/${relative}")" = "$(stat -c %a "${installed_root}/${relative}")" ] || continue
    cmp -s "${source_root}/${relative}" "${installed_root}/${relative}" || continue
    ln -f "${source_root}/${relative}" "${installed_root}/${relative}.share.$$" 2>/dev/null || continue
    mv -f "${installed_root}/${relative}.share.$$" "${installed_root}/${relative}"
  done < <(cd "${installed_root}" && find . -type f -print0)
}

share_installed_bundles() {
  local bundle
  for bundle in iqpilot_navd_private iqpilot_hephaestusd_private iqpilot_model_selector_private iqpilot_commander_private iqpilot_updater_private iqpilot_valhalla_runtime; do
    share_installed_files "${ROOT_DIR}/artifacts/${bundle}" "${BUNDLES_ROOT}/${bundle}" || true
  done
}

manifest_hash() {
  local manifest_path="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "${manifest_path}" | awk '{print $1}'
  else
    shasum -a 256 "${manifest_path}" | awk '{print $1}'
  fi
}

NAVD_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_navd_private"
HEPHA_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_hephaestusd_private"
MODEL_SELECTOR_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_model_selector_private"
ALC_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_alc_private"
COMMANDER_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_commander_private"
VEHICLE_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_vehicle_private"
UPDATER_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_updater_private"
VALHALLA_RUNTIME_BUNDLE="${ROOT_DIR}/artifacts/iqpilot_valhalla_runtime"
BUNDLE_INSTALL_NAVD="${BUNDLES_ROOT}/iqpilot_navd_private"
BUNDLE_INSTALL_HEPHA="${BUNDLES_ROOT}/iqpilot_hephaestusd_private"
BUNDLE_INSTALL_MODEL_SELECTOR="${BUNDLES_ROOT}/iqpilot_model_selector_private"
BUNDLE_INSTALL_ALC="${BUNDLES_ROOT}/iqpilot_alc_private"
BUNDLE_INSTALL_COMMANDER="${BUNDLES_ROOT}/iqpilot_commander_private"
BUNDLE_INSTALL_VEHICLE="${BUNDLES_ROOT}/iqpilot_vehicle_private"
BUNDLE_INSTALL_UPDATER="${BUNDLES_ROOT}/iqpilot_updater_private"
BUNDLE_INSTALL_VALHALLA_RUNTIME="${BUNDLES_ROOT}/iqpilot_valhalla_runtime"
NAVD_STATE_FILE="${INSTALL_ROOT}/.installed_navd_manifest.sha256"
HEPHA_STATE_FILE="${INSTALL_ROOT}/.installed_hephaestusd_manifest.sha256"
MODEL_SELECTOR_STATE_FILE="${INSTALL_ROOT}/.installed_model_selector_manifest.sha256"
ALC_STATE_FILE="${INSTALL_ROOT}/.installed_alc_manifest.sha256"
COMMANDER_STATE_FILE="${INSTALL_ROOT}/.installed_commander_manifest.sha256"
VEHICLE_STATE_FILE="${INSTALL_ROOT}/.installed_vehicle_manifest.sha256"
UPDATER_STATE_FILE="${INSTALL_ROOT}/.installed_updater_manifest.sha256"
VALHALLA_RUNTIME_STATE_FILE="${INSTALL_ROOT}/.installed_valhalla_runtime_manifest.sha256"
NAVD_SENTINEL_BASE="${BUNDLE_INSTALL_NAVD}/python/iqpilot_private/navd/iqmapd"
HEPHA_SENTINEL_BASE="${BUNDLE_INSTALL_HEPHA}/python/iqpilot_private/konn3kt/hephaestus/hephaestusd"
MODEL_SELECTOR_SENTINEL_BASE="${BUNDLE_INSTALL_MODEL_SELECTOR}/python/iqpilot_private/models/helpers"
ALC_SENTINEL_BASE="${BUNDLE_INSTALL_ALC}/python/iqpilot_private/konn3kt/iqlvbs/alc"
COMMANDER_SENTINEL_BASE="${BUNDLE_INSTALL_COMMANDER}/python/iqpilot_private/konn3kt/iqlvbs/iqlvbs_commander"
VEHICLE_SENTINEL_BASE="${BUNDLE_INSTALL_VEHICLE}/python/iqpilot_private/konn3kt/iqlvbs/vehicle_state"
UPDATER_SENTINEL_BASE="${BUNDLE_INSTALL_UPDATER}/python/iqpilot_private/updater/git_remote"
VALHALLA_RUNTIME_SENTINEL="${BUNDLE_INSTALL_VALHALLA_RUNTIME}/valhalla_runtime/bin/valhalla_service"

NAVD_HASH=""
HEPHA_HASH=""
MODEL_SELECTOR_HASH=""
ALC_HASH=""
COMMANDER_HASH=""
VEHICLE_HASH=""
UPDATER_HASH=""
VALHALLA_RUNTIME_HASH=""
NEED_INSTALL=0
HAVE_BUNDLE=0

seed_hepha_ble_runtime() {
  if [ ! -f "${HEPHA_BUNDLE}/manifest.json" ]; then
    return 0
  fi

  PYTHONPATH="${ROOT_DIR}" python3 <<'PY'
from pathlib import Path
import os
import secrets

BLE_ENABLE_PARAM = "Konn3ktBleTransportEnabled"
PRIMARY_AUTH_DIR = Path("/data/konn3kt_ble")
FALLBACK_AUTH_DIR = Path("/data/openpilot/.konn3kt_ble")


def own_as_comma(path: Path) -> None:
  # the root-run daemon wrapper must seed these 0700 root before the launcher runs
  if os.geteuid() == 0:
    try:
      os.chown(path, 1000, 1000)
    except Exception:
      pass


def ensure_dir(path: Path, mode: int) -> bool:
  try:
    path.mkdir(parents=True, exist_ok=True)
    try:
      os.chmod(path, mode)
    except Exception:
      pass
    own_as_comma(path)
    return True
  except Exception:
    return False


def write_if_missing(path: Path, contents: str, mode: int) -> None:
  if path.exists():
    own_as_comma(path)
    return
  path.write_text(contents, encoding="utf-8")
  try:
    os.chmod(path, mode)
  except Exception:
    pass
  own_as_comma(path)


def seed_ble_enable_param() -> None:
  try:
    from openpilot.common.params import Params
    params = Params()
    if params.get(BLE_ENABLE_PARAM) is None:
      params.put_bool(BLE_ENABLE_PARAM, True)
    return
  except Exception:
    pass

  param_path = Path("/data/params/d") / BLE_ENABLE_PARAM
  if ensure_dir(param_path.parent, 0o755):
    try:
      if not param_path.exists():
        param_path.write_bytes(b"1")
    except Exception:
      pass


def seed_ble_auth_artifacts() -> None:
  auth_dir = None
  for candidate in (PRIMARY_AUTH_DIR, FALLBACK_AUTH_DIR):
    if ensure_dir(candidate, 0o700):
      auth_dir = candidate
      break

  if auth_dir is None:
    return

  write_if_missing(auth_dir / "approved_clients.json", "{}\n", 0o600)
  write_if_missing(auth_dir / "install_credentials.json", "{}\n", 0o600)
  write_if_missing(auth_dir / "dev_secret", f"{secrets.token_hex(32)}\n", 0o600)


seed_ble_enable_param()
seed_ble_auth_artifacts()
PY

  if [ -d /usr/lib/python3/dist-packages/gi ]; then
    ln -sfn /usr/lib/python3/dist-packages/gi "${ROOT_DIR}/gi"
  fi
}

module_present() {
  local base_path="$1"
  if [ -f "${base_path}.pyc" ]; then
    return 0
  fi
  if compgen -G "${base_path}".*.so >/dev/null; then
    return 0
  fi
  return 1
}

apply_manifest_modes() {
  local bundle_root="$1"
  if [ ! -f "${bundle_root}/manifest.json" ]; then
    return 0
  fi

  python3 - "${bundle_root}" <<'PY'
from pathlib import Path
import json
import os
import sys

root = Path(sys.argv[1])
manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
for rel, meta in manifest.items():
  if rel in {"signatures", "runtime"} or not isinstance(meta, dict) or "mode" not in meta:
    continue
  path = root / rel
  if path.exists():
    os.chmod(path, int(meta["mode"]))
PY
}

BATCH_VERIFY_RESULTS=""
batch_verify_installed() {
  local roots=()
  local root
  for root in "$@"; do
    [ -f "${root}/manifest.json" ] && roots+=("${root}")
  done
  [ ${#roots[@]} -eq 0 ] && return 0
  BATCH_VERIFY_RESULTS="$(python3 "${VERIFY_SCRIPT}" --apply-modes --report "${roots[@]}" 2>/tmp/iqpilot_private_verify.err || true)"
}

installed_bundle_valid() {
  local bundle_root="$1"
  if [ ! -f "${bundle_root}/manifest.json" ]; then
    return 1
  fi
  local resolved
  resolved="$(cd "${bundle_root}" >/dev/null 2>&1 && pwd)" || return 1
  printf '%s\n' "${BATCH_VERIFY_RESULTS}" | grep -qxF "OK ${resolved}"
}

STAMP_FILE="${INSTALL_ROOT}/.ensure_private_stamp"
install_stamp() {
  {
    for bundle in "${NAVD_BUNDLE}" "${HEPHA_BUNDLE}" "${MODEL_SELECTOR_BUNDLE}" "${ALC_BUNDLE}" "${COMMANDER_BUNDLE}" "${VEHICLE_BUNDLE}" "${UPDATER_BUNDLE}" "${VALHALLA_RUNTIME_BUNDLE}"; do
      [ -f "${bundle}/manifest.json" ] && sha256sum "${bundle}/manifest.json"
    done
    cat "${INSTALL_ROOT}"/.installed_*_manifest.sha256 2>/dev/null
    stat -c '%n %s %Y' "${NAVD_SENTINEL_BASE}".* "${HEPHA_SENTINEL_BASE}".* "${MODEL_SELECTOR_SENTINEL_BASE}".* \
      "${ALC_SENTINEL_BASE}".* "${COMMANDER_SENTINEL_BASE}".* "${VEHICLE_SENTINEL_BASE}".* "${UPDATER_SENTINEL_BASE}".* "${VALHALLA_RUNTIME_SENTINEL}" 2>/dev/null
    stat -c '%a' "${INSTALL_ROOT}" "${BUNDLES_ROOT}" 2>/dev/null
  } | sha256sum | awk '{print $1}'
}
write_stamp() {
  printf '%s\n' "$(install_stamp)" > "${STAMP_FILE}" 2>/dev/null || return 0
  if [ "$(id -u)" = 0 ]; then
    chown 1000:1000 "${STAMP_FILE}" 2>/dev/null || true
  fi
}
if [ -f "${STAMP_FILE}" ] && [ "$(cat "${STAMP_FILE}" 2>/dev/null)" = "$(install_stamp)" ]; then
  exit 0
fi
echo "private bundles: stamp miss, running the full check"

batch_verify_installed \
  "${BUNDLE_INSTALL_NAVD}" "${BUNDLE_INSTALL_HEPHA}" "${BUNDLE_INSTALL_MODEL_SELECTOR}" \
  "${BUNDLE_INSTALL_ALC}" "${BUNDLE_INSTALL_COMMANDER}" "${BUNDLE_INSTALL_VEHICLE}" "${BUNDLE_INSTALL_UPDATER}" \
  "${BUNDLE_INSTALL_VALHALLA_RUNTIME}"

if [ -f "${NAVD_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${NAVD_BUNDLE}" || true
  HAVE_BUNDLE=1
  NAVD_HASH="$(manifest_hash "${NAVD_BUNDLE}/manifest.json")"
  NAVD_DST_HASH=""
  if [ -f "${NAVD_STATE_FILE}" ]; then
    NAVD_DST_HASH="$(cat "${NAVD_STATE_FILE}" 2>/dev/null || true)"
  fi
  if ! module_present "${NAVD_SENTINEL_BASE}" || [ "${NAVD_HASH}" != "${NAVD_DST_HASH}" ] || ! installed_bundle_valid "${BUNDLE_INSTALL_NAVD}"; then
    echo "private bundles: navd needs install (sentinel $(module_present "${NAVD_SENTINEL_BASE}" && echo ok || echo missing), hash $([ "${NAVD_HASH}" = "${NAVD_DST_HASH}" ] && echo same || echo changed), verify $(installed_bundle_valid "${BUNDLE_INSTALL_NAVD}" && echo ok || echo failed))"
    NEED_INSTALL=1
  fi
fi

if [ -f "${HEPHA_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${HEPHA_BUNDLE}" || true
  HAVE_BUNDLE=1
  HEPHA_HASH="$(manifest_hash "${HEPHA_BUNDLE}/manifest.json")"
  HEPHA_DST_HASH=""
  if [ -f "${HEPHA_STATE_FILE}" ]; then
    HEPHA_DST_HASH="$(cat "${HEPHA_STATE_FILE}" 2>/dev/null || true)"
  fi
  if ! module_present "${HEPHA_SENTINEL_BASE}" || [ "${HEPHA_HASH}" != "${HEPHA_DST_HASH}" ] || ! installed_bundle_valid "${BUNDLE_INSTALL_HEPHA}"; then
    echo "private bundles: hepha needs install (sentinel $(module_present "${HEPHA_SENTINEL_BASE}" && echo ok || echo missing), hash $([ "${HEPHA_HASH}" = "${HEPHA_DST_HASH}" ] && echo same || echo changed), verify $(installed_bundle_valid "${BUNDLE_INSTALL_HEPHA}" && echo ok || echo failed))"
    NEED_INSTALL=1
  fi
fi

if [ -f "${MODEL_SELECTOR_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${MODEL_SELECTOR_BUNDLE}" || true
  HAVE_BUNDLE=1
  MODEL_SELECTOR_HASH="$(manifest_hash "${MODEL_SELECTOR_BUNDLE}/manifest.json")"
  MODEL_SELECTOR_DST_HASH=""
  if [ -f "${MODEL_SELECTOR_STATE_FILE}" ]; then
    MODEL_SELECTOR_DST_HASH="$(cat "${MODEL_SELECTOR_STATE_FILE}" 2>/dev/null || true)"
  fi
  if ! module_present "${MODEL_SELECTOR_SENTINEL_BASE}" || [ "${MODEL_SELECTOR_HASH}" != "${MODEL_SELECTOR_DST_HASH}" ] || ! installed_bundle_valid "${BUNDLE_INSTALL_MODEL_SELECTOR}"; then
    echo "private bundles: model_selector needs install (sentinel $(module_present "${MODEL_SELECTOR_SENTINEL_BASE}" && echo ok || echo missing), hash $([ "${MODEL_SELECTOR_HASH}" = "${MODEL_SELECTOR_DST_HASH}" ] && echo same || echo changed), verify $(installed_bundle_valid "${BUNDLE_INSTALL_MODEL_SELECTOR}" && echo ok || echo failed))"
    NEED_INSTALL=1
  fi
fi

if [ -f "${ALC_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${ALC_BUNDLE}" || true
  HAVE_BUNDLE=1
  ALC_HASH="$(manifest_hash "${ALC_BUNDLE}/manifest.json")"
  ALC_DST_HASH=""
  if [ -f "${ALC_STATE_FILE}" ]; then
    ALC_DST_HASH="$(cat "${ALC_STATE_FILE}" 2>/dev/null || true)"
  fi
  if ! module_present "${ALC_SENTINEL_BASE}" || [ "${ALC_HASH}" != "${ALC_DST_HASH}" ] || ! installed_bundle_valid "${BUNDLE_INSTALL_ALC}"; then
    echo "private bundles: alc needs install (sentinel $(module_present "${ALC_SENTINEL_BASE}" && echo ok || echo missing), hash $([ "${ALC_HASH}" = "${ALC_DST_HASH}" ] && echo same || echo changed), verify $(installed_bundle_valid "${BUNDLE_INSTALL_ALC}" && echo ok || echo failed))"
    NEED_INSTALL=1
  fi
fi

if [ -f "${COMMANDER_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${COMMANDER_BUNDLE}" || true
  HAVE_BUNDLE=1
  COMMANDER_HASH="$(manifest_hash "${COMMANDER_BUNDLE}/manifest.json")"
  COMMANDER_DST_HASH=""
  if [ -f "${COMMANDER_STATE_FILE}" ]; then
    COMMANDER_DST_HASH="$(cat "${COMMANDER_STATE_FILE}" 2>/dev/null || true)"
  fi
  if ! module_present "${COMMANDER_SENTINEL_BASE}" || [ "${COMMANDER_HASH}" != "${COMMANDER_DST_HASH}" ] || ! installed_bundle_valid "${BUNDLE_INSTALL_COMMANDER}"; then
    echo "private bundles: commander needs install (sentinel $(module_present "${COMMANDER_SENTINEL_BASE}" && echo ok || echo missing), hash $([ "${COMMANDER_HASH}" = "${COMMANDER_DST_HASH}" ] && echo same || echo changed), verify $(installed_bundle_valid "${BUNDLE_INSTALL_COMMANDER}" && echo ok || echo failed))"
    NEED_INSTALL=1
  fi
fi

if [ -f "${VEHICLE_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${VEHICLE_BUNDLE}" || true
  HAVE_BUNDLE=1
  VEHICLE_HASH="$(manifest_hash "${VEHICLE_BUNDLE}/manifest.json")"
  VEHICLE_DST_HASH=""
  if [ -f "${VEHICLE_STATE_FILE}" ]; then
    VEHICLE_DST_HASH="$(cat "${VEHICLE_STATE_FILE}" 2>/dev/null || true)"
  fi
  if ! module_present "${VEHICLE_SENTINEL_BASE}" || [ "${VEHICLE_HASH}" != "${VEHICLE_DST_HASH}" ] || ! installed_bundle_valid "${BUNDLE_INSTALL_VEHICLE}"; then
    echo "private bundles: vehicle needs install (sentinel $(module_present "${VEHICLE_SENTINEL_BASE}" && echo ok || echo missing), hash $([ "${VEHICLE_HASH}" = "${VEHICLE_DST_HASH}" ] && echo same || echo changed), verify $(installed_bundle_valid "${BUNDLE_INSTALL_VEHICLE}" && echo ok || echo failed))"
    NEED_INSTALL=1
  fi
fi

if [ -f "${UPDATER_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${UPDATER_BUNDLE}" || true
  HAVE_BUNDLE=1
  UPDATER_HASH="$(manifest_hash "${UPDATER_BUNDLE}/manifest.json")"
  UPDATER_DST_HASH=""
  if [ -f "${UPDATER_STATE_FILE}" ]; then
    UPDATER_DST_HASH="$(cat "${UPDATER_STATE_FILE}" 2>/dev/null || true)"
  fi
  if ! module_present "${UPDATER_SENTINEL_BASE}" || [ "${UPDATER_HASH}" != "${UPDATER_DST_HASH}" ] || ! installed_bundle_valid "${BUNDLE_INSTALL_UPDATER}"; then
    echo "private bundles: updater needs install (sentinel $(module_present "${UPDATER_SENTINEL_BASE}" && echo ok || echo missing), hash $([ "${UPDATER_HASH}" = "${UPDATER_DST_HASH}" ] && echo same || echo changed), verify $(installed_bundle_valid "${BUNDLE_INSTALL_UPDATER}" && echo ok || echo failed))"
    NEED_INSTALL=1
  fi
fi

if [ -f "${VALHALLA_RUNTIME_BUNDLE}/manifest.json" ]; then
  apply_manifest_modes "${VALHALLA_RUNTIME_BUNDLE}" || true
  HAVE_BUNDLE=1
  VALHALLA_RUNTIME_HASH="$(manifest_hash "${VALHALLA_RUNTIME_BUNDLE}/manifest.json")"
  VALHALLA_RUNTIME_DST_HASH=""
  if [ -f "${VALHALLA_RUNTIME_STATE_FILE}" ]; then
    VALHALLA_RUNTIME_DST_HASH="$(cat "${VALHALLA_RUNTIME_STATE_FILE}" 2>/dev/null || true)"
  fi
  if [ ! -x "${VALHALLA_RUNTIME_SENTINEL}" ] || [ "${VALHALLA_RUNTIME_HASH}" != "${VALHALLA_RUNTIME_DST_HASH}" ]; then
    echo "private bundles: valhalla runtime needs install"
    NEED_INSTALL=1
  fi
fi

if [ "${HAVE_BUNDLE}" -eq 0 ]; then
  exit 0
fi

if [ "${NEED_INSTALL}" -eq 0 ]; then
  ensure_runtime_access "${INSTALL_ROOT}"
  share_installed_bundles
  seed_hepha_ble_runtime || true
  write_stamp
  exit 0
fi

request_label_pass
TMP_ROOT="$(mktemp -d "${INSTALL_ROOT}.tmp.XXXXXXXX")"
trap 'rm -rf -- "${TMP_ROOT}"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "Installing bundled private artifacts..."
mkdir -p "${TMP_ROOT}/bundles"

if [ -d "${INSTALL_ROOT}" ]; then
  shopt -s dotglob nullglob
  for installed_entry in "${INSTALL_ROOT}"/*; do
    case "${installed_entry##*/}" in
      .iqpilot.tmp.*) continue ;;
    esac
    copy_without_labels -al "${installed_entry}" "${TMP_ROOT}/" 2>/dev/null || copy_without_labels -a "${installed_entry}" "${TMP_ROOT}/"
  done
  shopt -u dotglob nullglob
fi

ensure_runtime_access "${TMP_ROOT}"

stage_bundle() {
  local source_root="$1" name="${1##*/}"
  if [ -f "${source_root}/manifest.json" ]; then
    python3 "${VERIFY_SCRIPT}" "${source_root}"
    rm -rf "${TMP_ROOT}/bundles/${name}"
    mkdir -p "${TMP_ROOT}/bundles/${name}"
    link_tree "${source_root}" "${TMP_ROOT}/bundles/${name}"
    apply_manifest_modes "${TMP_ROOT}/bundles/${name}"
  fi
}

stage_bundle "${NAVD_BUNDLE}"
stage_bundle "${HEPHA_BUNDLE}"
stage_bundle "${MODEL_SELECTOR_BUNDLE}"
stage_bundle "${ALC_BUNDLE}"
stage_bundle "${COMMANDER_BUNDLE}"
stage_bundle "${VEHICLE_BUNDLE}"
stage_bundle "${UPDATER_BUNDLE}"
stage_bundle "${VALHALLA_RUNTIME_BUNDLE}"

if [ -d "${INSTALL_ROOT}" ]; then
  rm -rf "${INSTALL_ROOT}.bak"
  mv "${INSTALL_ROOT}" "${INSTALL_ROOT}.bak"
fi

mv "${TMP_ROOT}" "${INSTALL_ROOT}"

if [ -d "${INSTALL_ROOT}.bak" ]; then
  rm -rf "${INSTALL_ROOT}.bak"
fi

if [ -n "${NAVD_HASH}" ]; then
  printf '%s\n' "${NAVD_HASH}" > "${NAVD_STATE_FILE}"
fi
if [ -n "${HEPHA_HASH}" ]; then
  printf '%s\n' "${HEPHA_HASH}" > "${HEPHA_STATE_FILE}"
fi
if [ -n "${MODEL_SELECTOR_HASH}" ]; then
  printf '%s\n' "${MODEL_SELECTOR_HASH}" > "${MODEL_SELECTOR_STATE_FILE}"
fi
if [ -n "${ALC_HASH}" ]; then
  printf '%s\n' "${ALC_HASH}" > "${ALC_STATE_FILE}"
fi
if [ -n "${COMMANDER_HASH}" ]; then
  printf '%s\n' "${COMMANDER_HASH}" > "${COMMANDER_STATE_FILE}"
fi
if [ -n "${VEHICLE_HASH}" ]; then
  printf '%s\n' "${VEHICLE_HASH}" > "${VEHICLE_STATE_FILE}"
fi
if [ -n "${UPDATER_HASH}" ]; then
  printf '%s\n' "${UPDATER_HASH}" > "${UPDATER_STATE_FILE}"
fi
if [ -n "${VALHALLA_RUNTIME_HASH}" ]; then
  printf '%s\n' "${VALHALLA_RUNTIME_HASH}" > "${VALHALLA_RUNTIME_STATE_FILE}"
fi

share_installed_bundles
seed_hepha_ble_runtime || true
write_stamp

echo "Private artifacts installed."
