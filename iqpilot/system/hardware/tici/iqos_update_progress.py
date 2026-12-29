#!/usr/bin/env python3
# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os
import re
import sys
import threading
import time


MODEL_PATH = "/sys/firmware/devicetree/base/model"
PERCENT = re.compile(rb"Installing system: ([0-9]{1,3})")
TITLE = "The system update is being downloaded."
HINTS = ("Keep the device plugged in and online.", "It restarts by itself.")
BACKGROUND = (0, 16, 32, 255)


class Progress:
  def __init__(self, log_path: str) -> None:
    self.log_path = log_path
    self.offset = self._size()
    self.pending = b""
    self.percent = 0

  def _size(self) -> int:
    try:
      return os.path.getsize(self.log_path)
    except OSError:
      return 0

  def lines(self) -> list[str]:
    size = self._size()
    if size < self.offset:
      self.offset = 0
    try:
      with open(self.log_path, "rb") as log:
        log.seek(max(self.offset, size - 16384))
        data = log.read()
        self.offset = log.tell()
    except OSError:
      data = b""
    data = self.pending + data
    found = PERCENT.findall(data[:data.rfind(b"\n") + 1])
    self.pending = data[data.rfind(b"\n") + 1:][-256:]
    if found:
      self.percent = min(100, int(found[-1]))
    return [TITLE, f"{self.percent}%", *HINTS]


def keep_showing(leash: str, parent: int) -> bool:
  if not os.path.exists(leash):
    return False
  try:
    os.kill(parent, 0)
  except ProcessLookupError:
    return False
  except PermissionError:
    pass
  return True


def leave_when_told(running) -> None:
  while running():
    time.sleep(0.5)
  time.sleep(1.0)
  os._exit(0)


def screen_size(model_path: str = MODEL_PATH) -> tuple[int, int]:
  try:
    with open(model_path, "rb") as f:
      model = f.read()
  except OSError:
    model = b""
  return (536, 240) if b"mici" in model else (2160, 1080)


def show_qt(progress: Progress, running) -> None:
  from PyQt5.QtCore import Qt, QTimer
  from PyQt5.QtWidgets import QApplication, QLabel

  app = QApplication.instance() or QApplication(sys.argv)
  label = QLabel()
  label.setAlignment(Qt.AlignCenter)
  label.setWordWrap(True)
  size = max(12, min(screen_size()[1] // 13, screen_size()[0] // 24))

  def refresh():
    if not running():
      app.quit()
      return
    label.setText("\n\n".join(progress.lines()))

  label.setStyleSheet(f"background-color: rgb{BACKGROUND[:3]}; color: white; font-size: {size}px;")
  refresh()
  label.showFullScreen()
  timer = QTimer()
  timer.timeout.connect(refresh)
  timer.start(200)
  app.exec_()


def show_raylib(rl, progress: Progress, running) -> None:
  width, height = screen_size()
  rl.set_config_flags(rl.ConfigFlags.FLAG_FULLSCREEN_MODE)
  rl.init_window(width, height, "IQ.OS update")
  rl.set_target_fps(5)
  try:
    while running() and not rl.window_should_close():
      lines = progress.lines()
      width, height = rl.get_screen_width(), rl.get_screen_height()
      font = rl.get_font_default()
      rl.begin_drawing()
      rl.clear_background(rl.Color(*BACKGROUND))
      sizes = []
      for index, line in enumerate(lines):
        size = height / (5 if index == 1 else 11)
        measured = rl.measure_text_ex(font, line, size, size / 10).x
        sizes.append(size * min(1.0, width * 0.92 / max(1.0, measured)))
      top = (height - sum(size * 1.6 for size in sizes)) / 2
      for line, size in zip(lines, sizes, strict=True):
        measured = rl.measure_text_ex(font, line, size, size / 10).x
        rl.draw_text_ex(font, line, rl.Vector2((width - measured) / 2, top), size, size / 10, rl.WHITE)
        top += size * 1.6
      rl.end_drawing()
  finally:
    rl.close_window()


def main(argv: list[str]) -> None:
  leash, log_path, parent = argv[0], argv[1], int(argv[2])
  progress = Progress(log_path)

  def running() -> bool:
    return keep_showing(leash, parent)

  threading.Thread(target=leave_when_told, args=(running,), daemon=True).start()
  try:
    import PyQt5  # noqa: F401
  except ImportError:
    try:
      import raylib_nb as rl
    except ImportError:
      import pyray as rl
    show_raylib(rl, progress, running)
  else:
    show_qt(progress, running)


if __name__ == "__main__":
  main(sys.argv[1:])
