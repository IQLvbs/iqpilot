# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import sys

from iqpilot.common.params import Params
from iqpilot.common.reasoning_binding import reasoning_bound
from iqpilot.common.superuser_claim import verified_indigo, verified_superuser

MODEL_TAP_ENV = "IQMODEL_HIDDEN_STATE_TAP"


def model_tap_wanted(params: Params | None = None) -> bool:
  try:
    params = Params() if params is None else params
    return bool(params.get_bool("IQShowReasoning") and reasoning_bound(params) and (verified_superuser(params) or verified_indigo(params)))
  except Exception:
    return False


if __name__ == "__main__":
  sys.exit(0 if model_tap_wanted() else 1)
