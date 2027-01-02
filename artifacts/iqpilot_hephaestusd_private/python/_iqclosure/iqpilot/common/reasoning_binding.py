# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
ACTIVE_BUNDLE_KEY = "ModelManager_ActiveBundle"
ACTIVE_REASONING_KEY = "ModelManager_ActiveReasoning"


def reasoning_bound(params, bundle=None) -> bool:
  try:
    driving = params.get(ACTIVE_REASONING_KEY)["driving"]
    model = params.get(ACTIVE_BUNDLE_KEY) if bundle is None else {"ref": bundle.ref, "index": bundle.index}
    return bool(model["ref"]) and (model["ref"], int(model["index"])) == (driving["ref"], int(driving["index"]))
  except Exception:
    return False
