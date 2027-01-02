#!/bin/sh
# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms

IQ_DT_MODEL_FILE="${IQ_DT_MODEL_FILE:-/sys/firmware/devicetree/base/model}"
IQ_I2C_DEV_DIR="${IQ_I2C_DEV_DIR:-/dev}"
IQ_BOARD_STATE_FILE="${IQ_BOARD_STATE_FILE:-/data/.iqpilot_lite_hw}"
IQ_LITE_TMP_FILE="${IQ_LITE_TMP_FILE:-/tmp/lite_hw}"
IQ_BOARD_CHANGED_FILE="${IQ_BOARD_CHANGED_FILE:-/tmp/board_changed}"
IQ_BOOT_PHASES_FILE="${IQ_BOOT_PHASES_FILE:-/run/boot-phases}"

detect_board() {
  _model="$(tr -d '\0' < "$IQ_DT_MODEL_FILE" 2>/dev/null)"
  _amp=0
  _lite=0
  case "$_model" in
    *tici*)
      for _bus in "$IQ_I2C_DEV_DIR"/i2c-*; do
        [ -e "$_bus" ] || continue
        if [ -n "$(i2cget -y "${_bus##*i2c-}" 0x10 0x00 2>/dev/null)" ]; then
          _amp=1
          break
        fi
      done
      [ "$_amp" = 1 ] || _lite=1
      ;;
  esac
  BOARD_LITE="$_lite"
  BOARD_ID="${_model:-unknown}|amp=$_amp"
}

set_lite_hw() {
  detect_board
  _prev=""
  [ -r "$IQ_BOARD_STATE_FILE" ] && IFS= read -r _prev < "$IQ_BOARD_STATE_FILE"
  case "$_prev" in
    *" "*)
      _prev_id="${_prev#* }"
      if [ "$_prev_id" != "$BOARD_ID" ]; then
        echo "$_prev_id -> $BOARD_ID" > "$IQ_BOARD_CHANGED_FILE" 2>/dev/null
        echo "$(cut -d' ' -f1 /proc/uptime 2>/dev/null) board: carrier board changed: $_prev_id -> $BOARD_ID" >> "$IQ_BOOT_PHASES_FILE" 2>/dev/null
      fi
      ;;
  esac
  if [ "$BOARD_LITE" = 1 ]; then
    echo "C3 Lite hardware detected"
    export LITE=1
    echo 1 > "$IQ_LITE_TMP_FILE"
  else
    unset LITE
    rm -f "$IQ_LITE_TMP_FILE"
  fi
  echo "$BOARD_LITE $BOARD_ID" > "$IQ_BOARD_STATE_FILE" 2>/dev/null
  return 0
}
