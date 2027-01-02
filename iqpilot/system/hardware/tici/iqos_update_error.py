#!/usr/bin/env python3
# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import sys


LOG_PATH = "/data/iqos_update.log"
LOG_TAIL_LINES = 10
LOG_LINE_WIDTH = 110
MODEL_PATH = "/sys/firmware/devicetree/base/model"
SMALL_SCREEN_HEIGHT = 600


def log_tail(path: str = LOG_PATH, lines: int = LOG_TAIL_LINES) -> str:
  try:
    with open(path, "rb") as f:
      f.seek(0, 2)
      f.seek(max(0, f.tell() - 16384))
      text = f.read().decode("utf-8", "replace")
  except OSError:
    return ""
  return "\n".join(line[:LOG_LINE_WIDTH] for line in text.splitlines()[-lines:])


def not_starting_message(version: str, going_back: bool) -> str:
  outcome = ("The previous IQ.Pilot version is coming back now.\n" +
             "To try again, choose the new version\n" +
             "in Settings, Software." if going_back else
             "Install again with\n" +
             "iqos.iqlvbs.com on a computer.\n" +
             "That erases this device.")
  return f"{version} does not start on this device\n\n{outcome}"


def failure_message(version: str, tail: str = "", too_old: bool = False) -> str:
  message = (f"{version} update failed\n\n" +
             ("This system is too old to install IQ.Pilot.\n" +
              "Update it with comma's own installer first,\n" +
              "then install IQ.Pilot again.\n\n" if too_old else
              "IQ.Pilot cannot start on stock AGNOS.\n" +
              "Connect to the internet and reboot to retry.\n\n") +
             "Details: /data/iqos_update.log")
  return message + "\n\n" + tail if tail else message


def screen_size(model_path: str = MODEL_PATH) -> tuple[int, int]:
  try:
    with open(model_path, "rb") as f:
      model = f.read()
  except OSError:
    model = b""
  return (536, 240) if b"mici" in model else (2160, 1080)


def show_qt(message: str) -> None:
  from PyQt5.QtCore import Qt
  from PyQt5.QtWidgets import QApplication, QLabel

  app = QApplication.instance() or QApplication(sys.argv)
  label = QLabel(message)
  label.setAlignment(Qt.AlignCenter)
  size, padding = (16, 8) if screen_size()[1] < SMALL_SCREEN_HEIGHT else (24, 40)
  label.setStyleSheet(f"background-color: #180000; color: white; font-size: {size}px; padding: {padding}px;")
  label.showFullScreen()
  app.exec_()


def show_raylib(message: str) -> None:
  try:
    import raylib_nb as rl
  except ImportError:
    import pyray as rl

  width, height = screen_size()
  rl.set_config_flags(rl.ConfigFlags.FLAG_FULLSCREEN_MODE)
  rl.init_window(width, height, "IQ.OS update failed")
  rl.set_target_fps(10)
  lines = message.splitlines()
  try:
    while not rl.window_should_close():
      rl.begin_drawing()
      rl.clear_background(rl.Color(24, 0, 0, 255))
      if height < SMALL_SCREEN_HEIGHT:
        left = top = 12
        size = (height - 2 * top) / (1.8 * max(1, len(lines)))
        widest = max((rl.measure_text_ex(rl.get_font_default(), line, size, 1).x for line in lines), default=0)
        size *= min(1.0, (width - 2 * left) / max(1.0, widest))
      else:
        left, top = 60, 120
        size = min(48, rl.get_screen_width() / 44, 960 / (1.8 * max(1, len(lines))))
      for index, line in enumerate(lines):
        rl.draw_text_ex(rl.get_font_default(), line, rl.Vector2(left, top + index * size * 1.8), size, 1, rl.WHITE)
      rl.end_drawing()
  finally:
    rl.close_window()


def main(argv: list[str]) -> None:
  if argv[1:] in (["not-starting"], ["going-back"]):
    message = not_starting_message(argv[0], argv[1] == "going-back")
  else:
    message = failure_message(argv[0], log_tail() if screen_size()[1] >= SMALL_SCREEN_HEIGHT else "", argv[1:] == ["too-old"])
  try:
    import PyQt5  # noqa: F401
  except ImportError:
    show_raylib(message)
  else:
    show_qt(message)


if __name__ == "__main__":
  main(sys.argv[1:])
