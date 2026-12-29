# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
NAME = "iqonroad"
CWD = "iqpilot/talos/ui/onroad/native"
ARGV = ["./iqonroad", "--display", "1", "--assets", "../../../assets", "--expect-table", "view_selftest.json"]
ACTIVE = "IQNativeOnroadActive"


class OnroadActive:
  def __init__(self) -> None:
    self.active = False

  def after(self, params, process) -> None:
    proc = getattr(process, "proc", None)
    running = proc is not None and getattr(proc, "exitcode", None) is None
    if running != self.active:
      self.active = running
      params.put_bool(ACTIVE, running)
