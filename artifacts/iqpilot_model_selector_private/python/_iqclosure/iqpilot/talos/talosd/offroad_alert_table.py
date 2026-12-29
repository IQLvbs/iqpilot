# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import json
import os

from iqpilot.system.version import installed_root

with open(os.path.join(installed_root(), "iqpilot/talos/talosd/alerts_offroad.json")) as f:
  OFFROAD_ALERTS = json.load(f)
