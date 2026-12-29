#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import sys

from iqpilot._proprietary_loader import ProprietaryModuleMissing, ensure_private_package, load_private_module

try:
  _service = load_private_module(__name__, "iqpilot_private.context.iqreasond")
except ProprietaryModuleMissing:
  def main(argv: list[str] | None = None) -> None:
    raise SystemExit("iqreasond requires the IQ.Pilot proprietary context bundle")
else:
  def main(argv: list[str] | None = None) -> None:
    try:
      ensure_private_package("iqpilot_private.meowgrad.reasoning_decoder")
    except ProprietaryModuleMissing as error:
      raise SystemExit(f"iqreasond requires the IQ.Pilot proprietary bundles: {error}") from error
    _service.main(argv)


if __name__ == "__main__":
  main(sys.argv[1:])
