"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqpilot._proprietary_loader import ProprietaryModuleMissing, load_private_module

CLAIM_PARAM = "Konn3ktOwnerSuperuserClaim"
INDIGO_CLAIM_PARAM = "Konn3ktIndigoClaim"


def verified_superuser(params=None) -> bool:
  return False


def verified_indigo(params=None) -> bool:
  return False


def is_indigo_row(row) -> bool:
  return False


def note_entitlements(params, doc, claim_field: str = "indigo_claim") -> None:
  entitlements = doc.get("entitlements") if isinstance(doc, dict) else None
  if params is None or not isinstance(entitlements, dict) or not isinstance(entitlements.get("indigo"), bool):
    return
  claim = doc.get(claim_field)
  try:
    if not entitlements["indigo"]:
      if params.get(INDIGO_CLAIM_PARAM) is not None:
        params.remove(INDIGO_CLAIM_PARAM)
    elif isinstance(claim, str) and claim and params.get(INDIGO_CLAIM_PARAM) not in (claim, claim.encode()):
      params.put(INDIGO_CLAIM_PARAM, claim)
  except Exception:
    pass


try:
  load_private_module(__name__, "iqpilot_private.context.superuser_claim")
except ProprietaryModuleMissing:
  try:
    from konn3kt_private.context.superuser_claim import *  # noqa: F403
    from konn3kt_private.context.superuser_claim import is_indigo_row, note_entitlements, verified_indigo, verified_superuser  # noqa: F401
  except ImportError:
    pass
except Exception:
  verified_superuser = lambda params=None: False  # noqa: E731
  verified_indigo = lambda params=None: False  # noqa: E731
