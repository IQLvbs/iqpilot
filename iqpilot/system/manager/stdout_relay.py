# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import errno
import fcntl
import os
import signal
import sys


def unblock_stdout() -> None:
  child_pid, child_pty = os.forkpty()
  if child_pid != 0:

    signal.signal(signal.SIGINT, lambda signum, frame: os.kill(child_pid, signal.SIGINT))
    signal.signal(signal.SIGTERM, lambda signum, frame: os.kill(child_pid, signal.SIGTERM))

    fcntl.fcntl(sys.stdout, fcntl.F_SETFL, fcntl.fcntl(sys.stdout, fcntl.F_GETFL) | os.O_NONBLOCK)

    try:
      from iqpilot.system.crashcap import hooks
      scanner = hooks.TracebackScanner(hooks.record_event)
    except Exception:
      scanner = None

    while True:
      try:
        dat = os.read(child_pty, 4096)
      except OSError as e:
        if e.errno == errno.EIO:
          break
        continue

      if not dat:
        break

      if scanner is not None:
        try:
          scanner.feed(dat.decode('utf8', 'replace'))
        except Exception:
          scanner = None

      try:
        sys.stdout.write(dat.decode('utf8'))
      except (OSError, UnicodeDecodeError):
        pass

    exit_status = os.wait()[1] >> 8
    os._exit(exit_status)
