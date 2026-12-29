#!/usr/bin/env python3
import os
import subprocess
import sys

NATIVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "talos", "ui", "onroad", "native", "iqonroad")
NATIVE_FALLBACK_CODES = (3, 5, 127)


def run_native(argv) -> bool:
  if not os.access(NATIVE, os.X_OK):
    return False
  mode = argv[1][2:] if len(argv) > 1 and argv[1] in ("--recover", "--format") else "user"
  assets = os.path.join(os.path.dirname(NATIVE), "..", "..", "..", "assets")
  try:
    code = subprocess.run([NATIVE, "--reset", mode, "--assets", assets], check=False).returncode
  except OSError:
    return False
  return code not in NATIVE_FALLBACK_CODES


if __name__ == "__main__" and run_native(sys.argv):
  sys.exit(0)

from iqpilot.system.ui.soft.install import install as _install_soft_ui
_install_soft_ui()

import threading
import time
import raylib_nb as rl
from enum import IntEnum
from iqpilot.system.hardware import PC
from iqpilot.system.ui.lib.application import gui_app, FontWeight, FONT_SCALE
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.widgets.button import Button, ButtonStyle, SmallButton, FullRoundedButton
from iqpilot.system.ui.widgets.label import gui_label, gui_text_box
from iqpilot.system.ui.widgets.slider import SmallSlider


FACTORY_RESET = "/usr/libexec/iqos/iq-factory-reset"
DRIVE_KEPT_CODE, REFUSED_CODE, AT_RISK_CODE, STOPPED_CODE, UNREADABLE_CODE = 7, 8, 9, 10, 11
IDENTITY_ACCEPTED = "/tmp/iq-reset-identity-accepted"


TIMEOUT = 3 * 60


CONFIRM_GUARD_MIN = 1.0


CONFIRM_GUARD_QUIET = 1.0


class ResetMode(IntEnum):
  USER_RESET = 0
  RECOVER = 1
  FORMAT = 2


class ResetScreen(Widget):
  def __init__(self, mode, states):
    super().__init__()
    self.states = states
    self._mode = mode
    self._previous_reset_state = None
    self._reset_state = states.NONE
    self._render_status = True
    self._identity_accepted = False
    self._data_unreadable = False

  def arm_after_quiet(self, control):
    self._start_mono = time.monotonic()
    self._last_touch_mono = self._start_mono
    self._confirm_armed = False
    control.set_enabled(lambda: self._confirm_armed)

  def _cancel_callback(self):
    self._render_status = False

  def _do_erase(self):
    if PC:
      return

    if self._identity_accepted:
      open(IDENTITY_ACCEPTED, "w").close()
    code = subprocess.run(["sudo", "-n", FACTORY_RESET], check=False).returncode
    if code == DRIVE_KEPT_CODE:
      self._reset_state = self.states.DRIVE_KEPT
    elif code == REFUSED_CODE:
      self._refuse(self.states.REFUSED)
    elif code == UNREADABLE_CODE:
      self._data_unreadable = True
      self._refuse(self.states.REFUSED)
    elif code == STOPPED_CODE:
      self._refuse(self.states.STOPPED)
    elif code == AT_RISK_CODE:
      self._ask_again()
    elif code != 0:
      self._reset_state = self.states.FAILED

  def _refuse(self, state):
    self._reset_state = state

  def _ask_again(self):
    self._start_mono = time.monotonic()
    self._last_touch_mono = self._start_mono
    self._confirm_armed = False
    self._reset_state = self.states.AT_RISK

  def _closes_only(self) -> bool:
    return self._reset_state in (self.states.REFUSED, self.states.STOPPED)

  def _ended(self) -> bool:
    return self._closes_only() or self._reset_state in (self.states.FAILED, self.states.DRIVE_KEPT)

  def _accept_risk(self) -> bool:
    if self._reset_state != self.states.AT_RISK:
      return False
    self._identity_accepted = True
    self.start_reset()
    return True

  def start_reset(self):
    self._reset_state = self.states.RESETTING
    threading.Timer(0.1, self._do_erase).start()

  def _update_state(self):
    now = time.monotonic()
    if rl.is_mouse_button_down(rl.MouseButton.MOUSE_BUTTON_LEFT):
      self._last_touch_mono = now
    if not self._confirm_armed and (now - self._start_mono) > CONFIRM_GUARD_MIN \
        and (now - self._last_touch_mono) > CONFIRM_GUARD_QUIET:
      self._confirm_armed = True

    if self._reset_state != self._previous_reset_state:
      self._previous_reset_state = self._reset_state
      self._timeout_st = time.monotonic()
    elif self._reset_state != self.states.RESETTING and (time.monotonic() - self._timeout_st) > TIMEOUT:
      exit(int(self._reset_state == self.states.AT_RISK))


