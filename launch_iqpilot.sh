#!/usr/bin/env bash
# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms

export OMP_NUM_THREADS=1
export MKL_NUM_THREADS=1
export NUMEXPR_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1

export MSM_PRIORITY=0

export MEOW_BG_SPLIT=4
export MEOW_BG_EVERY=1

if [ -z "$AGNOS_VERSION" ]; then
  export AGNOS_VERSION="IQ.OS 5.1.3"
fi

if [ -z "$AGNOS_COMPAT_VERSIONS" ]; then
  export AGNOS_COMPAT_VERSIONS=""
fi

export IQOS_REQUIRED_CAPABILITIES="iqheph_t iqble_t iqreason_t iqegpu_t iqdrive_t iqengage"

export STAGING_ROOT="/data/safe_staging"

FAST_RESTART=off
FAST_RESTART_ON_FILE=/data/iqos_kexec_on

# IQ.OS, updated and the publisher source this file for AGNOS_VERSION; sourcing must stop here with no side effects.
[[ "${BASH_SOURCE[0]}" != "$0" ]] && return 0

prune_stale_bundle_files() {
  local checkout="$1"
  [ -d "$checkout/artifacts" ] || return 0
  local prune=/usr/libexec/iqpilot/iqpilot_bundle_prune
  [ -d /usr/libexec/iqpilot ] || prune="$checkout/iqpilot/system/proprietary_runtime/iqpilot_bundle_prune"
  if [ ! -x "$prune" ]; then
    echo "iqpilot: bundle pruner missing; stale bundle files and tamper reports are skipped" >&2
    logger -t iqpilot "bundle pruner missing; stale bundle files and tamper reports are skipped" 2>/dev/null || true
    return 0
  fi
  local run=()
  [ "$(id -u)" = 0 ] && run=(setpriv --reuid=iq --regid=iq --init-groups)
  (cd "$checkout" && timeout 90 "${run[@]}" flock -w 60 /tmp/iqpilot_bundle_prune.lock "$prune" "$checkout") || true
}

if [ "${1:-}" = --early-ui ]; then
  DIR="${0%/*}"

  EARLY_VENV_SITE=""
  if [ -f "$DIR/prebuilt" ] && [ ! -e "$DIR/.venv" ] && [ -s "$DIR/.iqpilot-package-runtime-ok" ]; then
    :
  else
    for _s in "$DIR"/.venv/lib/python3*/site-packages; do
      [ -d "$_s" ] && EARLY_VENV_SITE="$_s"
    done
    [ -n "$EARLY_VENV_SITE" ] || exit 0
    [ "$(cat "$DIR/.iqpilot-boot-fast" 2>/dev/null)" = 1 ] || exit 0
  fi
  [ -d /usr/libexec/iqpilot/python ] || exit 0
  [ -L /data/openpilot ] || exit 0
  [ -f /data/continue.sh ] || exit 0
  [ -e /data/__system_reset__ ] && exit 0
  [ -f "$DIR/.overlay_init" ] && [ -f /data/safe_staging/finalized/.overlay_consistent ] && exit 0
  for count_file in /sys/class/input/input*/device/touch_count; do
    [ -r "$count_file" ] || continue
    read -r touches < "$count_file"
    [ "${touches:-0}" -gt 4 ] && exit 0
    break
  done

  read -r _t _ < /proc/uptime
  echo "$_t early ui: start" >> /run/boot-phases

  prune_stale_bundle_files "$DIR"

  if [ -x /usr/iq/iq-splash ] && [ -f /usr/iq/splash.rgba ] && [ -S /tmp/drmfd-low.sock ]; then
    /usr/iq/iq-splash /usr/iq/splash.rgba /tmp/drmfd-low.sock 0 0 >/dev/null 2>&1 &
  fi

  . "$DIR/iqpilot/system/board_detect.sh"
  set_lite_hw >/dev/null
  [ -e "$IQ_LITE_TMP_FILE" ] && chown iq:iq "$IQ_LITE_TMP_FILE" 2>/dev/null

  export HOME=/home/iq USER=iq LOGNAME=iq
  export PATH="/usr/local/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
  export LANG="${LANG:-C.UTF-8}"
  export MESA_SHADER_CACHE_DIR=/data/.cache/mesa_shader_cache
  export RUSTICL_ENABLE=msm
  export XDG_RUNTIME_DIR=/var/tmp/weston
  export IQPILOT_PROPRIETARY_ROOT=/data/.iqpilot/bundles IQPILOT_PROPRIETARY_STRICT=1 IQPILOT_SOURCE_ROOT="$DIR/iqpilot" PYTHONSAFEPATH=1
  export PYTHONPATH="/usr/libexec/iqpilot/python:$DIR/artifacts/package_runtime:${EARLY_VENV_SITE:+$EARLY_VENV_SITE:}:$DIR"
  export PWD="$DIR/iqpilot/system/manager"
  cd "$PWD" || exit 0

  ulimit -r 100 2>/dev/null
  ulimit -e 30 2>/dev/null
  ulimit -l unlimited 2>/dev/null
  if [ "$(id -u)" = 0 ]; then
    exec taskset -c 4,5 chrt -f 53 setpriv --reuid=iq --regid=iq --init-groups \
      /usr/local/venv/bin/python3 -m iqpilot.system.manager.early_ui
  fi
  exec taskset -c 4,5 chrt -f 53 /usr/local/venv/bin/python3 -m iqpilot.system.manager.early_ui
  exit 0
fi

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null && pwd )"

export HOME="${HOME:-$([ -d /home/iq ] && echo /home/iq || echo /home/comma)}"
export IQPILOT_PROPRIETARY_ROOT="${IQPILOT_PROPRIETARY_ROOT:-$DIR/artifacts}"
source "$DIR/iqpilot/system/board_detect.sh"
export PATH="/usr/local/venv/bin:$PATH"

IQOS_VOID=0
if grep -q '^ID="\?void"\?$' /etc/os-release 2>/dev/null; then
  IQOS_VOID=1
fi

