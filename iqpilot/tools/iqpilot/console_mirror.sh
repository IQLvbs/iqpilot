#!/bin/sh
# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
# SELinux denies iqshell_t connectto on the stack's tmux socket, so remote debug-log viewers tail this copy instead.
LOG="${IQ_CONSOLE_LOG:-/tmp/iq_console.log}"
CHUNK="${IQ_CONSOLE_CHUNK:-262144}"
: > "$LOG"
exec awk -v out="$LOG" -v chunk="$CHUNK" '
{
  print > out
  fflush(out)
  size += length($0) + 1
  if (size >= chunk) {
    close(out)
    system("mv -f \"" out "\" \"" out ".1\"")
    size = 0
  }
}'