def run_reset(screen, layout):
  option = sys.argv[1] if len(sys.argv) > 1 else ""
  mode = {"--recover": ResetMode.RECOVER, "--format": ResetMode.FORMAT}.get(option, ResetMode.USER_RESET)
  gui_app.init_window("System Reset", 20)
  reset = screen(mode)
  if mode == ResetMode.FORMAT:
    reset.start_reset()

  for should_render in gui_app.render():
    if should_render and not reset.render(layout(gui_app.width, gui_app.height)):
      break


class TiciResetState(IntEnum):
  NONE = 0
  CONFIRM = 1
  RESETTING = 2
  FAILED = 3
  REFUSED = 4
  DRIVE_KEPT = 5
  AT_RISK = 6
  STOPPED = 7


class TiciReset(ResetScreen):
  def _refuse(self, state):
    self._cancel_button.set_text("Close")
    super()._refuse(state)

  def __init__(self, mode):
    super().__init__(mode, TiciResetState)
    self._cancel_button = Button("Cancel", self._cancel_callback)
    self._confirm_button = Button("Confirm", self._confirm, button_style=ButtonStyle.PRIMARY)
    self._reboot_button = Button("Reboot", lambda: subprocess.run(["sudo", "-n", "reboot"], check=False))
    self.arm_after_quiet(self._confirm_button)

  def _render(self, rect: rl.Rectangle):
    label_rect = rl.Rectangle(rect.x + 140, rect.y, rect.width - 280, 100 * FONT_SCALE)
    gui_label(label_rect, "System Reset", 100, font_weight=FontWeight.BOLD)

    text_rect = rl.Rectangle(rect.x + 140, rect.y + 140, rect.width - 280, rect.height - 90 - 100 * FONT_SCALE)
    gui_text_box(text_rect, self._get_body_text(), 90)

    button_height = 160
    button_spacing = 50
    button_top = rect.y + rect.height - button_height
    button_width = (rect.width - button_spacing) / 2.0

    if self._reset_state != TiciResetState.RESETTING:
      if self._closes_only():
        self._cancel_button.render(rl.Rectangle(rect.x, button_top, rect.width, button_height))
      elif self._ended():
        self._reboot_button.render(rl.Rectangle(rect.x, button_top, rect.width, button_height))
      else:
        if self._mode == ResetMode.RECOVER:
          self._reboot_button.render(rl.Rectangle(rect.x, button_top, button_width, button_height))
        elif self._mode == ResetMode.USER_RESET or self._reset_state == TiciResetState.AT_RISK:
          self._cancel_button.render(rl.Rectangle(rect.x, button_top, button_width, button_height))
        self._confirm_button.render(rl.Rectangle(rect.x + button_width + 50, button_top, button_width, button_height))

    return self._render_status

  def _confirm(self):
    if self._accept_risk():
      return
    if self._reset_state == TiciResetState.CONFIRM:
      self.start_reset()
    else:
      self._reset_state = TiciResetState.CONFIRM

  def _get_body_text(self):
    if self._reset_state == TiciResetState.CONFIRM:
      return "Are you sure you want to reset your device? After the reset it needs the internet once before it can drive."
    if self._reset_state == TiciResetState.RESETTING:
      return "Resetting device...\nThis may take up to a minute."
    if self._reset_state == TiciResetState.FAILED:
      return "Reset failed. Reboot to try again."
    if self._reset_state == TiciResetState.REFUSED:
      if self._data_unreadable:
        return "This device can't be reset yet. Nothing was erased. Contact support for help."
      return "This device can't be reset yet. It goes on working as before. Contact support for help."
    if self._reset_state == TiciResetState.STOPPED:
      return "The reset stopped halfway. Some data is already erased and the rest can't be erased yet. Contact support for help."
    if self._reset_state == TiciResetState.AT_RISK:
      return "The identity key could not be checked. Erasing may lose this device's identity for good. Confirm only if you accept that."
    if self._reset_state == TiciResetState.DRIVE_KEPT:
      return "Your device was reset, but the second drive could NOT be erased and may still hold recordings."
    if self._mode == ResetMode.RECOVER:
      return "Unable to mount data partition. Partition may be corrupted. Press confirm to erase and reset your device."
    if not self._confirm_armed and self._reset_state == TiciResetState.NONE:
      return "System reset triggered. Stop touching the screen, then press confirm to erase all content and settings. Press cancel to resume boot."
    return "System reset triggered. Press confirm to erase all content and settings. Press cancel to resume boot."