function agnos_version_allowed {
  local current_version="${1#IQ.OS }"
  local expected_version="${2#IQ.OS }"
  local compat_version

  if [ "$current_version" = "$expected_version" ] || [[ "$current_version" = "$expected_version"-* ]]; then
    return 0
  fi

  IFS=',' read -r -a compat_versions <<< "${AGNOS_COMPAT_VERSIONS:-}"
  for compat_version in "${compat_versions[@]}"; do
    compat_version="${compat_version#"${compat_version%%[![:space:]]*}"}"
    compat_version="${compat_version%"${compat_version##*[![:space:]]}"}"
    compat_version="${compat_version#IQ.OS }"
    if [ -n "$compat_version" ] && [ "$current_version" = "$compat_version" ]; then
      return 0
    fi
  done

  return 1
}

IQOS_CAPABILITIES_FILE=/usr/share/iqos/image-capabilities
IQOS_PARAMS=/data/params/d
IQOS_OFFROAD_NOTE=/data/iqos_pair_offroad
IQOS_UNPAIRED_BLOCK=camerad,iqhecated,card,talosd,plannerd,radard,iqlocd,iqlocalizerd,iqmodeld,modeld_selector,maciqmodeld,iqegpumodeld,egpu_prefetch,dmonitoringmodeld,dmonitoringd,joystickd,maneuversd,lateral_maneuversd,iqreasond,iqlfgd,iqvd

function iqos_missing_capabilities {
  local name missing=""
  for name in $IQOS_REQUIRED_CAPABILITIES; do
    grep -qsxF -- "$name" "$IQOS_CAPABILITIES_FILE" || missing="$missing $name"
  done
  printf '%s' "${missing# }"
}

function iqos_stop_early_driving {
  local name pid
  pkill -f '/system/manager/native/early_onroad$' 2>/dev/null
  for name in iqhecated iqmodeld camerad; do
    pid=
    read -r pid _ 2>/dev/null < "/tmp/iqpilot_${name}_early.pid"
    [ -n "$pid" ] && early_lock_held "/tmp/iqpilot_${name}_early.lock" && kill "$pid" 2>/dev/null
  done
}

function iqos_write_param {
  printf '%s' "$2" > "$IQOS_PARAMS/.tmp_pair_$1" 2>/dev/null && mv -f "$IQOS_PARAMS/.tmp_pair_$1" "$IQOS_PARAMS/$1"
}

function iqos_hold_offroad {
  [ "$(cat "$IQOS_PARAMS/Konn3ktAllowOffroadExternalCanTx" 2>/dev/null)" = 1 ] && return 0
  [ "$(cat "$IQOS_PARAMS/IQAlwaysOffroad" 2>/dev/null)" = 1 ] && return 0
  [ -n "${IQOS_OWNER_OFFROAD:-}" ] || : 2>/dev/null > "$IQOS_OFFROAD_NOTE"
  iqos_write_param IQAlwaysOffroad 1
}

function iqos_release_offroad {
  [ -f "$IQOS_OFFROAD_NOTE" ] || return 0
  rm -f "$IQOS_PARAMS/IQAlwaysOffroad" "$IQOS_OFFROAD_NOTE"
}

function iqos_pair_gate {
  local alert
  export IQOS_MISSING_CAPABILITIES=
  [ "$IQOS_VOID" = 1 ] || return 0
  IQOS_MISSING_CAPABILITIES="$(iqos_missing_capabilities)"
  [ -n "$IQOS_MISSING_CAPABILITIES" ] || { iqos_release_offroad; return 0; }
  IQOS_OWNER_OFFROAD=
  [ ! -f "$IQOS_OFFROAD_NOTE" ] && [ "$(cat "$IQOS_PARAMS/IQAlwaysOffroad" 2>/dev/null)" = 1 ] && IQOS_OWNER_OFFROAD=1
  export BLOCK="${BLOCK:+$BLOCK,}$IQOS_UNPAIRED_BLOCK"
  iqos_stop_early_driving
  printf -v alert '{"text": "Driving assistance is off: the system update this IQ.Pilot needs is missing (IQ.OS lacks %%1). Keep the device online, it installs the update and restarts on its own. If this message stays, contact IQ.Pilot support.", "severity": 1, "extra": "%s"}' "$IQOS_MISSING_CAPABILITIES"
  iqos_write_param Offroad_OsServiceSkipped "$alert"
  ( while :; do iqos_hold_offroad; sleep 2; done ) > /dev/null 2>&1 &
  boot_phase "IQ.OS lacks $IQOS_MISSING_CAPABILITIES, driving processes stay off until the system update is installed"
  echo "launch_iqpilot: IQ.OS lacks $IQOS_MISSING_CAPABILITIES, driving processes stay off" >&2
  logger -p user.err -t iqpilot "IQ.OS lacks $IQOS_MISSING_CAPABILITIES, driving processes stay off" 2>/dev/null || true
}

function install_iq_command() {
  local rc_file="$HOME/.bashrc"

  [ -w "$HOME" ] || return 0
  touch "$rc_file" 2>/dev/null || return 0
  local rc_temp="${rc_file}.iq-tmp.$$"
  awk '/^# >>> iq command/{skip=1} /^# <<< iq command/{skip=0; next} skip{next}
       !/^alias op=.*tools\/op\.sh/ && !/^alias iq=.*tools\/iq\.sh/' "$rc_file" > "$rc_temp" || return 0
  mv "$rc_temp" "$rc_file" || return 0
  cat >> "$rc_file" <<'IQFN'
# >>> iq command (auto-managed, do not edit) >>>
unalias iq op 2>/dev/null
iq() {
  local d="$PWD"
  while [ "$d" != "/" ]; do
    if [ -x "$d/iqpilot/tools/iq.sh" ] && { [ -f "$d/launch_iqpilot.sh" ] || [ -f "$d/launch_openpilot.sh" ]; }; then
      "$d/iqpilot/tools/iq.sh" "$@"; return
    fi
    d="$(dirname "$d")"
  done
  for d in /data/iqpilot /data/openpilot; do
    if [ -x "$d/iqpilot/tools/iq.sh" ] && { [ -f "$d/launch_iqpilot.sh" ] || [ -f "$d/launch_openpilot.sh" ]; }; then
      "$d/iqpilot/tools/iq.sh" "$@"; return
    fi
  done
  echo "iq: no IQ.Pilot checkout found (searched up from $PWD, then /data/iqpilot, /data/openpilot)" >&2
  return 1
}
# <<< iq command (auto-managed) <<<
IQFN
}

function iqos_refusal_key {
  local checkout name
  {
    printf 'version=%s\nwant=%s\ncompat=%s\nrequester=%s\n' "$1" "$AGNOS_VERSION" "${AGNOS_COMPAT_VERSIONS:-}" "$(realpath "$DIR" 2>/dev/null)"
    printf 'boot=%s\n' "$(grep -o 'androidboot.slot_suffix=[^ ]*' "${IQOS_CMDLINE:-/proc/cmdline}" 2>/dev/null)"
    sha256sum "$2" 2>/dev/null || echo "manifest=missing"
    for checkout in "${IQOS_SLOT_DATA_ROOT:-/data}"/iqpilot_a "${IQOS_SLOT_DATA_ROOT:-/data}"/iqpilot_b "$DIR"; do
      printf 'checkout=%s\n' "$(realpath "$checkout" 2>/dev/null)"
      for name in launch_env.sh launch_iqpilot.sh; do
        sha256sum "$checkout/$name" 2>/dev/null || echo "$name=missing"
      done
    done
  } | sha256sum | cut -d' ' -f1
}

function iqos_init {
  if ! boot_prepared; then
    ip link show lo 2>/dev/null | grep -q "<LOOPBACK,UP" || sudo -n ip link set up dev lo 2>/dev/null || true
    [ "$(cat /proc/sys/vm/dirty_expire_centisecs 2>/dev/null)" = 200 ] || sudo -n sysctl -q -p /etc/sysctl.conf 2>/dev/null || true

    for heap in /dev/dma_heap/system /dev/dma_heap/default_cma_region; do
      [ -e "$heap" ] || continue
      sudo -n chgrp gpu "$heap" 2>/dev/null || true
      sudo -n chmod 660 "$heap" 2>/dev/null || true
    done
  fi

  CURRENT_IQOS_VERSION=$(< /VERSION)
  if ! agnos_version_allowed "$CURRENT_IQOS_VERSION" "$AGNOS_VERSION" || [ -n "${IQOS_MISSING_CAPABILITIES:-}" ]; then
    IQOS_PY="$DIR/iqpilot/system/hardware/tici/iqos.py"
    MANIFEST="$DIR/iqpilot/system/hardware/tici/iqos.json"
    # a prebuilt checkout ships no .venv; the image's venv is what its manager runs on too
    IQOS_PYTHON="${MANAGER_PYTHON:-$DIR/.venv/bin/python3}"
    [ -x "$IQOS_PYTHON" ] || IQOS_PYTHON=/usr/local/venv/bin/python3
    IQOS_UPDATE_PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"
    [ -d "$DIR/artifacts/package_runtime" ] && IQOS_UPDATE_PYTHONPATH="$DIR/artifacts/package_runtime:$IQOS_UPDATE_PYTHONPATH"
    IQOS_REFUSED_FILE="${IQOS_REFUSED_FILE:-/data/iqos_update_refused}"
    IQOS_REFUSAL_KEY="$(iqos_refusal_key "$CURRENT_IQOS_VERSION" "$MANIFEST")"
    if [ -n "$IQOS_REFUSAL_KEY" ] && [ "$(cat "$IQOS_REFUSED_FILE" 2>/dev/null)" = "$IQOS_REFUSAL_KEY" ]; then
      boot_phase "iqos update: $CURRENT_IQOS_VERSION -> $AGNOS_VERSION already refused for this slot pairing, skipped"
      return 0
    fi
    boot_phase "iqos update: $CURRENT_IQOS_VERSION -> $AGNOS_VERSION"
    PYTHONPATH="$IQOS_UPDATE_PYTHONPATH" timeout 120 "$IQOS_PYTHON" "$IQOS_PY" --swap --no-flash "$MANIFEST" 2>&1 | tee -a /data/iqos_update.log
    IQOS_RC=${PIPESTATUS[0]}
    if [ "$IQOS_RC" = 0 ]; then
      boot_phase "iqos update: flashed and switched, rebooting"
      sync
      sudo -n reboot
      sleep 30
    fi
    if [ "$IQOS_RC" = 3 ] || [ "$IQOS_RC" = 124 ]; then
      boot_phase "iqos update deferred to the background flash"
      (
        sleep 30
        PYTHONPATH="$IQOS_UPDATE_PYTHONPATH" "$IQOS_PYTHON" "$IQOS_PY" --swap --time-wait 3600 --offroad-only "$MANIFEST" >> /data/iqos_update.log 2>&1 && {
          echo "$(date -u +%FT%TZ) deferred update flashed and switched, rebooting while offroad" >> /data/iqos_update.log
          sync
          sudo -n reboot
        }
      ) &
    elif [ "$IQOS_RC" = 5 ]; then
      boot_phase "iqos update refused by the slot pairing check, staying on $CURRENT_IQOS_VERSION"
      [ -n "$IQOS_REFUSAL_KEY" ] && printf '%s\n' "$IQOS_REFUSAL_KEY" > "$IQOS_REFUSED_FILE.tmp" && mv -f "$IQOS_REFUSED_FILE.tmp" "$IQOS_REFUSED_FILE"
    else
      boot_phase "iqos update failed, staying on $CURRENT_IQOS_VERSION"
    fi
  fi
}

function write_daemon_env {
  if [ -x /usr/libexec/iqos/iq-daemon-env ]; then
    printf '%s\n' "$1" | sudo -n /usr/libexec/iqos/iq-daemon-env >/dev/null 2>&1 || true
  else
    printf '%s\n' "$1" | sudo -n tee /run/iqpilot_daemon.env >/dev/null 2>&1 || true
  fi
}

function agnos_init {
  if [ ! -f /run/iqpilot-boot-prepare.done ]; then
    sudo -n rm -f /data/etc/NetworkManager/system-connections/*.nmmeta 2>/dev/null || true

    sudo -n abctl --set_success 2>/dev/null || true

    sudo -n chgrp gpu /dev/adsprpc-smd /dev/ion /dev/kgsl-3d0 2>/dev/null || true
    sudo -n chmod 660 /dev/adsprpc-smd /dev/ion /dev/kgsl-3d0 2>/dev/null || true

    if [ "$(readlink /etc/alternatives/iptables)" != "/usr/sbin/iptables-legacy" ]; then
      sudo -n mount -o remount,rw / 2>/dev/null || true
      sudo -n ln -sf /usr/sbin/iptables-legacy /etc/alternatives/iptables 2>/dev/null || true
      sudo -n ln -sf /usr/sbin/iptables-legacy-restore /etc/alternatives/iptables-restore 2>/dev/null || true
      sudo -n ln -sf /usr/sbin/iptables-legacy-save /etc/alternatives/iptables-save 2>/dev/null || true
      sudo -n mount -o remount,ro / 2>/dev/null || true
    fi
  fi

  CURRENT_AGNOS_VERSION=$(< /VERSION)
  if ! agnos_version_allowed "$CURRENT_AGNOS_VERSION" "$AGNOS_VERSION"; then
    AGNOS_PY="$DIR/iqpilot/system/hardware/tici/agnos.py"
    MANIFEST="$DIR/iqpilot/system/hardware/tici/agnos.json"
    if [ -f /sys/firmware/devicetree/base/model ]; then
      DEVICE_MODEL="$(tr -d '\0' </sys/firmware/devicetree/base/model)"
      case "$DEVICE_MODEL" in
        *"tici"*|*"C3"*)
          MANIFEST="$DIR/iqpilot/system/hardware/tici/agnos_tici_15_1.json"
          ;;
      esac
    fi
    if $AGNOS_PY --verify $MANIFEST; then
      sudo -n reboot
    fi
    if systemctl is-active --quiet weston-ready; then
      if $AGNOS_PY --swap $MANIFEST; then
        sudo -n reboot
      fi
    fi
    $DIR/iqpilot/system/hardware/tici/updater $AGNOS_PY $MANIFEST
  fi
}

IQOS5_MARKER=/data/iqos5_fallback.marker
IQOS5_SWITCHES=/data/iqos5_switches
IQOS5_SWITCH_LIMIT=2
IQOS5_UNPLUG="This device does not restart by itself. Unplug it and plug it in again."

iqos5_field() {
  sed -n "s/^$2=//p" "$1" 2>/dev/null | head -n 1
}

iqos5_request() {
  local moves
  moves="$(timeout 20 git -C "$DIR" rev-parse --absolute-git-dir 2>/dev/null)/logs/HEAD"
  { tail -n 1 "$moves" 2>/dev/null | grep . || ls -di "$DIR"; } | git hash-object --stdin
}

iqos5_switches_made() {
  local count
  count="$(iqos5_field "$IQOS5_SWITCHES" count)"
  if [ "$(iqos5_field "$IQOS5_SWITCHES" system)" = "$IQOS5_SYSTEM" ] && [ "$(iqos5_field "$IQOS5_SWITCHES" request)" = "$IQOS5_REQUEST" ] \
     && [[ "$count" =~ ^[0-9]+$ ]]; then
    echo "$count"
  else
    echo 0
  fi
}

iqos5_prepare_count() {
  printf 'system=%s\nrequest=%s\ncount=%s\n' "$IQOS5_SYSTEM" "$IQOS5_REQUEST" "$(($(iqos5_switches_made) + 1))" > "$IQOS5_SWITCHES.next" && sync && return 0
  rm -f "$IQOS5_SWITCHES.next"
  echo "$(date -u +%FT%TZ) the switch to $AGNOS_VERSION cannot be counted" >> /data/iqos_update.log
}

iqos5_count_switch() {
  mv -f "$IQOS5_SWITCHES.next" "$IQOS5_SWITCHES" 2>> /data/iqos_update.log
  sync
}

iqos5_slot_is_proven() {
  local slot running
  slot="$(sed -n 's/.*androidboot\.slot_suffix=\(_[ab]\).*/\1/p' /proc/cmdline 2>/dev/null)"
  running="$(IQ_RUNNING_REPO="$DIR" /usr/libexec/iqos/iq-running-identity 2>/dev/null)"
  [ -n "$slot" ] && [ -n "$running" ] && [ "$(cat "/data/iqos/proven_slot$slot" 2>/dev/null)" = "$running" ]
}

iqos5_move_is_held() {
  local branch
  [ -f "$IQOS5_MARKER" ] || return 1
  branch="$(iqos5_field "$IQOS5_MARKER" branch)"
  [ -n "$branch" ] && [ "$(iqos5_field "$IQOS5_MARKER" request)" != "$IQOS5_REQUEST" ] || return 0
  if [ "$branch" = "$(timeout 20 git -C "$DIR" symbolic-ref --short HEAD 2>/dev/null)" ] \
     && [ "$(iqos5_field "$IQOS5_MARKER" system)" = "$IQOS5_SYSTEM" ]; then
    return 0
  fi
  echo "$(date -u +%FT%TZ) $AGNOS_VERSION was requested again after a failed move, trying again" >> /data/iqos_update.log
  rm -f "$IQOS5_MARKER"
  return 1
}

iqos5_previous_checkout() {
  local head commit version
  head="$(timeout 20 git -C "$DIR" rev-parse HEAD 2>/dev/null)"
  while read -r commit; do
    [ "$commit" = "$head" ] && continue
    version="$({ timeout 20 git -C "$DIR" show "$commit:./launch_env.sh" 2>/dev/null \
      || timeout 20 git -C "$DIR" show "$commit:./launch_iqpilot.sh" 2>/dev/null; } \
      | sed -nE "s/^[[:space:]]*(export[[:space:]]+)?AGNOS_VERSION=(\"([^\"]*)\"|'([^']*)'|([[:alnum:]_.+-]+))([[:space:];].*)?$/\\3\\4\\5/p" \
      | head -n 1)"
    [ -n "$version" ] || continue
    [[ "$version" == "IQ.OS 5."* ]] && continue
    echo "$commit"
    return 0
  done < <(timeout 30 git -C "$DIR" rev-list -g -n 200 HEAD 2>/dev/null)
  return 1
}

iqos5_previous_branch() {
  local branch
  branch="$(timeout 20 git -C "$DIR" reflog -n 200 --format=%gs HEAD 2>/dev/null \
    | sed -n 's/^checkout: moving from \([^ ]*\) to .*/\1/p' | grep -Ev '^[0-9a-f]{40}$|^alpha' | head -n 1)"
  if [ -z "$branch" ] || ! timeout 10 git check-ref-format --branch "$branch" > /dev/null 2>&1; then
    branch=release
  fi
  echo "$branch"
}

iqos5_keep_failure_log() {
  local stamp swaglog saved
  stamp="$1"
  saved="/data/iq_dev/iqos5_failed_$stamp.log"
  mkdir -p /data/iq_dev 2>/dev/null || return 0
  swaglog="$(ls -t /data/log/swaglog* 2>/dev/null | head -n 1)"
  {
    cat /data/iqos_update.log 2>/dev/null
    echo "--- swaglog tail (${swaglog:-none}) ---"
    [ -n "$swaglog" ] && tail -n 300 "$swaglog" 2>/dev/null
  } > "$saved" 2>/dev/null
  ls -t /data/iq_dev/iqos5_failed_*.log 2>/dev/null | tail -n +6 | while read -r old; do rm -f "$old"; done
  echo "$saved"
}

AGNOS_PYTHON=/usr/local/venv/bin/python3
AGNOS_PYTHON_PROBLEM=

iqos_resume_ready() {
  [ "$("${IQOS_USER[@]}" env PYTHONPATH="$IQOS_PYTHONPATH" timeout -k 5 60 "$1" "$IQOS_RESUME" --check 2>> /data/iqos_update.log)" = ready ]
}

# AGNOS before 11 has no venv, its Python 3.11 lives in pyenv
agnos_python_find() {
  local candidate found=
  [ -e "$AGNOS_PYTHON" ] && return 0
  for candidate in /usr/local/pyenv/versions/*/bin/python3; do
    [ -x "$candidate" ] || continue
    found="${found:-$candidate}"
    if iqos_resume_ready "$candidate" || "${IQOS_USER[@]}" env PYTHONPATH="$IQOS_PYTHONPATH" timeout -k 5 60 "$candidate" "$IQOS_PUBLISHED" --help > /dev/null 2>> /data/iqos_update.log; then
      AGNOS_PYTHON="$candidate"
      echo "$(date -u +%FT%TZ) this AGNOS has no venv, using $AGNOS_PYTHON" >> /data/iqos_update.log
      return 0
    fi
  done
  AGNOS_PYTHON="${found:-$AGNOS_PYTHON}"
  AGNOS_PYTHON_PROBLEM="no Python on $(< /VERSION) can run the IQ.OS download"
  echo "$(date -u +%FT%TZ) $AGNOS_PYTHON_PROBLEM" >> /data/iqos_update.log
}

from_1_0() {
  timeout 60 "$AGNOS_PYTHON" -I "$DIR/iqpilot/system/hardware/tici/from_1_0.py" "$1" "$DIR"
}

# timeout cannot end a hung sudo because that runs as root, so nothing here waits for it
iqos5_limited() {
  local limit="$1" pid tick
  shift
  "$@" &
  pid=$!
  for ((tick = 0; tick < limit; tick++)); do
    jobs -pr | grep -qx "$pid" || { wait "$pid"; return; }
    sleep 1
  done
  return 124
}

# fails only when every restart was refused, otherwise one may still come
iqos5_restart() {
  local how status pending=
  for how in "reboot" "reboot" "reboot -f"; do
    iqos5_limited 60 sync
    iqos5_limited 30 sudo -n $how >> /data/iqos_update.log 2>&1
    status=$?
    [ "$status" != 0 ] || sleep 120
    [ "$status" != 0 ] && [ "$status" != 124 ] || pending=1
    echo "$(date -u +%FT%TZ) the device is still running after: $how (status $status)" >> /data/iqos_update.log
  done
  [ -n "$pending" ]
}

iqos5_contact() {
  timeout -k 5 120 "${IQOS_USER[@]}" env PYTHONPATH="$IQOS_PYTHONPATH" "$AGNOS_PYTHON" "$IQOS_PUBLISHED" --check-auth "$IQOS_MANIFEST" > /data/iqos_contact.log 2>&1
}

# the sudo of 4.9.9.9 runs only the stock abctl, iqos.py chooses in the same way
iqos5_keep_running_slot() {
  local slot answer status try tool=("$AGNOS_PYTHON" "$DIR/iqpilot/system/hardware/tici/abctl.py")
  slot="$(sed -n 's/.*androidboot\.slot_suffix=_\([ab]\).*/\1/p' /proc/cmdline 2>/dev/null)"
  answer="$(mktemp /tmp/iqos5_slot.XXXXXX 2>/dev/null)" && [ -n "$slot" ] || return 1
  # iqos.py starts the slot tool in its own session, so a hung one outlives it and could still switch later
  pgrep -f -- "abctl.* --set_active" >> /data/iqos_update.log
  [ $? = 1 ] || return 1
  if [ -f /usr/sbin/abctl ] && ! iqos5_limited 30 sudo -n "${tool[@]}" --boot_slot > /dev/null 2>&1; then
    tool=(/usr/sbin/abctl)
  fi
  # a real 3X refuses the first call now and then and takes the next one
  for try in 1 2 3 4 5 6; do
    [ "$try" = 1 ] || sleep 4
    iqos5_limited 60 sudo -n "${tool[@]}" --set_active "$([ "$slot" = a ] && echo 0 || echo 1)" > "$answer" 2>&1
    status=$?
    cat "$answer" >> /data/iqos_update.log
    [ "$status" != 124 ] || return 1
    if [ "$status" = 0 ] && grep -q "lun as boot lun" "$answer" && ! grep -q "No such file or directory" "$answer"; then
      # an active slot has only a few starts until it is marked successful
      iqos5_limited 30 sudo -n "${tool[@]}" --set_success >> /data/iqos_update.log 2>&1 \
        || echo "$(date -u +%FT%TZ) slot $slot could not be marked successful" >> /data/iqos_update.log
      return 0
    fi
  done
  return 1
}

iqos5_flash_log() {
  tail -c "+$((IQOS5_LOG_BEFORE + 1))" /data/iqos_update.log
}

iqos5_flash() {
  local flash lines problem= switching= status tick
  IQOS5_LOG_BEFORE="$(wc -c < /data/iqos_update.log)"
  setsid "${FLASH[@]}" >> /data/iqos_update.log 2>&1 &
  flash=$!
  while kill -0 "$flash" 2>/dev/null; do
    sleep 2
    # iqos.py prints both once the last byte is written; change its messages and this pattern together
    lines="$(iqos5_flash_log | grep -aoE 'Swapping to slot|Swap failed')"
    [[ "$lines" == *Swapping* ]] || continue
    switching="${switching:-$SECONDS}"
    [ "$(grep -c failed <<< "$lines")" -lt 6 ] || problem="the slot tool refused the switch 6 times"
    [ $((SECONDS - switching)) -lt 1200 ] || problem="the switch did not end within 20 minutes"
    [ -n "$problem" ] || continue
    echo "$(date -u +%FT%TZ) $problem, ending this attempt" >> /data/iqos_update.log
    kill -TERM -- "-$flash" 2>/dev/null
    for tick in {1..60}; do
      kill -0 "$flash" 2>/dev/null || break
      sleep 1
    done
    kill -KILL -- "-$flash" 2>/dev/null
    break
  done
  wait "$flash"
  status=$?
  if iqos5_flash_log | grep -aq 'Swapping to slot'; then
    IQOS5_SWITCH_TRIED=1
  fi
  [ -n "$problem" ] || return "$status"
  IQOS5_SWITCH_STUCK=1
  return 143
}

iqos5_fall_back() {
  local stamp target previous saved count current screen
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  previous="$(iqos5_previous_checkout)" || { echo "$stamp no earlier non-IQ.OS-5 checkout in the reflog, cannot fall back" >> /data/iqos_update.log; return 1; }
  if [ -n "$IQOS5_SWITCH_TRIED" ] && ! iqos5_keep_running_slot; then
    IQOS5_SLOT_UNKNOWN=1
    echo "$stamp it is not known which slot starts next, so nothing else is changed" >> /data/iqos_update.log
    return 1
  fi
  target="$(iqos5_previous_branch)"
  saved="$(iqos5_keep_failure_log "$stamp")"
  current="$(timeout 20 git -C "$DIR" rev-parse HEAD 2>/dev/null)"
  count="$(sed -n 's/^count=//p' "$IQOS5_MARKER" 2>/dev/null | head -n 1)"
  count=$(( ${count:-0} + 1 ))
  printf 'count=%s\ntime=%s\nlog=%s\nfrom=%s\nto=%s\nbranch=%s\nsystem=%s\nrequest=%s\n' "$count" "$stamp" "$saved" "$current" "$previous" "$target" "$IQOS5_SYSTEM" "$IQOS5_REQUEST" > "$IQOS5_MARKER.tmp" \
    && mv -f "$IQOS5_MARKER.tmp" "$IQOS5_MARKER" || return 1
  echo "$stamp falling back to $previous on $target (log kept at $saved)" >> /data/iqos_update.log
  from_1_0 restore-bundles >> /data/iqos_update.log 2>&1
  screen="$(mktemp /tmp/iqos5_going_back.XXXXXX 2>/dev/null)" && cat "$DIR/iqpilot/system/hardware/tici/iqos_update_error.py" > "$screen" && chmod 644 "$screen" && IQOS_ERROR_SCREEN="$screen"
  timeout 120 git -C "$DIR" checkout --force -B "$target" "$previous" >> /data/iqos_update.log 2>&1 || return 1
  if [ -d /data/params/d ]; then
    printf '%s' "$target" > /data/params/d/UpdaterTargetBranch.tmp && mv -f /data/params/d/UpdaterTargetBranch.tmp /data/params/d/UpdaterTargetBranch
  fi
  rm -rf /data/iqos_image_parts
  sync
  if [ -n "$IQOS5_NOT_STARTING" ] && [ -s "$screen" ]; then
    IQOS_QPA=eglfs
    systemctl is-active --quiet weston-ready && IQOS_QPA=wayland
    timeout -k 5 60 "${IQOS_USER[@]}" env QT_QPA_PLATFORM="$IQOS_QPA" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}" \
      "$AGNOS_PYTHON" -I "$screen" "$AGNOS_VERSION" going-back >> /data/iqos_update.log 2>&1
  fi
  if iqos5_restart || [ ! -f /data/continue.sh ]; then
    IQOS5_RESTART_MISSING=1
    IQOS5_NOT_STARTING=
    return 1
  fi
  echo "$(date -u +%FT%TZ) starting $previous without a restart" >> /data/iqos_update.log
  exec env -u AGNOS_VERSION -u AGNOS_COMPAT_VERSIONS -u IQOS_REQUIRED_CAPABILITIES -u PYTHONPATH bash /data/continue.sh
}

