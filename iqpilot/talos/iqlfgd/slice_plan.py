"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqpilot._proprietary_loader import load_private_module

_private = load_private_module(__name__, "iqpilot_private.context.lfg_slice_plan")

if __name__ == "__main__":
  import sys
  _private.main(sys.argv[1:])
