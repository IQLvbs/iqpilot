#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import sys

from iqpilot._proprietary_loader import ProprietaryModuleMissing, load_private_module

try:
  load_private_module(__name__, "iqpilot_private.context.lfg_producer")
except ProprietaryModuleMissing:
  def main(argv: list[str] | None = None) -> None:
    raise SystemExit("iqlfgd requires the IQ.Pilot proprietary context bundle")


if __name__ == "__main__":
  main(sys.argv[1:])