IQOS_PROGRESS_PID=

iqos_progress_keep() {
  local child= attempt status qpa pause
  trap '[ -z "$child" ] || kill -9 "$child" 2>/dev/null; exit 0' TERM
  for attempt in 1 2 3 4 5; do
    [ -e "$IQOS_PROGRESS_LEASH" ] || return 0
    qpa=eglfs
    systemctl is-active --quiet weston-ready && qpa=wayland
    "${IQOS_USER[@]}" env QT_QPA_PLATFORM="$qpa" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}" \
      "$AGNOS_PYTHON" -I "$DIR/iqpilot/system/hardware/tici/iqos_update_progress.py" \
      "$IQOS_PROGRESS_LEASH" /data/iqos_update.log "$$" &
    child=$!
    wait "$child"
    status=$?
    child=
    [ -e "$IQOS_PROGRESS_LEASH" ] || return 0
    echo "progress screen ended early with status $status (start $attempt of 5)"
    for pause in 1 2 3 4 5; do
      [ -e "$IQOS_PROGRESS_LEASH" ] || return 0
      sleep 1
    done
  done
}

iqos_progress_start() {
  IQOS_PROGRESS_LEASH="$(mktemp /tmp/iqos_progress.XXXXXX 2>/dev/null)" || return 0
  chmod 644 "$IQOS_PROGRESS_LEASH" 2>/dev/null
  iqos_progress_keep < /dev/null > /data/iqos_progress.log 2>&1 &
  IQOS_PROGRESS_PID=$!
}

