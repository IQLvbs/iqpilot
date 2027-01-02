#!/usr/bin/env python3

import sys
from iqpilot.tools.lib.logreader import LogReader, ReadMode


def get_fingerprint(lr):

  fw = None
  vin = None
  msgs = {}
  for msg in lr:
    if msg.which() == 'carParams':
      fw = msg.carParams.carFw
      vin = msg.carParams.carVin
    elif msg.which() == 'can':
      for c in msg.can:
        if c.src % 0x80 == 0 and c.address < 0x800 and c.address not in (0x7df, 0x7e0, 0x7e8):
          msgs[c.address] = len(c.dat)

  fingerprint = ', '.join(f"{v[0]}: {v[1]}" for v in sorted(msgs.items()))
  print(f"\nfound {len(msgs)} messages. CAN fingerprint:\n")
  print(fingerprint)

  if fw:
    print("\nFW fingerprint:\n")
    for f in fw:
      print(f"    (Ecu.{f.ecu}, {hex(f.address)}, {None if f.subAddress == 0 else f.subAddress}): [")
      print(f"      {f.fwVersion},")
      print("    ],")
  print()
  print(f"VIN: {vin}")


if __name__ == "__main__":
  if len(sys.argv) < 2:
    print("Usage: ./fingerprint_from_route.py <route>")
    sys.exit(1)

  lr = LogReader(sys.argv[1], ReadMode.QLOG)
  get_fingerprint(lr)
