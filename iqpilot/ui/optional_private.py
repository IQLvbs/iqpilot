"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import threading

from iqpilot.common.swaglog import cloudlog

PRIVATE_LOAD_LOCK = threading.RLock()


def _report(message: str, error: BaseException) -> None:
  try:
    cloudlog.error(f"{message}: {type(error).__name__}")
  except Exception:
    pass


def _create_endpoint():
  from iqpilot.ui.reasoning_relay import RasterEndpoint

  return RasterEndpoint()


class OptionalPrivateUI:
  def __init__(self):
    self._endpoint = None
    self._started = False

  def _load(self):
    try:
      with PRIVATE_LOAD_LOCK:
        self._endpoint = _create_endpoint()
    except BaseException as error:
      self._endpoint = None
      _report("reasoning display unavailable, private module did not load", error)

  def get(self):
    if not self._started:
      self._started = True
      try:
        threading.Thread(target=self._load, name="optional-ui", daemon=True).start()
      except Exception:
        self._endpoint = None
    return self._endpoint

  def render_onroad(self, area) -> bool:
    endpoint = self.get()
    if endpoint is not None:
      try:
        return endpoint.render_onroad(area) is True
      except Exception as error:
        self._endpoint = None
        _report("reasoning display disabled after a render error", error)
        if hasattr(endpoint, 'close'):
          endpoint.close()
    return False

  def attach(self, scroller):
    endpoint = self.get()
    if endpoint is None:
      return False
    try:
      return endpoint.attach(scroller) is not False
    except Exception as error:
      self._endpoint = None
      _report("reasoning display disabled after an attach error", error)
      return False


optional_private_ui = OptionalPrivateUI()