iqos_progress_stop() {
  local tick
  [ -n "$IQOS_PROGRESS_PID" ] || return 0
  # sudo does not forward signals from its own process group, so the screen is told to leave by removing the leash
  rm -f "$IQOS_PROGRESS_LEASH"
  for tick in {1..30}; do
    kill -0 "$IQOS_PROGRESS_PID" 2>/dev/null || break
    sleep 0.1
  done
  kill "$IQOS_PROGRESS_PID" 2>/dev/null
  wait "$IQOS_PROGRESS_PID" 2>/dev/null
  IQOS_PROGRESS_PID=
}

iqos_text_screen() {
  local text cannot="IQ.Pilot cannot start on this system." do="Connect to the internet and restart the device."
  if [ -n "$AGNOS_PYTHON_PROBLEM" ]; then
    cannot="This system is too old to install IQ.Pilot."
    do="Update it with comma's own installer first, then install IQ.Pilot again."
  elif [ -n "$IQOS5_NOT_STARTING" ]; then
    cannot="It was installed, but does not start on this device."
    do="Install again with iqos.iqlvbs.com on a computer. That erases this device."
  fi
  text="$(mktemp /tmp/iqos_text.XXXXXX 2>/dev/null)" || return 1
  printf '%s\n' '#!/bin/sh' 'cat <<"END"' '' "  $AGNOS_VERSION update failed." "  $cannot" "  $do" 'END' 'exec sleep 3700' > "$text"
  chmod 755 "$text"
  "${IQOS_USER[@]}" env XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}" timeout 3600 weston-terminal --fullscreen --font-size=40 --shell="$text" >> /data/iqos_update.log 2>&1
  [ $? = 124 ]
}

iqos_flash_command() {
  FLASH=("${IQOS_USER[@]}" env PYTHONUNBUFFERED=1 PYTHONPATH="$IQOS_PYTHONPATH" "$AGNOS_PYTHON"
         "$IQOS_PY" --swap --time-wait 120 "$IQOS_MANIFEST")
  if [ "$(id -u)" != 0 ] && getent group otaflash > /dev/null && ! id -Gn | grep -qw otaflash \
     && id -Gn "$(id -un)" | grep -qw otaflash; then
    FLASH=(sg otaflash -c "$(printf '%q ' "${FLASH[@]}")")
  fi
}

iqos_flash_crashed() {
  [ "$1" -ge 128 ] && [ "$1" != 143 ] && [ "$IQOS_PY" = "$IQOS_RESUME" ] || return 0
  echo "$(date -u +%FT%TZ) the resuming download was killed with status $1, running the published iqos.py" >> /data/iqos_update.log
  rm -rf /data/iqos_image_parts
  IQOS_PY="$IQOS_PUBLISHED"
  iqos_flash_command
}

