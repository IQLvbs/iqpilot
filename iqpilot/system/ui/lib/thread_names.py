"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import ctypes
import sys
import threading

PR_SET_NAME = 15
COMM_MAX = 15
PREFIX = "ui-"

_installed = False


def comm_name(name: str) -> str:
  clean = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")
  if clean.startswith("thread-") or not clean:
    clean = "worker"
  if clean.startswith(PREFIX):
    clean = clean[len(PREFIX):]
  return (PREFIX + clean)[:COMM_MAX]


def _set_comm(comm: str) -> bool:
  try:
    libc = ctypes.CDLL(None, use_errno=True)
    return libc.prctl(PR_SET_NAME, comm.encode(), 0, 0, 0) == 0
  except (OSError, AttributeError):
    return False


def name_current_thread(name: str, setter=None) -> str:
  comm = comm_name(name)
  (setter or _set_comm)(comm)
  return comm


def install(setter=None) -> bool:
  global _installed
  if _installed or (setter is None and not sys.platform.startswith("linux")):
    return False
  _installed = True
  original = threading.Thread.run

  def run(self):
    name_current_thread(self.name, setter)
    return original(self)

  threading.Thread.run = run
  return True
