# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import json
import os
import select
import signal
import socket
import sys
import time

FD_ENV = "IQ_PYZYGOTE_FD"
LINE_LIMIT = 1 << 20
CHILD_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGCHLD, signal.SIGPIPE)
JOBS = ("build_metadata", "registration", "model_init", "usb", "recover_segments", "readahead", "serial", "report_exit",
        "power", "collector", "probe", "alert", "power_save_off")


def mark(tag: str) -> None:
  try:
    from iqpilot.common.boot_phase import mark as boot_phase
    boot_phase(f"pyzygote: {tag}")
  except Exception:
    pass


class Zygote:
  def __init__(self, sock: socket.socket, double_fork: bool) -> None:
    self.sock = sock
    self.double_fork = double_fork
    self.handoffs: dict[int, int] = {}
    self.jobs: dict[int, tuple[int, int, bytes]] = {}
    self.children: set[int] = set()
    self.buf = b""

  def reply(self, msg: dict) -> None:
    self.sock.sendall((json.dumps(msg, separators=(",", ":"), default=str) + "\n").encode())

  def _child_reset(self, keep: set[int]) -> None:
    for sig in CHILD_SIGNALS:
      signal.signal(sig, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, set())
    try:
      self.sock.close()
    except OSError:
      pass
    for fd in [*self.handoffs.values(), *self.jobs]:
      if fd not in keep:
        try:
          os.close(fd)
        except OSError:
          pass
    self.handoffs.clear()
    self.jobs.clear()

  def _fork(self, body, keep: set[int] = frozenset()) -> int:
    if not self.double_fork:
      pid = os.fork()
      if pid == 0:
        self._child_reset(set(keep))
        self._run_child(body)
      self.children.add(pid)
      return pid
    r, w = os.pipe()
    mid = os.fork()
    if mid == 0:
      os.close(r)
      pid = os.fork()
      if pid == 0:
        os.close(w)
        self._child_reset(set(keep))
        self._run_child(body)
      os.write(w, str(pid).encode())
      os._exit(0)
    os.close(w)
    data = b""
    while True:
      chunk = os.read(r, 32)
      if not chunk:
        break
      data += chunk
    os.close(r)
    os.waitpid(mid, 0)
    return int(data)

  @staticmethod
  def _run_child(body) -> None:
    if sys.platform == "darwin":
      # macOS CoreFoundation (setproctitle's backend) segfaults when first used in a forked child
      import iqpilot.system.manager.process as process
      process.setproctitle = lambda title: None
    code = 0
    try:
      body()
    except SystemExit as e:
      code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:
      import traceback
      traceback.print_exc()
      code = 1
    finally:
      try:
        sys.stdout.flush()
        sys.stderr.flush()
      except Exception:
        pass
    os._exit(code)

  def spawn(self, req: dict) -> dict:
    module, name, env, environ = req["module"], req["name"], req.get("env") or {}, req["environ"]

    def body():
      os.environ.clear()
      os.environ.update(environ)
      from iqpilot.system.manager.process import launcher
      launcher(module, name, env)

    return {"pid": self._fork(body)}

  def prewarm(self, req: dict) -> dict:
    module, name, env, nice = req["module"], req["name"], req.get("env") or {}, int(req.get("nice", 0))
    r, w = os.pipe()

    def body():
      os.close(w)
      base = os.getpriority(os.PRIO_PROCESS, 0)
      try:
        os.setpriority(os.PRIO_PROCESS, 0, base + nice)
      except OSError:
        pass
      import importlib
      importlib.import_module(module)
      data = b""
      while len(data) < LINE_LIMIT:
        chunk = os.read(r, 65536)
        if not chunk:
          break
        data += chunk
      os.close(r)
      if not data:
        os._exit(0)
      handoff = json.loads(data)
      try:
        os.setpriority(os.PRIO_PROCESS, 0, base)
      except OSError:
        pass
      os.environ.clear()
      os.environ.update(handoff["environ"])
      from iqpilot.system.manager.process import launcher
      launcher(module, name, env)

    pid = self._fork(body, keep={r})
    os.close(r)
    self.handoffs[pid] = w
    return {"pid": pid}

  def release(self, req: dict) -> dict:
    w = self.handoffs.pop(int(req["pid"]), None)
    if w is None:
      return {"ok": False}
    try:
      os.write(w, json.dumps({"environ": req["environ"]}).encode())
      return {"ok": True}
    except OSError:
      return {"ok": False}
    finally:
      os.close(w)

  def drop(self, req: dict) -> dict:
    w = self.handoffs.pop(int(req["pid"]), None)
    if w is not None:
      os.close(w)
    return {"ok": True}

  def job(self, req: dict) -> None:
    rid, name, args = req["id"], req["job"], req.get("args") or {}
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
      os.close(r)
      self._child_reset(set())
      try:
        from iqpilot.system.manager import pyzygote_jobs
        out = {"id": rid, "ok": True, "value": pyzygote_jobs.run(name, args)}
      except BaseException as e:
        out = {"id": rid, "ok": False, "error": f"{type(e).__name__}: {e}"}
      try:
        data = json.dumps(out, separators=(",", ":"), default=str).encode()
      except (TypeError, ValueError) as e:
        data = json.dumps({"id": rid, "ok": False, "error": f"unserialisable result: {e}"}).encode()
      view = memoryview(data)
      while view:
        view = view[os.write(w, view):]
      os._exit(0)
    os.close(w)
    self.jobs[r] = (rid, pid, b"")

  def finish_job(self, fd: int) -> None:
    rid, pid, data = self.jobs[fd]
    chunk = os.read(fd, 65536)
    if chunk and len(data) + len(chunk) <= LINE_LIMIT:
      self.jobs[fd] = (rid, pid, data + chunk)
      return
    del self.jobs[fd]
    os.close(fd)
    try:
      os.waitpid(pid, 0)
    except ChildProcessError:
      pass
    try:
      out = json.loads(data) if not chunk else {"id": rid, "ok": False, "error": "job result too large"}
    except ValueError:
      out = None
    if not isinstance(out, dict):
      out = {"id": rid, "ok": False, "error": "job exited without a result"}
    self.reply(out)

  def handle(self, req: dict) -> None:
    op = req.get("op")
    if op == "job":
      if req.get("job") not in JOBS:
        self.reply({"id": req.get("id"), "ok": False, "error": "unknown job"})
        return
      self.job(req)
      return
    handler = {"spawn": self.spawn, "prewarm": self.prewarm, "release": self.release, "drop": self.drop}.get(op)
    if handler is None:
      self.reply({"id": req.get("id"), "ok": False, "error": "unknown op"})
      return
    try:
      out = handler(req)
      self.reply({"id": req.get("id"), "ok": True, **out})
    except Exception as e:
      self.reply({"id": req.get("id"), "ok": False, "error": f"{type(e).__name__}: {e}"})

  def end_jobs(self) -> None:
    for _, pid, _ in self.jobs.values():
      try:
        os.kill(pid, signal.SIGTERM)
      except OSError:
        pass
    for _, pid, _ in self.jobs.values():
      try:
        os.waitpid(pid, 0)
      except ChildProcessError:
        pass

  def reap(self) -> None:
    for pid in list(self.children):
      try:
        done, status = os.waitpid(pid, os.WNOHANG)
      except ChildProcessError:
        self.children.discard(pid)
        continue
      if done == 0:
        continue
      self.children.discard(pid)
      code = -os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)
      self.reply({"id": -1, "exit": pid, "code": code})

  def serve(self) -> int:
    while True:
      ready, _, _ = select.select([self.sock, *self.jobs], [], [], None if self.double_fork else 0.05)
      if not self.double_fork:
        self.reap()
      for fd in ready:
        if fd is not self.sock:
          self.finish_job(fd)
      if self.sock not in ready:
        continue
      chunk = self.sock.recv(65536)
      if not chunk:
        return 0
      self.buf += chunk
      if len(self.buf) > LINE_LIMIT and b"\n" not in self.buf:
        return 2
      while b"\n" in self.buf:
        line, self.buf = self.buf.split(b"\n", 1)
        try:
          req = json.loads(line)
        except ValueError:
          return 2
        if isinstance(req, dict):
          self.handle(req)