if [ "$IQOS_VOID" = 0 ] && [ -f /AGNOS ] && [ -f /VERSION ] && [[ "$AGNOS_VERSION" == "IQ.OS 5."* ]]; then
  if ! agnos_version_allowed "$(< /VERSION)" "$AGNOS_VERSION"; then
    IQOS_PY="$DIR/iqpilot/system/hardware/tici/iqos.py"
    IQOS_MANIFEST="$DIR/iqpilot/system/hardware/tici/iqos.json"
    IQOS_PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"
    if [ -d "$DIR/artifacts/package_runtime" ]; then
      IQOS_PYTHONPATH="$DIR/artifacts/package_runtime:$IQOS_PYTHONPATH"
    fi
    IQOS_USER=()
    if [ "$(id -u)" = 0 ]; then
      IQOS_USER=(sudo -n -u comma)
    fi
    IQOS_PUBLISHED="$IQOS_PY"
    IQOS_RESUME="$DIR/iqpilot/system/hardware/tici/iqos_resume.py"
    agnos_python_find
    if iqos_resume_ready "$AGNOS_PYTHON"; then
      IQOS_PY="$IQOS_RESUME"
    else
      echo "$(date -u +%FT%TZ) the resuming download is not usable, running the published iqos.py" >> /data/iqos_update.log
      rm -rf /data/iqos_image_parts
    fi
    iqos_flash_command
    IQOS_ATTEMPTS="1 2 3 4 5"
    IQOS5_SYSTEM="$(git hash-object --no-filters "$IQOS_MANIFEST" 2>/dev/null)"
    IQOS5_REQUEST="$(iqos5_request)"
    IQOS5_NOT_STARTING=
    IQOS5_RESTART_MISSING=
    IQOS5_SWITCH_STUCK=
    IQOS5_SWITCH_TRIED=
    IQOS5_SLOT_UNKNOWN=
    IQOS_ERROR_SCREEN="$DIR/iqpilot/system/hardware/tici/iqos_update_error.py"
    [ "$(iqos5_switches_made)" -lt "$IQOS5_SWITCH_LIMIT" ] || IQOS5_NOT_STARTING=1
    if iqos5_move_is_held; then
      IQOS_ATTEMPTS=""
      echo "$(date -u +%FT%TZ) a previous IQ.OS 5 move failed ($IQOS5_MARKER); not retrying without a new request" >> /data/iqos_update.log
    elif from_1_0 rolled-back; then
      IQOS_ATTEMPTS=""
      echo "$(date -u +%FT%TZ) IQ.OS 5 started this checkout and was rolled back; not switching to it again" >> /data/iqos_update.log
    elif [ -n "$IQOS5_NOT_STARTING" ]; then
      IQOS_ATTEMPTS=""
      echo "$(date -u +%FT%TZ) $AGNOS_VERSION did not start after $IQOS5_SWITCH_LIMIT switches; not switching to it again" >> /data/iqos_update.log
    elif [ -n "$AGNOS_PYTHON_PROBLEM" ]; then
      IQOS_ATTEMPTS=""
    fi
    if [ -n "$IQOS_ATTEMPTS" ]; then
      iqos5_prepare_count
      if pkill -f /tmp/installer 2>/dev/null; then sleep 1; fi
      iqos_progress_start
    fi
    for attempt in $IQOS_ATTEMPTS; do
      echo "$(date -u +%FT%TZ) $(< /VERSION) -> $AGNOS_VERSION (from AGNOS, attempt $attempt)" >> /data/iqos_update.log
      iqos5_flash
      IQOS_RC=$?
      if [ "$IQOS_RC" = 0 ]; then
        echo "$(date -u +%FT%TZ) flashed and switched, rebooting" >> /data/iqos_update.log
        iqos5_count_switch
        iqos_progress_stop
        iqos5_restart
        IQOS5_RESTART_MISSING=1
        break
      fi
      echo "$(date -u +%FT%TZ) iqos.py attempt $attempt exited with status $IQOS_RC" >> /data/iqos_update.log
      [ -z "$IQOS5_SWITCH_STUCK" ] || break
      iqos_flash_crashed "$IQOS_RC"
      sleep 30
    done
    iqos_progress_stop
    [ -n "$IQOS5_RESTART_MISSING" ] || iqos5_fall_back
    echo "$(date -u +%FT%TZ) IQ.OS update failed; IQ.Pilot cannot start on $(< /VERSION). See /data/iqos_update.log" | tee -a /data/iqos_update.log
    IQOS_QPA=eglfs
    if systemctl is-active --quiet weston-ready; then
      IQOS_QPA=wayland
    fi
    while sleep 30; do iqos5_contact; sleep 3600; done &
    if [ -n "$IQOS5_RESTART_MISSING" ]; then
      echo "$IQOS5_UNPLUG" >> /data/iqos_update.log
    elif [ -n "$IQOS_ATTEMPTS" ] && [ -z "$IQOS5_SWITCH_STUCK$IQOS5_SLOT_UNKNOWN" ] && [ ! -f "$IQOS5_MARKER" ]; then
      (
        IQOS_WAIT=60
        IQOS_DOWNLOADS=0
        # iqos.py prints these only once image bytes are on the way; change its messages and this pattern together
        IQOS_DOWNLOAD_BEGAN='IQ\.OS image download uses the device broker|^Installing [^:]*: [0-9]|: delta update fetches '
        while sleep "$IQOS_WAIT"; do
          echo "$(date -u +%FT%TZ) $(< /VERSION) -> $AGNOS_VERSION (from AGNOS, retry after ${IQOS_WAIT}s)" >> /data/iqos_update.log
          iqos5_flash
          IQOS_RC=$?
          iqos5_flash_log | grep -aE "$IQOS_DOWNLOAD_BEGAN" > /dev/null && IQOS_DOWNLOADS=$((IQOS_DOWNLOADS + 1))
          if [ "$IQOS_RC" = 0 ]; then
            echo "$(date -u +%FT%TZ) flashed and switched, rebooting" >> /data/iqos_update.log
            iqos5_count_switch
            iqos5_restart
            echo "$IQOS5_UNPLUG" >> /data/iqos_update.log
            break
          fi
          echo "$(date -u +%FT%TZ) iqos.py retry exited with status $IQOS_RC" >> /data/iqos_update.log
          iqos_flash_crashed "$IQOS_RC"
          [ "$IQOS_RC" = 5 ] && break
          [ -z "$IQOS5_SWITCH_STUCK" ] || break
          if [ "$IQOS_DOWNLOADS" -ge 6 ]; then
            echo "$(date -u +%FT%TZ) $IQOS_DOWNLOADS retries began an image download, no more until a restart" >> /data/iqos_update.log
            break
          fi
          IQOS_WAIT=$((IQOS_WAIT < 1800 ? IQOS_WAIT * 2 : 3600))
        done
      ) &
    fi
    IQOS_SCREEN_FAILS=0
    [ -x "$AGNOS_PYTHON" ] || IQOS_SCREEN_FAILS=4
    while true; do
      IQOS_SCREEN_START=$SECONDS
      "${IQOS_USER[@]}" env QT_QPA_PLATFORM="$IQOS_QPA" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}" \
        "$AGNOS_PYTHON" -I "$IQOS_ERROR_SCREEN" "$AGNOS_VERSION" ${AGNOS_PYTHON_PROBLEM:+too-old} ${IQOS5_NOT_STARTING:+not-starting} >> /data/iqos_update.log 2>&1
      IQOS_SCREEN_RC=$?
      if [ ! -e /usr/local/venv/bin/python3 ] && [ $((SECONDS - IQOS_SCREEN_START)) -lt 10 ]; then
        IQOS_SCREEN_FAILS=$((IQOS_SCREEN_FAILS + 1))
        if [ "$IQOS_SCREEN_FAILS" -ge 5 ]; then
          echo "$(date -u +%FT%TZ) the error screen does not stay up (status $IQOS_SCREEN_RC), next try in an hour" >> /data/iqos_update.log
          iqos_text_screen || sleep 3600
        fi
      fi
      sleep 5
    done
  fi
elif [ "$IQOS_VOID" = 1 ] && [ -e "$IQOS5_SWITCHES" ] && iqos5_slot_is_proven; then
  rm -f "$IQOS5_SWITCHES" "$IQOS5_SWITCHES.next"
fi

boot_phase() { echo "$(cut -d' ' -f1 /proc/uptime 2>/dev/null) launch: $*" >> /run/boot-phases 2>/dev/null || true; }

function wait_bundle_store {
  local result="${IQ_BUNDLE_STORE_RESULT:-}" i=0 line store_verified=""
  [ -n "$result" ] || return 0
  unset IQ_BUNDLE_STORE_RESULT
  export IQPILOT_PROPRIETARY_ROOT=/data/.iqpilot/bundles IQPILOT_PROPRIETARY_STRICT=1
  while [ ! -e "$result" ] && [ $i -lt 2400 ]; do
    sleep 0.02
    i=$((i + 1))
  done
  if [ ! -e "$result" ]; then
    boot_phase "bundle store still syncing, private code loads only from the verified store"
    return 0
  fi
  while read -r line; do
    [ "$line" = IQPILOT_PROPRIETARY_STRICT=1 ] && store_verified=1
  done < "$result" 2>/dev/null
  if [ -n "$store_verified" ]; then
    boot_phase "bundle store verified"
  else
    boot_phase "bundle store not verified, private code still loads only from the store"
  fi
}

function boot_prepared {
  [ -f /run/iqpilot-boot-prepare.done ] || [ -f /run/iqpilot-boot-prepare.early ]
}

function wait_boot_prepare {
  local i=0
  [ -n "${IQ_BOOT_PREPARE_ASYNC:-}" ] || return 0
  unset IQ_BOOT_PREPARE_ASYNC
  while ! boot_prepared && [ $i -lt 1500 ]; do
    sleep 0.02
    i=$((i + 1))
  done
  boot_phase "boot prepare waited"
}

function early_lock_held {
  [ -e "$1" ] && ! flock -n -s "$1" true 2>/dev/null
}

function early_ui_pid {
  local pid
  read -r pid _ 2>/dev/null < /tmp/iqpilot_ui_early.pid || return 1
  [ -n "$pid" ] && early_lock_held /tmp/iqpilot_ui_early.lock && kill -0 "$pid" 2>/dev/null && echo "$pid"
}

function start_early_ui {
  local stage2_pid
  if stage2_pid="$(early_ui_pid)"; then
    if [[ ",${BLOCK:-}," == *",ui,"* ]]; then
      kill "$stage2_pid" 2>/dev/null
    else
      EARLY_UI_STARTED=1
      boot_phase "early ui from stage 2 adopted"
      return
    fi
  fi
  rm -f /tmp/iqpilot_ui_early.pid
  if [ "$IQOS_VOID" = 1 ] && { [ -f "$DIR/prebuilt" ] || [ -z "${NEEDS_BUILD-x}" ]; } && [[ ",${BLOCK:-}," != *",ui,"* ]]; then
    wait_bundle_store
    (cd "$DIR/iqpilot/system/manager" && export PWD="$DIR/iqpilot/system/manager" \
      IQPILOT_SOURCE_ROOT="${IQPILOT_SOURCE_ROOT:-$DIR/iqpilot}" PYTHONSAFEPATH=1 PYTHONPATH="$1" && \
      exec setsid /usr/local/venv/bin/python3 -m iqpilot.system.manager.early_ui) &
    EARLY_UI_STARTED=1
    boot_phase "early ui started"
  fi
}

