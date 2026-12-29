#!/usr/bin/env bash
# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

set -euo pipefail

IQ_RESET='\033[0m'
IQ_BOLD='\033[1m'
IQ_MUTED='\033[38;5;245m'
IQ_RED='\033[38;5;204m'
IQ_GREEN='\033[38;5;120m'
IQ_CYAN='\033[38;2;38;145;184m'
IQ_BLUE='\033[38;2;51;112;176m'
IQ_PURPLE='\033[38;5;141m'
IQ_PINK='\033[38;5;211m'
IQ_ROOT=''
IQ_DRY=0
IQ_REBOOT=0

if [[ ! -t 1 || "${NO_COLOR:-}" != '' ]]; then
  IQ_RESET='' IQ_BOLD='' IQ_MUTED='' IQ_RED='' IQ_GREEN='' IQ_CYAN='' IQ_BLUE='' IQ_PURPLE='' IQ_PINK=''
fi

iq_line() {
  printf '%b%s%b\n' "$IQ_CYAN" '━━━━━━━━━━━━' "$IQ_RESET"
}

iq_title() {
  printf '%bI%b%bQ%b%b.%b%bP%b%bi%b%bl%b%bo%b%bt%b  %b%s%b\n' "$IQ_CYAN" "$IQ_RESET" "$IQ_BLUE" "$IQ_RESET" "$IQ_PURPLE" "$IQ_RESET" "$IQ_PINK" "$IQ_RESET" "$IQ_PURPLE" "$IQ_RESET" "$IQ_BLUE" "$IQ_RESET" "$IQ_CYAN" "$IQ_RESET" "$IQ_CYAN" "$IQ_RESET" "$IQ_MUTED" "$1" "$IQ_RESET"
}

iq_ok() {
  printf '  %b●%b %s\n' "$IQ_GREEN" "$IQ_RESET" "$1"
}

iq_fail() {
  printf '  %b●%b %s\n' "$IQ_RED" "$IQ_RESET" "$1" >&2
}

iq_note() {
  printf '  %b●%b %s\n' "$IQ_CYAN" "$IQ_RESET" "$1"
}

iq_find_root() {
  local candidate="${IQ_ROOT:-$PWD}"
  while [[ "$candidate" != / ]]; do
    if [[ ( -f "$candidate/launch_iqpilot.sh" || -f "$candidate/launch_openpilot.sh" ) && -d "$candidate/iqpilot" ]]; then
      IQ_ROOT="$candidate"
      return 0
    fi
    candidate="$(cd "$candidate/.." && pwd)"
  done
  for candidate in "$HOME/iqpilot" "$HOME/openpilot" /data/iqpilot /data/openpilot; do
    if [[ ( -f "$candidate/launch_iqpilot.sh" || -f "$candidate/launch_openpilot.sh" ) && -d "$candidate/iqpilot" ]]; then
      IQ_ROOT="$candidate"
      return 0
    fi
  done
  return 1
}

iq_require_root() {
  if ! iq_find_root; then
    iq_fail 'IQ.Pilot checkout not found. Run this inside the checkout or use --dir PATH.'
    return 1
  fi
}

iq_run() {
  local rendered
  printf -v rendered '%q ' "$@"
  rendered="${rendered% }"
  printf '%b›%b %b%s%b\n' "$IQ_PINK" "$IQ_RESET" "$IQ_MUTED" "$rendered" "$IQ_RESET"
  [[ "$IQ_DRY" = 1 ]] || "$@"
}

iq_check() {
  iq_title 'environment check'
  iq_require_root
  iq_ok "checkout  $IQ_ROOT"
  command -v git >/dev/null 2>&1 || { iq_fail 'git is not installed'; return 1; }
  iq_ok "git       $(git --version | sed 's/git version //')"
  command -v python3 >/dev/null 2>&1 || { iq_fail 'python3 is not installed'; return 1; }
  iq_ok "python    $(python3 --version | sed 's/Python //')"
  if [[ -x "$IQ_ROOT/.venv/bin/python3" ]]; then
    iq_ok 'venv      ready'
  else
    iq_note 'venv      not created yet — run iq setup'
  fi
}

