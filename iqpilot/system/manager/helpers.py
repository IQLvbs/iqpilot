import os
import pathlib
import shutil
import subprocess
import tempfile
import threading

from iqpilot.common import onroad_token
from iqpilot.common.basedir import BASEDIR
from iqpilot.common.params import Params
from iqpilot.system.manager.stdout_relay import unblock_stdout  # noqa: F401

HEAL_PARAMS_HELPER = "/usr/libexec/iqos/iq-heal-params"


def write_onroad_params(started, params):
  if started and not onroad_token.arm():
    from iqpilot.common.swaglog import cloudlog
    from iqpilot.talos.talosd.alertmanager import set_offroad_alert
    cloudlog.error("could not arm the onroad token; pandad stays offroad")
    set_offroad_alert(onroad_token.ALERT, True)
  params.put_bool("IsOnroad", started)
  params.put_bool("IsOffroad", not started)


def heal_param_perms():
  try:
    param_path = Params().get_param_path()
    uid = os.getuid()
    stray = False
    for name in os.listdir(param_path):
      try:
        if os.stat(os.path.join(param_path, name)).st_uid != uid:
          stray = True
          break
      except OSError:
        pass
    if stray:
      subprocess.run(["sudo", "-n", HEAL_PARAMS_HELPER], check=False, timeout=15,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
  except Exception:
    pass


def save_bootlog():
  param_path = os.path.realpath(Params().get_param_path())
  try:
    tmp = tempfile.mkdtemp(prefix=".bootlog_", dir=os.path.dirname(param_path))
  except OSError:
    tmp = tempfile.mkdtemp()
  params_dirname = pathlib.Path(Params().get_param_path()).name
  params_dir = os.path.join(tmp, params_dirname)

  def _copy_skip_missing(src, dst, *, follow_symlinks=True):
    try:
      os.link(src, dst)
      return
    except OSError:
      pass
    try:
      shutil.copy2(src, dst, follow_symlinks=follow_symlinks)
    except OSError:
      pass
  shutil.copytree(Params().get_param_path(), params_dir, dirs_exist_ok=True, copy_function=_copy_skip_missing)

  def fn(tmpdir):
    env = os.environ.copy()
    env['PARAMS_COPY_PATH'] = tmpdir
    subprocess.call("./bootlog", cwd=os.path.join(BASEDIR, "iqpilot/system/loggerd"), env=env)
    shutil.rmtree(tmpdir)
  t = threading.Thread(target=fn, args=(tmp, ))
  t.daemon = True
  t.start()