function adopt_iq_service_model {
  local early
  read -r early _ 2>/dev/null < /tmp/iqpilot_iqmodeld_early.pid && [ -n "$early" ] && \
    early_lock_held /tmp/iqpilot_iqmodeld_early.lock && kill -0 "$early" 2>/dev/null || return 1
  if [[ ",${BLOCK:-}," == *",iqmodeld,"* ]]; then
    kill "$early" 2>/dev/null
    return 1
  fi
  EARLY_MODEL_STARTED=1
  boot_phase "early iqmodeld from the iq service adopted"
}

function start_early_model {
  adopt_iq_service_model && return 0
  rm -f /tmp/iqpilot_iqmodeld_early.pid
  EARLY_MODEL_STARTED=
  [ "$IQOS_VOID" = 1 ] && { [ -f "$DIR/prebuilt" ] || [ -z "${NEEDS_BUILD-x}" ]; } || return 0
  [[ ",${BLOCK:-}," == *",iqmodeld,"* ]] && return 0
  grep -qaF native-exec /usr/libexec/iqpilot/iqpilot_bundle_runner 2>/dev/null || return 0
  wait_bundle_store
  (cd / && exec 9>/tmp/iqpilot_iqmodeld_early.lock && flock -n 9 && \
    exec setsid /usr/libexec/iqpilot/iqpilot_bundle_runner --bundle iqpilot_emac_private \
      --mode native-exec --entry iqmodeld --daemon-name iqmodeld) &
  local pid=$!
  printf '%s\n' "$pid" > /tmp/iqpilot_iqmodeld_early.pid.tmp && mv /tmp/iqpilot_iqmodeld_early.pid.tmp /tmp/iqpilot_iqmodeld_early.pid
  EARLY_MODEL_STARTED=1
  boot_phase "early iqmodeld started"
}

function start_early_camerad {
  rm -f /tmp/iqpilot_camerad_early.pid
  [ "$IQOS_VOID" = 1 ] && { [ -f "$DIR/prebuilt" ] || [ -z "${NEEDS_BUILD-x}" ]; } && [ -x "$DIR/iqpilot/system/camerad/camerad" ] || return 0
  [[ ",${BLOCK:-}," == *",camerad,"* ]] && return 0
  (cd "$DIR/iqpilot/system/camerad" && export PWD="$DIR/iqpilot/system/camerad" MANAGER_DAEMON=camerad \
    DONGLE_ID="$(cat /data/params/d/DongleId 2>/dev/null)" && \
    exec 9>/tmp/iqpilot_camerad_early.lock && flock -n 9 && exec setsid ./camerad) &
  local pid=$!
  printf '%s\n' "$pid" > /tmp/iqpilot_camerad_early.pid.tmp && mv /tmp/iqpilot_camerad_early.pid.tmp /tmp/iqpilot_camerad_early.pid
  boot_phase "early camerad started"
}

function start_early_pandad {
  local early
  if read -r early _ 2>/dev/null < /tmp/iqpilot_pandad_early.pid && [ -n "$early" ] && \
     early_lock_held /tmp/iqpilot_pandad_early.lock && kill -0 "$early" 2>/dev/null; then
    if [[ ",${BLOCK:-}," != *",pandad,"* ]] && [ -z "${NOBOARD+x}" ]; then
      boot_phase "early pandad from the iq service adopted"
      return 0
    fi
    kill "$early" 2>/dev/null
  fi
  rm -f /tmp/iqpilot_pandad_early.pid
  [ "$IQOS_VOID" = 1 ] && { [ -f "$DIR/prebuilt" ] || [ -z "${NEEDS_BUILD-x}" ]; } && [ -x "$DIR/iqpilot/talos/pandad/pandad_supervisor" ] || return 0
  [[ ",${BLOCK:-}," == *",pandad,"* ]] && return 0
  [ -z "${NOBOARD+x}" ] || return 0
  [ "$(cat /data/params/d/IQEmacEnabled 2>/dev/null)" = 1 ] && return 0
  [ "$(cat /data/params/d/IQEgpuEnabled 2>/dev/null)" = 1 ] && return 0
  (cd "$DIR/iqpilot/talos/pandad" && export PWD="$DIR/iqpilot/talos/pandad" PYTHONPATH="$1" PYTHONSAFEPATH=1 \
    IQPILOT_SOURCE_ROOT="${IQPILOT_SOURCE_ROOT:-$DIR/iqpilot}" IQPILOT_PROPRIETARY_ROOT=/data/.iqpilot/bundles IQPILOT_PROPRIETARY_STRICT=1 \
    MANAGER_DAEMON=pandad DONGLE_ID="$(cat /data/params/d/DongleId 2>/dev/null)" && \
    exec 9>/tmp/iqpilot_pandad_early.lock && flock -n 9 && exec setsid ./pandad_supervisor) &
  local pid=$!
  printf '%s\n' "$pid" > /tmp/iqpilot_pandad_early.pid.tmp && mv /tmp/iqpilot_pandad_early.pid.tmp /tmp/iqpilot_pandad_early.pid
  boot_phase "early pandad started"
}

function native_manager_wanted {
  [ -x "$DIR/iqpilot/system/manager/native/managerd" ]
}

function native_manager_failed {
  IQPILOT_NATIVE_MANAGER_FAILURE="$1"
  export IQPILOT_NATIVE_MANAGER_FAILURE
  boot_phase "NATIVE MANAGER FAILED: $1"
  echo "launch_iqpilot: NATIVE MANAGER FAILED: $1" >&2
  logger -p user.err -t iqpilot "native manager failed: $1" 2>/dev/null || true
}

function native_manager {
  local bin="$DIR/iqpilot/system/manager/native/managerd" rc verify_failed=3
  if [ ! -x "$bin" ]; then
    native_manager_failed "managerd is missing"
    return 1
  fi
  boot_phase "native manager start"
  MANAGER_PYTHON="$MANAGER_PYTHON" IQPILOT_BASEDIR="$DIR" setsid -w "$bin" &
  NATIVE_MANAGER_PID=$!
  wait "$NATIVE_MANAGER_PID"
  rc=$?
  [ "$rc" = 0 ] && return 0
  if [ "$rc" = "$verify_failed" ]; then
    native_manager_failed "managerd failed verification"
    return 1
  fi
  native_manager_failed "managerd exited $rc"
  kill -TERM -- "-$NATIVE_MANAGER_PID" 2>/dev/null
  sleep 1
  kill -KILL -- "-$NATIVE_MANAGER_PID" 2>/dev/null
  stop_early_hecated
  return 1
}

function stop_early_hecated {
  local pid i
  read -r pid _ 2>/dev/null < /tmp/iqpilot_iqhecated_early.pid || return 0
  case "$pid" in ''|*[!0-9]*) return 0 ;; esac
  for sig in INT KILL; do
    early_lock_held /tmp/iqpilot_iqhecated_early.lock || { [ "$sig" = KILL ] && break; return 0; }
    kill -"$sig" "$pid" 2>/dev/null
    i=0
    while early_lock_held /tmp/iqpilot_iqhecated_early.lock && [ $i -lt 100 ]; do
      sleep 0.02
      i=$((i + 1))
    done
  done
  boot_phase "early iqhecated stopped after the native manager failed"
}

IQ_SERVICE_STAMP=/run/iqpilot/runtime_stamp

function iq_service_stamp {
  local i=0 tree stamp
  while [ ! -e "$IQ_SERVICE_STAMP" ] && [ -e "$IQ_SERVICE_STAMP.pending" ] && [ $i -lt 500 ]; do
    sleep 0.02
    i=$((i + 1))
  done
  { read -r tree && read -r stamp; } < "$IQ_SERVICE_STAMP" 2>/dev/null || return 1
  [ -n "$stamp" ] && [ "$tree" = "$(cd "$DIR" 2>/dev/null && pwd -P)" ] || return 1
  printf '%s\n' "$stamp"
}

function start_runtime_stamp {
  RUNTIME_STAMP_PID=
  RUNTIME_STAMP_FILE=
  RUNTIME_STAMP_FROM_IQ=
  [ -n "$(iq_package_runtime_root "$DIR")" ] && [ ! -e "$DIR/.venv" ] || return 0
  if [ -e "$IQ_SERVICE_STAMP" ] || [ -e "$IQ_SERVICE_STAMP.pending" ]; then
    RUNTIME_STAMP_FROM_IQ=1
    return 0
  fi
  RUNTIME_STAMP_FILE="$(mktemp /tmp/iqpilot_runtime_stamp.XXXXXX 2>/dev/null)" || return 0
  iq_package_runtime_stamp "$DIR" > "$RUNTIME_STAMP_FILE" 2>/dev/null &
  RUNTIME_STAMP_PID=$!
}

function collect_runtime_stamp {
  RUNTIME_STAMP=
  if [ -n "$RUNTIME_STAMP_FROM_IQ" ] && RUNTIME_STAMP="$(iq_service_stamp)"; then
    boot_phase "runtime stamp from the iq service"
  elif [ -n "$RUNTIME_STAMP_PID" ] && wait "$RUNTIME_STAMP_PID"; then
    RUNTIME_STAMP="$(cat "$RUNTIME_STAMP_FILE" 2>/dev/null)"
  else
    RUNTIME_STAMP="$(iq_package_runtime_stamp "$DIR")"
  fi
  [ -n "$RUNTIME_STAMP_FILE" ] && rm -f "$RUNTIME_STAMP_FILE"
  RUNTIME_STAMP_PID=
  RUNTIME_STAMP_FILE=
  RUNTIME_STAMP_FROM_IQ=
}

function behind_manager {
  renice -n 10 -p "$BASHPID" >/dev/null 2>&1
  "$@"
}