iq_install() {
  local shell_name rc_file iq_script command
  shell_name="$(basename "${SHELL:-bash}")"
  rc_file="$HOME/.${shell_name}rc"
  [[ "$(uname)" = Darwin && "$shell_name" = bash ]] && rc_file="$HOME/.bash_profile"
  iq_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/iq.sh"
  command="alias iq='${iq_script} \"\$@\"'"
  touch "$rc_file"
  grep -Fqx "$command" "$rc_file" 2>/dev/null || printf '\n%s\n' "$command" >> "$rc_file"
  iq_title 'command installed'
  iq_ok "restart your shell, then use iq  ${rc_file}"
}

iq_setup() {
  iq_require_root
  if [[ -f /AGNOS ]]; then
    iq_title 'setup'
    iq_note 'IQ.OS manages system dependencies and the base Python runtime'
    iq_check
    return 0
  fi
  iq_title 'setup'
  case "$OSTYPE" in
    linux-gnu*)
      iq_run "$IQ_ROOT/iqpilot/tools/install_ubuntu_dependencies.sh"
      iq_run "$IQ_ROOT/iqpilot/tools/install_python_dependencies.sh"
      ;;
    darwin*) iq_run "$IQ_ROOT/iqpilot/tools/mac_setup.sh" ;;
    *) iq_fail "unsupported platform: $OSTYPE"; return 1 ;;
  esac
  if command -v git-lfs >/dev/null 2>&1; then
    iq_run git -C "$IQ_ROOT" lfs pull
  fi
  iq_ok 'setup complete'
}

iq_venv() {
  iq_require_root
  [[ -f "$IQ_ROOT/.venv/bin/activate" ]] || { iq_fail 'venv not found — run iq setup first'; return 1; }
  case "$(basename "${SHELL:-bash}")" in
    zsh) ZDOTDIR="$(mktemp -d)"; printf 'source %q\nsource %q\n' "$HOME/.zshrc" "$IQ_ROOT/.venv/bin/activate" > "$ZDOTDIR/.zshrc"; zsh ;;
    *) bash --rcfile <(printf 'source %q\nsource %q\n' "$HOME/.bashrc" "$IQ_ROOT/.venv/bin/activate") ;;
  esac
}

iq_build() {
  iq_require_root
  if [[ -f /AGNOS ]]; then
    iq_run "$IQ_ROOT/iqpilot/system/manager/build.py"
  else
    (cd "$IQ_ROOT" && iq_run scons "$@")
  fi
}

iq_quality() {
  iq_require_root
  (cd "$IQ_ROOT" && iq_run scripts/lint/lint.sh "$@")
}

iq_desktop_tool() {
  local name="$1" launcher="$2"
  shift 2
  iq_require_root
  if [[ ! -x "$IQ_ROOT/$launcher" ]]; then
    if [[ -f /AGNOS ]]; then
      iq_note "$name is not included in IQ.OS checkouts"
      return 0
    fi
    iq_fail "$name launcher is missing: $IQ_ROOT/$launcher"
    return 1
  fi
  iq_title "opening $name"
  (cd "$IQ_ROOT" && iq_run "$IQ_ROOT/$launcher" "$@")
}

iq_cabana() {
  iq_desktop_tool 'Cabana' 'iqpilot/tools/cabana/cabana' "$@"
}

iq_juggle() {
  iq_desktop_tool 'Jotpluggler' 'iqpilot/tools/jotpluggler/pluggle.py' "$@"
}

iq_auth() {
  iq_require_root
  local py=python3
  [[ -x "$IQ_ROOT/.venv/bin/python3" ]] && py="$IQ_ROOT/.venv/bin/python3"
  (cd "$IQ_ROOT" && iq_run "$py" -m iqpilot.tools.lib.auth "$@")
}

iq_tailscale_ssh() {
  iq_require_root
  local py=python3
  [[ -x /usr/local/venv/bin/python3 ]] && py=/usr/local/venv/bin/python3
  [[ -x "$IQ_ROOT/.venv/bin/python3" ]] && py="$IQ_ROOT/.venv/bin/python3"
  (cd "$IQ_ROOT" && "$py" -m iqpilot.system.tailscale.ssh_command "$@")
}

