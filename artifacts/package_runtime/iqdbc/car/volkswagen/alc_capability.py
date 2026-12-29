"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
MQB_DIRECT_PLA_ENTRIES = ("run_mqb_direct_pla01", "update_mqb_direct_pla_state", "mqb_direct_pla_faults")


def alc_provides(module, entries) -> bool:
  return module is not None and all(callable(getattr(module, name, None)) for name in entries)
PQ_DIRECT_PLA_ENTRIES = ("run_pq_direct_pla1", "pq_direct_pla_faults")
# Old ALC bundles import these two names; nothing in this tree reads them.
MQB_DIRECT_PLA_LOCKED = True
MQB_ANGLE_LATERAL_LOCKED = True


def mqb_unlocked(module, question: str) -> bool:
  try:
    return getattr(module, question)() is False
  except Exception:
    return False
