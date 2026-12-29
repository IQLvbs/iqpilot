# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import errno
import json
import math
import os
import socket
import stat
import time


def open_regular(path: str, encoding: str | None = None):
  fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
  try:
    if not stat.S_ISREG(os.fstat(fd).st_mode):
      raise OSError(errno.EINVAL, "not a regular file", path)
    os.set_blocking(fd, True)
  except BaseException:
    os.close(fd)
    raise
  return open(fd, encoding=encoding)


def read_state(path: str, max_age: float) -> dict | None:
  try:
    with open_regular(path) as f:
      state = json.load(f)
    age = time.time() - float(state["updated"])  # noqa: TID251 - daemons publish unix timestamps
  except (KeyError, OSError, OverflowError, TypeError, ValueError):
    return None
  return state if math.isfinite(age) and abs(age) <= max_age else None


def exchange(path: str, timeout: float, message: dict) -> bytearray:
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
    sock.settimeout(timeout)
    sock.connect(path)
    sock.sendall((json.dumps(message) + "\n").encode())
    reply = bytearray()
    while not reply.endswith(b"\n"):
      chunk = sock.recv(65536)
      if not chunk:
        break
      reply.extend(chunk)
    return reply