class MiciResetState(IntEnum):
  NONE = 0
  RESETTING = 1
  FAILED = 2
  REFUSED = 3
  DRIVE_KEPT = 4
  AT_RISK = 5
  STOPPED = 6


class MiciReset(ResetScreen):
  def _refuse(self, state):
    self._reboot_button.set_text("close")
    self._reboot_button.set_click_callback(self._cancel_callback)
    super()._refuse(state)

  def _ask_again(self):
    self._confirm_slider.reset()
    super()._ask_again()

  def __init__(self, mode):
    super().__init__(mode, MiciResetState)
    self._cancel_button = SmallButton("cancel")
    self._cancel_button.set_click_callback(self._do_reboot if mode == ResetMode.RECOVER else self._cancel_callback)

    self._reboot_button = FullRoundedButton("reboot")
    self._reboot_button.set_click_callback(self._do_reboot)

    self._confirm_slider = SmallSlider("reset", self._confirm)

    self.arm_after_quiet(self._confirm_slider)

  def _do_reboot(self):
    if PC:
      return

    subprocess.run(["sudo", "-n", "reboot"], check=False)

  def _render(self, rect: rl.Rectangle):
    label_rect = rl.Rectangle(rect.x + 8, rect.y + 8, rect.width, 50)
    gui_label(label_rect, "factory reset", 48, font_weight=FontWeight.BOLD,
              color=rl.Color(255, 255, 255, int(255 * 0.9)))

    text_rect = rl.Rectangle(rect.x + 8, rect.y + 56, rect.width - 8 * 2, rect.height - 80)
    gui_text_box(text_rect, self._get_body_text(), 36, font_weight=FontWeight.ROMAN, line_scale=0.9)

    if self._reset_state != MiciResetState.RESETTING:
      self._cancel_button.set_opacity(1.0 - self._confirm_slider.slider_percentage)
      self._cancel_button.set_visible(self._confirm_slider.slider_percentage < 0.8)

      if self._mode == ResetMode.RECOVER and not self._ended():
        self._cancel_button.set_text("reboot")
        self._cancel_button.render(rl.Rectangle(
          rect.x + 8,
          rect.y + rect.height - self._cancel_button.rect.height,
          self._cancel_button.rect.width,
          self._cancel_button.rect.height))
      elif (self._mode == ResetMode.USER_RESET or self._reset_state == MiciResetState.AT_RISK) and not self._ended():
        self._cancel_button.render(rl.Rectangle(
          rect.x + 8,
          rect.y + rect.height - self._cancel_button.rect.height,
          self._cancel_button.rect.width,
          self._cancel_button.rect.height))

      if not self._ended():
        self._confirm_slider.render(rl.Rectangle(
          rect.x + rect.width - self._confirm_slider.rect.width,
          rect.y + rect.height - self._confirm_slider.rect.height,
          self._confirm_slider.rect.width,
          self._confirm_slider.rect.height))
      else:
        self._reboot_button.render(rl.Rectangle(
          rect.x + 8,
          rect.y + rect.height - self._reboot_button.rect.height,
          self._reboot_button.rect.width,
          self._reboot_button.rect.height))

    return self._render_status

  def _confirm(self):
    if not self._accept_risk():
      self.start_reset()

  def _get_body_text(self):
    if self._reset_state == MiciResetState.RESETTING:
      return "Resetting device... This may take up to a minute."
    if self._reset_state == MiciResetState.FAILED:
      return "Reset failed. Reboot to try again."
    if self._reset_state == MiciResetState.REFUSED:
      if self._data_unreadable:
        return "Can't reset yet. Nothing was erased. Get support."
      return "Can't reset yet. Device works. Support can help."
    if self._reset_state == MiciResetState.STOPPED:
      return "Reset stopped halfway. Some data is gone. Get support."
    if self._reset_state == MiciResetState.AT_RISK:
      return "Erasing may lose this device's identity for good."
    if self._reset_state == MiciResetState.DRIVE_KEPT:
      return "Second drive NOT erased. It may hold recordings."
    if self._mode == ResetMode.RECOVER:
      return "Unable to mount data partition. It may be corrupted."
    if not self._confirm_armed:
      return "Stop touching, then slide to erase everything."
    return "Erases everything. Driving then needs internet once."


def main():
  if gui_app.big_ui():
    run_reset(TiciReset, lambda width, height: rl.Rectangle(45, 200, width - 90, height - 245))
  else:
    run_reset(MiciReset, lambda width, height: rl.Rectangle(0, 0, width, height))


if __name__ == "__main__":
  main()
