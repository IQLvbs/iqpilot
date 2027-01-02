# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
from iqpilot.talos.iqmodeld.config import Meta as _Meta, Plan as Plan, SplitModelConstants as SplitModelConstants
from iqpilot.talos.iqmodeld.config import index_function as _index_function


def index_function(idx, max_val=192, max_idx=32):
  return _index_function(idx, max_val, max_idx)


class Meta(_Meta):
  ENGAGED = slice(0, 1)
