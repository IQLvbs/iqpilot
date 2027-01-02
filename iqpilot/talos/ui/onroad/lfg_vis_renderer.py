"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import threading

import raylib_nb as rl

from iqpilot.system.ui.widgets import Widget
from iqpilot.ui.optional_private import PRIVATE_LOAD_LOCK


class LfgVisRenderer(Widget):
  def __init__(self):
    Widget.__init__(self)
    self._view_class = None
    self._view = None
    threading.Thread(target=self._load, name="optional-lfg", daemon=True).start()

  def _load(self) -> None:
    try:
      with PRIVATE_LOAD_LOCK:
        from iqpilot.ui import lfg_view
      self._view_class = getattr(lfg_view, "LfgVisRenderer", None)
    except BaseException:
      self._view_class = None

  def _render(self, rect: rl.Rectangle):
    if self._view is None and self._view_class is not None:
      try:
        self._view = self._view_class()
      except Exception:
        self._view_class = None
        return
    if self._view is None:
      return
    try:
      self._view.render(rect)
    except Exception:
      self._view = self._view_class = None

  def hide_event(self):
    if self._view is not None:
      self._view.hide_event()