function launcher_tail {
  if [ -n "$DEFERRED_ENV_SYNC" ]; then
    sync_python_env >/dev/null 2>&1
    boot_phase "deferred sync_python_env done"
  fi
  if [ "$IQOS_VOID" = 1 ]; then
    # runit has no drop-in mechanism, so the per-checkout daemon env is handed to the sv services through this file
    daemon_env="$(printf 'IQPILOT_DAEMON_ROOT=%s\nIQPILOT_DAEMON_WORKDIR=%s\nIQPILOT_SOURCE_ROOT=%s/iqpilot\nIQPILOT_PROPRIETARY_ROOT=%s\nPYTHONPATH=%s\n' \
      "$DIR" "$RUNTIME_COMPAT_ROOT" "$DIR" "$IQPILOT_PROPRIETARY_ROOT" "$PYTHONPATH")"
    if [ ! -e /run/iqpilot_daemon.env ]; then
      write_daemon_env "$daemon_env"
    elif [ "$daemon_env" != "$(cat /run/iqpilot_daemon.env 2>/dev/null)" ]; then
      write_daemon_env "$daemon_env"
      for service_name in hephaestusd ble-transportd flockd; do
        [ -d "/etc/sv/${service_name}" ] || continue
        sudo -n sv restart "${service_name}" >/dev/null 2>&1 || true
      done
    fi
  fi
  if [ -f "$DIR/iqpilot/tools/iqpilot/git-pretty.sh" ] && [ -w "$HOME/.bashrc" ]; then
    grep -q 'iqpilot/git-pretty.sh' "$HOME/.bashrc" 2>/dev/null || \
      echo "[ -f $DIR/iqpilot/tools/iqpilot/git-pretty.sh ] && source $DIR/iqpilot/tools/iqpilot/git-pretty.sh" >> "$HOME/.bashrc" || true
  fi
  tmux capture-pane -pq -S-1000 > /tmp/launch_log
  [ -n "$TMUX_PANE" ] && tmux pipe-pane -o -t "$TMUX_PANE" "exec $DIR/iqpilot/tools/iqpilot/console_mirror.sh" 2>/dev/null
}

function apply_branding {
  local BRANDING="$DIR/artifacts/runtime/apply_boot_branding.py" branding_key
  if [ ! -f /run/iqpilot-boot-prepare.done ] && [ -f "$BRANDING" ]; then
    branding_key="$({ cat /VERSION /etc/os-release /data/iqpilot_boot_branding/variant; stat -c '%n %s %Y' "$DIR"/artifacts/runtime/boot_branding/* /usr/iq/bg.jpg /usr/comma/bg.jpg; git -C "$DIR" rev-parse HEAD; } 2>/dev/null | cksum)"
    if [ "$branding_key" != "$(cat /data/iqpilot_boot_branding/launch.key 2>/dev/null)" ]; then
      if sudo -n python3 "$BRANDING" 2>/dev/null; then
        sudo -n mkdir -p /data/iqpilot_boot_branding 2>/dev/null || true
        printf '%s\n' "$branding_key" | sudo -n tee /data/iqpilot_boot_branding/launch.key >/dev/null 2>&1 || true
      fi
    fi
  fi
}

function iqos_behind_manager {
  local i=0
  while [ ! -f /run/iqpilot-boot-prepare.done ] && [ -f /run/iqpilot-boot-prepare.early ] && [ $i -lt 1500 ]; do
    sleep 0.02
    i=$((i + 1))
  done
  if [ ! -f /run/iqpilot-boot-prepare.done ]; then
    sudo -n "$DIR/iqpilot/system/hardware/tici/zram_setup.sh" 2>/dev/null || true
    echo N | sudo -n tee /sys/module/msm/parameters/enable_eviction >/dev/null 2>&1 || true
  fi
  if [ -x /usr/libexec/iqos/iq-shared-cores ]; then
    sudo -n /usr/libexec/iqos/iq-shared-cores 2>/dev/null
  else
    sudo -n python3 "$DIR/iqpilot/system/hardware/tici/shared_cores.py" 2>/dev/null || true
  fi
  apply_branding
}

function apply_fast_restart {
  [ "$IQOS_VOID" = 1 ] || return 0
  if [ "$FAST_RESTART" != on ]; then
    rm -f "$FAST_RESTART_ON_FILE"
  elif [ -L "$FAST_RESTART_ON_FILE" ] || [ ! -f "$FAST_RESTART_ON_FILE" ]; then
    rm -f "$FAST_RESTART_ON_FILE"
    : > "$FAST_RESTART_ON_FILE"
  fi
}

