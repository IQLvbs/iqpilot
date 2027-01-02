# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import numpy as np

from iqpilot.common.constants import CV

MIN_SPEED_FILTER = 15 * CV.MPH_TO_MS
MAX_YAW_RATE_FILTER = np.radians(2)
HEIGHT_INIT = np.array([1.22])
HEIGHT_SANE_MIN, HEIGHT_SANE_MAX = 0.9, 2.0
