#!/usr/bin/env python3

import iqpilot.cereal.messaging as messaging

logcan = messaging.sub_sock('can')
msgs = {}
while True:
  lc = messaging.recv_sock(logcan, True)
  if lc is None:
    continue

  for c in lc.can:
    if c.src % 0x80 == 0 and c.address < 0x800 and c.address not in (0x7df, 0x7e0, 0x7e8):
      msgs[c.address] = len(c.dat)

  fingerprint = ', '.join(f"{v[0]}: {v[1]}" for v in sorted(msgs.items()))

  print(f"number of messages {len(msgs)}:")
  print(f"fingerprint {fingerprint}")
