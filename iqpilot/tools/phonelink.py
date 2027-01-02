#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from typing import Callable

PAIR_TOOL = "/usr/sbin/idevicepair"
TRUST_PROMPT = "accept the trust dialog"
PAIR_TIMEOUT_S = 90.0
POLL_S = 2.0
ENABLE_KEY = "IQPhoneLinkEnabled"


def run_tool(verb: str, runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> tuple[int, str]:
  try:
    done = runner([PAIR_TOOL, verb], capture_output=True, text=True, timeout=20, check=False)
  except (OSError, subprocess.SubprocessError) as error:
    return 127, str(error)
  return done.returncode, (done.stdout or "") + (done.stderr or "")


def pair(runner: Callable[..., subprocess.CompletedProcess] = subprocess.run, clock: Callable[[], float] = lambda: time.monotonic(),
         sleep: Callable[[float], None] = time.sleep, timeout_s: float = PAIR_TIMEOUT_S, say: Callable[[str], None] = print) -> bool:
  deadline = clock() + timeout_s
  prompted = False
  while clock() < deadline:
    code, text = run_tool("validate", runner)
    if code == 0:
      say("paired and valid")
      return True
    code, text = run_tool("pair", runner)
    if code == 0:
      say("paired")
      return True
    if TRUST_PROMPT in text.lower() and not prompted:
      say("unlock the phone and tap Trust")
      prompted = True
    elif "no device" in text.lower() and not prompted:
      say("waiting for the phone on the USB cable")
    sleep(POLL_S)
  say("timed out waiting for the phone to trust this device")
  return False


def main(argv: list[str] | None = None, params=None) -> int:
  parser = argparse.ArgumentParser(prog="phonelink")
  parser.add_argument("command", choices=("pair", "enable", "disable", "status"))
  args = parser.parse_args(argv)
  if params is None:
    from iqpilot.common.params import Params
    params = Params()
  if args.command == "enable":
    params.put_bool(ENABLE_KEY, True)
    return 0
  if args.command == "disable":
    params.put_bool(ENABLE_KEY, False)
    return 0
  if args.command == "status":
    code, text = run_tool("validate")
    print(f"enabled={params.get_bool(ENABLE_KEY)} paired={code == 0}")
    return 0
  params.put_bool(ENABLE_KEY, True)
  return 0 if pair() else 1


if __name__ == "__main__":
  sys.exit(main())
