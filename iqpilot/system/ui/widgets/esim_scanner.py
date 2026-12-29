import numpy as np
import raylib_nb as rl

from iqpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.text_measure import wrap_text
from iqpilot.system.ui.widgets import DialogResult, NavWidget
from iqpilot.system.ui.widgets.label import gui_label
from iqpilot.talos.ui.ui_state import ui_state, device
from iqpilot.system.hardware.tici.qr_decode import decode_qr, stable_code_key, validate_lpa_activation_code

if gui_app.big_ui():
  from iqpilot.talos.ui.onroad.driver_camera_dialog import DriverCameraDialog
else:
  from iqpilot.talos.ui.mici.onroad.driver_camera_dialog import DriverCameraDialog


class EsimQrScannerDialog(NavWidget):
  REQUIRED_MATCH_FRAMES = 3
  DECODE_EVERY_N_FRAMES = 3
  NO_CAMERA_MESSAGE_DELAY_SEC = 3.0

  def __init__(self):
    super().__init__()
    self._is_big_ui = gui_app.big_ui()
    self._camera = DriverCameraDialog(in_scanner=True) if self._is_big_ui else DriverCameraDialog(no_escape=True, in_scanner=True)
    self._candidate_key = ""
    self._candidate_count = 0
    self.code: str | None = None
    self._status = tr("Point the driver camera at a carrier eSIM QR code (LPA:...)")
    self._frame_count = 0
    self._no_camera_elapsed_sec = 0.0
    self._result = DialogResult.NO_ACTION

    self.set_back_callback(lambda: setattr(self, "_result", DialogResult.CANCEL))

  def _get_frame(self):
    return self._camera.frame if self._is_big_ui else self._camera._camera_view.frame

  def show_event(self):
    super().show_event()
    self._camera.show_event()
    ui_state.params.put_bool_nonblocking("IsDriverViewEnabled", True)
    device.set_override_interactive_timeout(300)
    self._no_camera_elapsed_sec = 0.0

  def hide_event(self):
    super().hide_event()
    ui_state.params.put_bool("IsDriverViewEnabled", False)
    device.set_override_interactive_timeout(None)
    self._camera.hide_event()

  def _update_state(self):
    super()._update_state()
    if device.awake and not ui_state.params.get_bool("IsDriverViewEnabled"):
      ui_state.params.put_bool_nonblocking("IsDriverViewEnabled", True)
    self._frame_count += 1

    frame = self._get_frame()
    if frame is None:
      self._no_camera_elapsed_sec += 1.0 / gui_app.target_fps
      if self._no_camera_elapsed_sec >= self.NO_CAMERA_MESSAGE_DELAY_SEC:
        self._status = tr("Waiting for driver camera. Use the carrier eSIM QR code or enter the LPA code manually.")
      return

    self._no_camera_elapsed_sec = 0.0
    if frame is None or (self._frame_count % self.DECODE_EVERY_N_FRAMES != 0):
      return

    try:
      y = np.frombuffer(frame.data[:frame.uv_offset], dtype=np.uint8).reshape((-1, frame.stride))[:frame.height, :frame.width]
    except Exception:
      return

    codes = decode_qr(y)
    if not codes:
      self._candidate_key = ""
      self._candidate_count = 0
      self._status = tr("No QR detected")
      return

    valid_payload = ""
    validation_error = ""
    for payload in codes:
      valid, err = validate_lpa_activation_code(payload)
      if valid:
        valid_payload = payload
        break
      validation_error = err

    if not valid_payload:
      self._candidate_key = ""
      self._candidate_count = 0
      self._status = tr(validation_error) if validation_error else tr("Invalid QR code")
      return

    key = stable_code_key(valid_payload)
    if key == self._candidate_key:
      self._candidate_count += 1
    else:
      self._candidate_key = key
      self._candidate_count = 1

    if self._candidate_count >= self.REQUIRED_MATCH_FRAMES:
      self.code = valid_payload
      self._status = tr("QR accepted")
      self._result = DialogResult.CONFIRM
    else:
      self._status = tr("Hold steady...")

  def _render(self, rect: rl.Rectangle):
    self._camera.render(rect)

    big = gui_app.big_ui()
    font_size = 50 if big else 30
    step = font_size * 6 // 5
    width = rect.width - 80
    if self._get_frame() is not None:
      for i, line in enumerate(wrap_text(gui_app.font(FontWeight.MEDIUM), self._status, font_size, int(width))):
        gui_label(rl.Rectangle(rect.x + 40, rect.y + 40 + i * step, width, 90), line, font_size=font_size,
                  font_weight=FontWeight.MEDIUM, alignment=TextAlignment.LEFT)
    elif self._no_camera_elapsed_sec >= self.NO_CAMERA_MESSAGE_DELAY_SEC:
      lines = wrap_text(gui_app.font(FontWeight.MEDIUM), self._status, font_size, int(width))
      top = rect.y + (rect.height - len(lines) * step) / 2
      for i, line in enumerate(lines):
        gui_label(rl.Rectangle(rect.x + 40, top + i * step, width, step), line, font_size=font_size,
                  font_weight=FontWeight.MEDIUM, alignment=TextAlignment.CENTER)
    else:
      gui_label(rect, tr("camera starting"), font_size=72 if big else 44, font_weight=FontWeight.BOLD, alignment=TextAlignment.CENTER)

    return self._result