COMMON_ENV = "IQ_PYZYGOTE_COMMON"


def preimport() -> None:
  import gc
  import importlib
  from iqpilot.system.manager.process import COMMON_PREIMPORTS
  common = os.environ.pop(COMMON_ENV, None)
  for name in (common.split(",") if common is not None else COMMON_PREIMPORTS):
    if name:
      importlib.import_module(name)
  for name in os.environ.get("IQ_PYZYGOTE_PREIMPORT", "").split(","):
    if name:
      try:
        importlib.import_module(name)
      except Exception:
        pass
  gc.collect()
  gc.freeze()


def main() -> int:
  fd = int(os.environ.pop(FD_ENV))
  sock = socket.socket(fileno=fd)
  for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, signal.SIG_IGN)
  double_fork = sys.platform.startswith("linux") and os.environ.get("IQ_PYZYGOTE_SINGLE_FORK") != "1"
  signal.signal(signal.SIGCHLD, signal.SIG_DFL)
  started = time.monotonic()
  mark("start")
  if sys.platform != "darwin":
    from setproctitle import setproctitle
    setproctitle("pyzygote")
  preimport()
  mark(f"imports done {time.monotonic() - started:.2f}s")
  zygote = Zygote(sock, double_fork)
  zygote.reply({"id": 0, "ok": True, "ready": True, "pid": os.getpid(), "reports_exits": not double_fork})
  try:
    return zygote.serve()
  finally:
    zygote.end_jobs()


if __name__ == "__main__":
  sys.exit(main())
