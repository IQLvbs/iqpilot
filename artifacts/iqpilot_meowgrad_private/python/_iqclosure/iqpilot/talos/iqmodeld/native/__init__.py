"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import sys as _iq_sys, os as _iq_os
__path__ = list(__path__) + [_iq_d for _iq_d in (_iq_os.path.join(_iq_e, *__name__.split(".")) for _iq_e in _iq_sys.path
                                                  if isinstance(_iq_e, str) and _iq_e)
                             if _iq_os.path.isdir(_iq_d) and _iq_d not in __path__]
del _iq_sys, _iq_os

