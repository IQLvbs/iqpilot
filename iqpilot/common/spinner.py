import time
import os
import subprocess
import sys
from iqpilot.common.basedir import BASEDIR



OS_UI = "/usr/iq/iq-ui"
OS_UI_ASSETS = "/usr/iq/ui-assets"


def spinner_argv(basedir: str = BASEDIR, pc: bool | None = None, os_ui: str = OS_UI, os_ui_assets: str = OS_UI_ASSETS) -> list[str] | None:
  if pc is None:
    from iqpilot.system.hardware import PC
    pc = PC
  if pc:
    return None
  native = os.path.join(basedir, "iqpilot", "talos", "ui", "onroad", "native", "iqonroad")
  if os.path.isfile(native) and os.access(native, os.X_OK):
    return [native, "--spinner", "1", "--assets", os.path.join(basedir, "iqpilot", "talos", "assets")]
  if os.path.isfile(os_ui) and os.access(os_ui, os.X_OK):
    return [os_ui, "--spinner", "1", "--assets", os_ui_assets, "--tree", os.path.join(basedir, "iqpilot")]
  return None


class Spinner:
  def __init__(self):
    self._warned = False
    argv = spinner_argv()
    if argv is None:
      print("WARNING: no native spinner in this tree or the OS; the screen keeps its current frame", file=sys.stderr)
      self.spinner_proc = None
      return
    try:
      self.spinner_proc = subprocess.Popen(argv,
                                           stdin=subprocess.PIPE,
                                           cwd=os.path.join(BASEDIR, "iqpilot", "system", "ui"),
                                           close_fds=True)
    except OSError as e:
      print(f"WARNING: spinner failed to start: {e}", file=sys.stderr)
      self.spinner_proc = None

  def _check_alive(self):
    if self.spinner_proc is None or self._warned:
      return
    rc = self.spinner_proc.poll()
    if rc is not None:
      self._warned = True
      print(f"WARNING: spinner exited with {rc}; the screen stays dark until the UI starts", file=sys.stderr)

  def __enter__(self):
    return self

  def update(self, spinner_text: str):
    if self.spinner_proc is not None:
      self._check_alive()
      try:
        self.spinner_proc.stdin.write(spinner_text.encode('utf8') + b"\n")
        self.spinner_proc.stdin.flush()
      except (BrokenPipeError, ValueError):
        pass

  def update_progress(self, cur: float, total: float):
    self.update(str(round(100 * cur / total)))

  def close(self):
    if self.spinner_proc is not None:
      self.spinner_proc.kill()
      try:
        self.spinner_proc.communicate(timeout=2.)
      except subprocess.TimeoutExpired:
        print("WARNING: failed to kill spinner")
      self.spinner_proc = None

  def __del__(self):
    self.close()

  def __exit__(self, exc_type, exc_value, traceback):
    self.close()



class TextWindow:
  def __init__(self, text):
    argv = spinner_argv()
    if argv is None:
      print(text, file=sys.stderr)
      self.text_proc = None
      return
    try:
      self.text_proc = subprocess.Popen(argv + ["--text", text],
                                        stdin=subprocess.PIPE,
                                        cwd=os.path.join(BASEDIR, "iqpilot", "system", "ui"),
                                        close_fds=True)
    except OSError:
      self.text_proc = None

  def get_status(self):
    if self.text_proc is not None:
      self.text_proc.poll()
      return self.text_proc.returncode
    return None

  def __enter__(self):
    return self

  def close(self):
    if self.text_proc is not None:
      self.text_proc.terminate()
      self.text_proc = None

  def wait_for_exit(self):
    if self.text_proc is not None:
      while True:
        if self.get_status() == 1:
          return
        time.sleep(0.1)

  def __del__(self):
    self.close()

  def __exit__(self, exc_type, exc_value, traceback):
    self.close()
