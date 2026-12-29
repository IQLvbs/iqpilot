#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import sys

from iqpilot.system.tailscale import tailnet
from iqpilot.system.tailscale.tailnet import TailState

USAGE = "usage: iq tailscale-ssh on|off|status"


def _state(on: bool) -> str:
  return "on" if on else "off"


def status_lines(params=None, status: tailnet.TailStatus | None = None) -> list[str]:
  status = tailnet.read_status(params=params) if status is None else status
  wanted = tailnet.ssh_enabled(params)
  lines = [f"tailscale ssh   {_state(wanted)}", f"tailscale       {_state(tailnet.enabled(params))} ({tailnet.describe(status)})"]
  if status.state == TailState.CONNECTED:
    lines.append(f"applied         {_state(status.ssh)}")
    if status.ssh != wanted:
      lines.append("tailnetd applies the change within a few seconds")
  return lines


def main(argv: list[str] | None = None, params=None, out=print) -> int:
  args = sys.argv[1:] if argv is None else argv
  if len(args) != 1 or args[0] not in ("on", "off", "status"):
    out(USAGE)
    return 2
  command = args[0]
  if command != "status":
    on = command == "on"
    if not tailnet.set_ssh_enabled(on, params) or tailnet.ssh_enabled(params) != on:
      out(f"could not turn tailscale ssh {command}")
      return 1
    if on:
      out("tailscale ssh on: shields are down and your tailnet's SSH policy decides who can log in")
    else:
      out("tailscale ssh off: shields are up and Tailscale SSH is disabled")
  for line in status_lines(params):
    out(line)
  return 0


if __name__ == "__main__":
  sys.exit(main())