iq_was_published() {
  local commit="$1" tracking="$2" previous="$3" log
  [[ "$commit" = "$previous" ]] && return 0
  log="$(git -C "$IQ_ROOT" rev-parse --git-path "logs/$tracking")"
  [[ "$log" = /* ]] || log="$IQ_ROOT/$log"
  [[ -f "$log" ]] && grep -Fqx "$commit" <<<"$(awk '{ print $1; print $2 }' "$log")"
}

iq_configure_git_auth() {
  [[ -f /AGNOS && "$IQ_DRY" != 1 ]] || return 0
  local py=python3 path="$IQ_ROOT"
  [[ -x "$IQ_ROOT/.venv/bin/python3" ]] && py="$IQ_ROOT/.venv/bin/python3"
  [[ -x /usr/local/venv/bin/python3 && ! -x "$IQ_ROOT/.venv/bin/python3" ]] && py=/usr/local/venv/bin/python3
  [[ -d "$IQ_ROOT/artifacts/package_runtime" ]] && path="$IQ_ROOT/artifacts/package_runtime:$path"
  if ! (cd "$IQ_ROOT" && PYTHONPATH="$path" "$py" -c 'import sys; from iqpilot.system.updated.updated import configure_git_auth; configure_git_auth(sys.argv[1])' "$IQ_ROOT" >/dev/null 2>&1); then
    iq_note 'update credentials could not be refreshed; trying the saved ones'
  fi
}

iq_runs_installed_copy() {
  local data="${IQ_DATA_ROOT:-/data}" here tree
  [[ "$(cat "${IQ_VERSION_FILE:-/VERSION}" 2>/dev/null || true)" == 'IQ.OS 5'* ]] || return 1
  here="$(cd "$IQ_ROOT" && pwd -P)"
  for tree in "$data/openpilot" "$data/iqpilot_a" "$data/iqpilot_b"; do
    [[ -d "$tree" && "$(cd "$tree" && pwd -P)" == "$here" ]] && return 0
  done
  return 1
}

iq_param() {
  cat "${IQ_PARAMS:-/data/params/d}/$1" 2>/dev/null || true
}

iq_put_param() {
  local params="${IQ_PARAMS:-/data/params/d}"
  printf '%s' "$2" > "$params/.tmp_iq_$1" && mv -f "$params/.tmp_iq_$1" "$params/$1"
}

iq_hand_to_updater() {
  local branch="$1" params="${IQ_PARAMS:-/data/params/d}" previous had_target=0 fetch state
  git check-ref-format --branch "$branch" >/dev/null 2>&1 || { iq_fail "not a branch name: $branch"; return 1; }
  [[ "$(iq_param DisableUpdates)" != 1 ]] || { iq_fail 'updates are turned off; turn them on in Settings, Software and try again'; return 1; }
  state="$(iq_param UpdaterState)"
  [[ -z "$state" || "$state" == idle || "$state" == disabled ]] || { iq_fail "the updater is busy ($state); try again when it is done"; return 1; }
  if [[ "$IQ_DRY" != 1 ]]; then
    [[ -f "$params/UpdaterTargetBranch" ]] && had_target=1
    previous="$(iq_param UpdaterTargetBranch)"
    fetch="$(iq_param UpdaterFetchAvailable)"
    iq_put_param UpdaterTargetBranch "$branch"
    iq_put_param UpdaterFetchAvailable 0
    if ! pkill -HUP -f system.updated.updated; then
      if [[ "$had_target" = 1 ]]; then iq_put_param UpdaterTargetBranch "$previous"; else rm -f "$params/UpdaterTargetBranch"; fi
      iq_put_param UpdaterFetchAvailable "${fetch:-0}"
      iq_fail 'the updater is not running, so nothing was changed (it does not run while driving)'
      return 1
    fi
  fi
  iq_ok "the updater now has $branch"
  iq_note 'it downloads IQ.Pilot and its IQ.OS together; the running copy is not touched'
  iq_note 'keep the car parked and the device online; it restarts into the new version when ready'
  if [[ "$(iq_param UpdaterInstallMode)" == download_only ]]; then
    iq_note 'download-only is on: after the download, tap Install in Settings, Software'
  fi
  iq_note 'local changes in this copy are not carried over'
  if [[ "$IQ_REBOOT" = 1 ]]; then
    IQ_REBOOT=0
    iq_note 'not rebooting now: that would interrupt the download'
  fi
}

iq_pull() {
  local branch remote upstream tracking previous head target
  branch="$(git -C "$IQ_ROOT" branch --show-current)"
  [[ -n "$branch" ]] || { iq_fail 'HEAD is detached; use iq switch BRANCH'; return 1; }
  remote="$(git -C "$IQ_ROOT" config "branch.$branch.remote" || printf origin)"
  upstream="$(git -C "$IQ_ROOT" config "branch.$branch.merge" || printf 'refs/heads/%s' "$branch")"
  tracking="refs/remotes/$remote/${upstream#refs/heads/}"
  previous="$(git -C "$IQ_ROOT" rev-parse -q --verify "$tracking^{commit}" || true)"
  iq_configure_git_auth
  iq_run git -C "$IQ_ROOT" fetch --progress "$remote" "+$upstream:$tracking"
  head="$(git -C "$IQ_ROOT" rev-parse HEAD)"
  target="$(git -C "$IQ_ROOT" rev-parse -q --verify "$tracking^{commit}" || true)"
  if [[ -z "$target" ]]; then
    [[ "$IQ_DRY" = 1 ]] && return 0
    iq_fail "$remote has no ${upstream#refs/heads/} branch"
    return 1
  fi
  if [[ "$head" = "$target" ]]; then
    iq_ok "already up to date  ${head:0:7}"
  elif git -C "$IQ_ROOT" merge-base --is-ancestor HEAD "$target"; then
    iq_run git -C "$IQ_ROOT" merge --ff-only "$target"
  elif iq_was_published "$head" "$tracking" "$previous" && git -C "$IQ_ROOT" diff --quiet HEAD --; then
    iq_note "$remote republished ${upstream#refs/heads/} with new history; moving ${head:0:7} to ${target:0:7}"
    iq_run git -C "$IQ_ROOT" reset --hard "$target"
  else
    iq_fail "local commits or changes on $branch are not on $remote; keep them with git, or discard them with iq switch $branch"
    return 1
  fi
}

iq_update() {
  local fast=0
  iq_require_root
  if [[ $# -gt 0 ]]; then
    [[ $# = 1 && "$1" = f ]] || { iq_fail 'usage: iq update [f] [r]'; return 1; }
    fast=1
  fi
  iq_title 'updating IQ.Pilot'
  if iq_runs_installed_copy; then
    local branch
    branch="$(iq_param UpdaterTargetBranch)"
    [[ -n "$branch" ]] || branch="$(iq_param GitBranch)"
    [[ -n "$branch" ]] || branch="$(git -C "$IQ_ROOT" branch --show-current 2>/dev/null || true)"
    [[ -n "$branch" ]] || { iq_fail 'no branch is known; use iq switch BRANCH'; return 1; }
    iq_hand_to_updater "$branch"
    return
  fi
  iq_pull
  if [[ "$fast" = 1 ]]; then
    iq_fast_restart
  fi
}

iq_status() {
  local branch commit tree
  iq_require_root
  branch="$(git -C "$IQ_ROOT" branch --show-current 2>/dev/null || printf detached)"
  commit="$(git -C "$IQ_ROOT" rev-parse --short HEAD 2>/dev/null || printf unknown)"
  tree=clean
  [[ -n "$(git -C "$IQ_ROOT" status --porcelain 2>/dev/null)" ]] && tree=modified
  iq_title 'status'
  iq_note "root     $IQ_ROOT"
  iq_note "branch   $branch"
  iq_note "commit   $commit"
  [[ "$tree" = clean ]] && iq_ok "tree     $tree" || iq_note "tree     $tree"
}

iq_switch() {
  local remote=origin branch
  iq_require_root
  [[ $# -ge 1 ]] || { iq_fail 'usage: iq switch [REMOTE] BRANCH'; return 1; }
  [[ $# -ge 2 ]] && { remote="$1"; shift; }
  branch="$1"
  iq_title "switching to $remote/$branch"
  if iq_runs_installed_copy; then
    [[ "$remote" == origin ]] || { iq_fail 'IQ.OS 5 updates come from origin only'; return 1; }
    iq_hand_to_updater "$branch"
    return
  fi
  iq_note 'this discards uncommitted changes and untracked files'
  iq_run git -C "$IQ_ROOT" fetch "$remote" "$branch:refs/remotes/$remote/$branch"
  iq_run git -C "$IQ_ROOT" checkout -B "$branch" --track "$remote/$branch"
  iq_run git -C "$IQ_ROOT" reset --hard "$remote/$branch"
  iq_run git -C "$IQ_ROOT" clean -df
}

iq_service() {
  local action="$1"
  [[ -f /AGNOS ]] || { iq_note "${action} is available on IQ.OS devices only"; return 0; }
  iq_run sudo -n sv "$action" iq
}

iq_fast_restart() {
  [[ -f /AGNOS || "$IQ_DRY" = 1 ]] || { iq_fail 'fast update restart is available on IQ.OS devices only'; return 1; }
  local output
  iq_title 'fast restarting IQ.Pilot'
  if output="$(iq_run sudo -n sv restart iq 2>&1)"; then
    printf '%s\n' "$output"
    iq_ok 'IQ.Pilot restarted'
  elif [[ "$output" == *timeout:* ]]; then
    printf '%s\n' "$output"
    iq_note 'IQ.Pilot is still starting'
  else
    printf '%s\n' "$output" >&2
    iq_fail 'IQ.Pilot did not restart; attempt a reboot.'
    return 1
  fi
}

iq_help() {
  iq_title 'command center'
  printf '%bUsage%b  iq [--dir PATH] [--dry] COMMAND [ARGS] [r]\n\n' "$IQ_BOLD" "$IQ_RESET"
  printf '%bCOMMAND%b\n' "$IQ_PURPLE" "$IQ_RESET"
  printf '  %bsetup%b     install development dependencies\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bcheck%b     verify checkout, Git, Python, and venv\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bbuild%b     build IQ.Pilot\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bquality%b   run code-quality checks\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bcabana%b    open the CAN analysis tool\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bjuggle%b    open the log plotting tool\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bauth%b      sign in to Konn3kt for Cabana, Jotpluggler, and device lists\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bupdate%b    pull IQ.Pilot, optionally fast restart\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bstatus%b    show checkout, branch, commit, and tree state\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bswitch%b    replace the checkout with another branch\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %btailscale-ssh%b on|off|status  let your tailnet SSH into this device\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bvenv%b      open a shell with the project venv active\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bstart%b     start IQ.Pilot on IQ.OS\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %bstop%b      stop IQ.Pilot on IQ.OS\n' "$IQ_CYAN" "$IQ_RESET"
  printf '  %binstall%b   install the iq shell command\n' "$IQ_CYAN" "$IQ_RESET"
  printf '\n  %br%b         reboot after a successful command\n' "$IQ_CYAN" "$IQ_RESET"
  printf '\n%bExamples%b\n' "$IQ_PURPLE" "$IQ_RESET"
  printf '  iq setup     iq update     iq update f     iq update f r\n'
  iq_line
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -d|--dir) [[ $# -ge 2 ]] || { iq_fail 'missing path after --dir'; exit 2; }; IQ_ROOT="$2"; shift 2 ;;
    --dry) IQ_DRY=1; shift ;;
    -h|--help|help) iq_help; exit 0 ;;
    *) break ;;
  esac
done

command="${1:-help}"
[[ $# -gt 0 ]] && shift
if [[ $# -gt 0 && "${!#}" = r ]]; then
  IQ_REBOOT=1
  set -- "${@:1:$#-1}"
fi
case "$command" in
  help) iq_help ;;
  setup) iq_setup "$@" ;;
  check) iq_check "$@" ;;
  build) iq_build "$@" ;;
  quality) iq_quality "$@" ;;
  cabana) iq_cabana "$@" ;;
  juggle) iq_juggle "$@" ;;
  auth) iq_auth "$@" ;;
  update) iq_update "$@" ;;
  status) iq_status "$@" ;;
  switch) iq_switch "$@" ;;
  tailscale-ssh) iq_tailscale_ssh "$@" ;;
  venv) iq_venv "$@" ;;
  start) iq_service start "$@" ;;
  stop) iq_service stop "$@" ;;
  install) iq_install "$@" ;;
  *) iq_fail "unknown command: $command"; iq_help; exit 2 ;;
esac

if [[ "$IQ_REBOOT" = 1 ]]; then
  iq_title 'restarting IQ.OS'
  iq_run sudo -n reboot
fi