function launch {
  boot_phase "launch start"
  iqos_pair_gate
  apply_fast_restart
  [ -f "$DIR/.git/index.lock" ] && rm -f $DIR/.git/index.lock
  for server_dir in "$HOME/.cursor-server" "$HOME/.windsurf-server" "$HOME/.vscode-server"; do
    [ -L "$server_dir" ] && unlink "$server_dir"
  done

  behind_manager install_iq_command &
  boot_phase "install_iq_command backgrounded"
  source "$DIR/artifacts/runtime/env_sync.sh"


  if [ -f "${DIR}/.overlay_init" ]; then
    find ${DIR}/.git -newer ${DIR}/.overlay_init | grep -q '.' 2> /dev/null
    if [ $? -eq 0 ]; then
      echo "${DIR} has been modified, skipping overlay update installation"
    else
      if [ -f "${STAGING_ROOT}/finalized/.overlay_consistent" ]; then
        if [ ! -d /data/safe_staging/old_openpilot ]; then
          echo "Valid overlay update found, installing"
          LAUNCHER_LOCATION="${BASH_SOURCE[0]}"

          mv $DIR /data/safe_staging/old_openpilot
          mv "${STAGING_ROOT}/finalized" $DIR
          cd $DIR

          echo "Restarting launch script ${LAUNCHER_LOCATION}"
          unset AGNOS_VERSION
          exec "${LAUNCHER_LOCATION}"
        else
          echo "openpilot backup found, not updating"
        fi
      fi
    fi
  fi

  # AGNOS configured the git-lfs filter system-wide and Void does not, so a tree carried over from AGNOS
  # checks out every LFS file as a pointer on its first update: fonts and prebuilt libraries fail the build
  start_runtime_stamp
  LFS_SENTINEL="$DIR/iqpilot/talos/assets/fonts/Inter-Regular.ttf"
  if [ -z "$(git -C "$DIR" config --local filter.lfs.process)" ] || [ "$(head -c 24 "$LFS_SENTINEL" 2>/dev/null)" = "version https://git-lfs." ]; then
    boot_phase "materializing git lfs files"
    git -C "$DIR" lfs install --local --force >/dev/null 2>&1 || true
    git -C "$DIR" lfs checkout >/dev/null 2>&1 || true
    if git -C "$DIR" lfs ls-files 2>/dev/null | grep -q '^[0-9a-f]* - '; then
      timeout 600 git -C "$DIR" lfs pull >/dev/null 2>&1 || true
    fi
    boot_phase "git lfs files materialized"
    RUNTIME_STAMP_FROM_IQ=
    [ -n "$RUNTIME_STAMP_PID" ] && wait "$RUNTIME_STAMP_PID"
    RUNTIME_STAMP_PID=
  fi

  BUILD_STAMP="$DIR/.iqpilot-build-stamp"
  BUILD_CONTENT_STAMP="$DIR/.iqpilot-build-content"
  build_sources() {
    find "$DIR/iqpilot" "$DIR/SConstruct" -type f \
      \( -name '*.c' -o -name '*.cc' -o -name '*.cpp' -o -name '*.h' -o -name '*.hpp' \
         -o -name '*.pyx' -o -name '*.pxd' -o -name '*.capnp' -o -name 'SConscript' \
         -o -name 'SConstruct' \) "$@" 2>/dev/null
  }
  build_fingerprint() {
    build_sources -printf '%p %T@ %s\n' | LC_ALL=C sort | sha256sum | cut -d' ' -f1
  }
  build_content() {
    build_sources -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
  }
  write_stamp() {
    printf '%s\n' "$2" > "$1.tmp.$$" 2>/dev/null && mv -f "$1.tmp.$$" "$1" 2>/dev/null || rm -f "$1.tmp.$$"
  }
  NEEDS_BUILD=1
  BUILD_CONTENT=
  BUILD_FINGERPRINT=
  [ -f "$DIR/prebuilt" ] || BUILD_FINGERPRINT="$(build_fingerprint)"
  if [ -f "$DIR/prebuilt" ] || [ "$(cat "$BUILD_STAMP" 2>/dev/null)" = "$BUILD_FINGERPRINT" ]; then
    NEEDS_BUILD=
  else
    BUILD_CONTENT="$(build_content)"
    if [ -s "$BUILD_CONTENT_STAMP" ] && [ "$(cat "$BUILD_CONTENT_STAMP")" = "$BUILD_CONTENT" ]; then
      NEEDS_BUILD=
      write_stamp "$BUILD_STAMP" "$BUILD_FINGERPRINT"
      boot_phase "build.py skipped, sources rewritten unchanged"
    fi
  fi

  prune_stale_bundle_files "$DIR"
  boot_phase "stale bundle files pruned"

  start_early_camerad
  EARLY_UI_STARTED=
  EARLY_PACKAGE_RUNTIME="$(iq_package_runtime_root "$DIR")"
  EARLY_PACKAGE_RUNTIME_STAMP=
  VENV_SITE=$(echo "$DIR"/.venv/lib/python3*/site-packages)
  EARLY_RUNTIME_VERIFIED=
  [ -n "$EARLY_PACKAGE_RUNTIME" ] && [ ! -e "$DIR/.venv" ] && collect_runtime_stamp
  [ -n "$RUNTIME_STAMP_FILE" ] && rm -f "$RUNTIME_STAMP_FILE"
  if [ -n "$EARLY_PACKAGE_RUNTIME" ] && [ ! -e "$DIR/.venv" ] && [ -d /usr/libexec/iqpilot/python ] && \
     EARLY_PACKAGE_RUNTIME_STAMP="$RUNTIME_STAMP" && [ -n "$EARLY_PACKAGE_RUNTIME_STAMP" ] && \
     [ "$EARLY_PACKAGE_RUNTIME_STAMP" = "$(cat "$DIR/.iqpilot-package-runtime-ok" 2>/dev/null)" ]; then
    EARLY_RUNTIME_VERIFIED=1
    IQ_VERIFIED_PACKAGE_RUNTIME_STAMP="$EARLY_PACKAGE_RUNTIME_STAMP"
  fi
  [ -n "$EARLY_RUNTIME_VERIFIED" ] && start_early_pandad "/usr/libexec/iqpilot/python:$EARLY_PACKAGE_RUNTIME::$DIR"
  if [[ ",${BLOCK:-}," != *",ui,"* ]] && early_ui_pid >/dev/null; then
    set_lite_hw
    boot_phase "set_lite_hw done"
    start_early_ui ""
    [ -n "$EARLY_RUNTIME_VERIFIED" ] && start_early_model "/usr/libexec/iqpilot/python:$EARLY_PACKAGE_RUNTIME::$DIR"
  elif [ -n "$EARLY_RUNTIME_VERIFIED" ]; then
    set_lite_hw
    boot_phase "set_lite_hw done"
    start_early_ui "/usr/libexec/iqpilot/python:$EARLY_PACKAGE_RUNTIME::$DIR"
    start_early_model "/usr/libexec/iqpilot/python:$EARLY_PACKAGE_RUNTIME::$DIR"
  elif [ -z "$NEEDS_BUILD" ] && [ -d "$VENV_SITE" ] && [ -d /usr/libexec/iqpilot/python ] && \
       [ "$(printf '%s\n%s\n\n' "$(sha256sum "$DIR/uv.lock" 2>/dev/null | awk '{print $1}')" \
            "$(git -C "$DIR" rev-parse --verify --quiet HEAD:artifacts/package_sources 2>/dev/null)" \
            | sha256sum | awk '{print $1}')" = "$(head -n1 "$DIR/.iqpilot-package-lock-cache" 2>/dev/null)" ]; then
    set_lite_hw
    boot_phase "set_lite_hw done"
    start_early_ui "/usr/libexec/iqpilot/python:$VENV_SITE:$DIR"
    start_early_model "/usr/libexec/iqpilot/python:$VENV_SITE:$DIR"
  fi

  wait_bundle_store
  DEFERRED_ENV_SYNC=
  if [ "$IQOS_VOID" = 1 ] && [ -n "$EARLY_RUNTIME_VERIFIED" ] && [ "${IQPILOT_PROPRIETARY_STRICT:-}" = 1 ]; then
    DEFERRED_ENV_SYNC=1
    VENV_SITE_PACKAGES=""
    boot_phase "sync_python_env deferred behind the manager"
  elif sync_python_env; then
    boot_phase "sync_python_env done"
  elif [ -f "$DIR/prebuilt" ] || "$DIR/.venv/bin/python3" -c "import iqdbc, msgq, panda, meowgrad" 2>/dev/null; then
    boot_phase "sync_python_env failed, booting on the installed runtime"
  else
    return 1
  fi
  if [ ! -f "$DIR/prebuilt" ] && [ ! -x "$DIR/.venv/bin/python3" ]; then
    return 1
  fi
  export PATH="$DIR/.venv/bin:$PATH"

  RUNTIME_COMPAT_ROOT="$DIR/.iqpilot-runtime-root"
  mkdir -p "$RUNTIME_COMPAT_ROOT"
  ln -sfn "$DIR/iqpilot" "$RUNTIME_COMPAT_ROOT/iqpilot"
  ln -sfn iqpilot "$RUNTIME_COMPAT_ROOT/openpilot"
  ln -sfn "$DIR/iqpilot/system" "$RUNTIME_COMPAT_ROOT/system"

  ln -sfn $(pwd) /data/pythonpath
  export IQPILOT_SOURCE_ROOT="${IQPILOT_SOURCE_ROOT:-$DIR/iqpilot}"
  export PYTHONSAFEPATH=1
  VERIFIED_PYTHON_ROOT="/usr/libexec/iqpilot/python"
  IQPILOT_PYTHONPATH="$VENV_SITE_PACKAGES:$PWD"
  if [ -n "$(iq_package_runtime_root "$PWD")" ]; then
    IQPILOT_PYTHONPATH="$PWD/artifacts/package_runtime:$IQPILOT_PYTHONPATH"
  fi
  if [ -d "$VERIFIED_PYTHON_ROOT" ]; then
    export PYTHONPATH="$VERIFIED_PYTHON_ROOT:$IQPILOT_PYTHONPATH"
  else
    export PYTHONPATH="$IQPILOT_PYTHONPATH"
  fi

  [ -n "$EARLY_MODEL_STARTED" ] || start_early_model "$PYTHONPATH"

  for service_name in hephaestusd ble-transportd flockd; do
    [ "$IQOS_VOID" = 1 ] && break
    service_src="$DIR/iqpilot/system/${service_name}.service"
    service_dst="/etc/systemd/system/${service_name}.service"
    service_lib="/lib/systemd/system/${service_name}.service"
    service_dropin="/run/systemd/system/${service_name}.service.d"
    service_exec="$(grep '^ExecStart=' "$service_src")"
    sudo -n mkdir -p "$service_dropin"
    printf '[Service]\nWorkingDirectory=%s\nEnvironment="IQPILOT_SOURCE_ROOT=%s/iqpilot"\nEnvironment="IQPILOT_PROPRIETARY_ROOT=%s"\nEnvironment="PYTHONPATH=%s"\nExecStart=\n%s\n' "$RUNTIME_COMPAT_ROOT" "$DIR" "$IQPILOT_PROPRIETARY_ROOT" "$PYTHONPATH" "$service_exec" | sudo -n tee "$service_dropin/iqpilot-packages.conf" >/dev/null
    sudo -n systemctl daemon-reload
    if [ -f "$service_lib" ] && grep -q "/usr/libexec/iqpilot/iqpilot_bundle_runner" "$service_lib"; then
      if [ -f "$service_dst" ]; then
        sudo -n mount -o remount,rw /
        sudo -n rm -f "$service_dst"
        sudo -n systemctl daemon-reload
        sudo -n mount -o remount,ro /
      fi
      sudo -n systemctl enable "${service_name}.service"
      if systemctl is-active --quiet "${service_name}.service"; then
        sudo -n systemctl restart --no-block "${service_name}.service"
      else
        sudo -n systemctl start --no-block "${service_name}.service"
      fi
    elif [ -f "$service_src" ]; then
      if [ ! -f "$service_dst" ] || ! cmp -s "$service_src" "$service_dst"; then
        sudo -n mount -o remount,rw /
        sudo -n cp "$service_src" "$service_dst"
        sudo -n systemctl daemon-reload
        sudo -n systemctl enable "${service_name}.service"
        sudo -n mount -o remount,ro /
        sudo -n systemctl restart --no-block "${service_name}.service"
      elif ! systemctl is-active --quiet "${service_name}.service"; then
        sudo -n systemctl start --no-block "${service_name}.service"
      fi
    fi
  done

  if [ -z "$EARLY_UI_STARTED" ]; then
    set_lite_hw
    boot_phase "set_lite_hw done"
    start_early_ui "$PYTHONPATH"
  fi

  if [ "$IQOS_VOID" = 1 ]; then
    wait_boot_prepare
    iqos_init
    taskset -p -c 0-5 $$ >/dev/null 2>&1 || true
    behind_manager iqos_behind_manager &
    boot_phase "zram, shared cores and branding behind the manager"
  elif [ -f /AGNOS ]; then
    if ! id -nG 2>/dev/null | grep -qw otaflash; then
      sudo -n usermod -aG otaflash "$(whoami)" 2>/dev/null || true
    fi
    agnos_init

    if [ ! -f /run/iqpilot-boot-prepare.done ]; then
      sudo -n "$DIR/iqpilot/system/hardware/tici/zram_setup.sh" 2>/dev/null || true
    fi
  fi

  [ "$IQOS_VOID" = 1 ] || apply_branding

  if [ -n "$DEFERRED_ENV_SYNC" ]; then
    behind_manager launcher_tail &
    boot_phase "launcher tail behind the manager"
  else
    launcher_tail
  fi
  boot_phase "about to start manager"

  cd "$DIR/iqpilot/system/manager"
  export PWD="$(pwd)"
  MANAGER_PYTHON="$DIR/.venv/bin/python3"
  if [ ! -f $DIR/prebuilt ]; then
    if [ -z "$NEEDS_BUILD" ]; then
      boot_phase "build.py skipped, no compiled source changed"
      printf '1\n' > "$DIR/.iqpilot-boot-fast" 2>/dev/null || true
    else
    rm -f "$DIR/.iqpilot-boot-fast"
    if pkill -f /tmp/installer 2>/dev/null; then sleep 1; fi
    boot_phase "build.py start"
    nice -n 10 "$MANAGER_PYTHON" ./build.py 2>&1 | tee /data/build_last.log
    if [ "${PIPESTATUS[0]}" -eq 0 ]; then
      write_stamp "$BUILD_STAMP" "$BUILD_FINGERPRINT"
      write_stamp "$BUILD_CONTENT_STAMP" "${BUILD_CONTENT:-$(build_content)}"
    else
      rm -f "$BUILD_STAMP" "$BUILD_CONTENT_STAMP"
    fi
    printf '1\n' > "$DIR/.iqpilot-boot-fast" 2>/dev/null || true
    boot_phase "build.py done"
    for service_name in hephaestusd ble-transportd flockd k3wgd iqwgd; do
      if [ "$IQOS_VOID" = 1 ]; then
        [ -d "/etc/sv/${service_name}" ] && sudo -n sv restart "${service_name}" >/dev/null 2>&1 || true
      else
        [ "$service_name" = k3wgd ] && continue
        [ "$service_name" = iqwgd ] && continue
        sudo -n systemctl restart --no-block "${service_name}.service" 2>/dev/null || true
      fi
    done
    [ "$IQOS_VOID" = 1 ] && [ -d /etc/sv/iq-splash ] && sudo -n sv restart iq-splash >/dev/null 2>&1 || true
    fi
  else
    MANAGER_PYTHON="/usr/local/venv/bin/python3"
  fi

  native_manager || exit 1

  while true; do sleep 1; done
}

launch
