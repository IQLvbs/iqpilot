from collections.abc import Iterable
import random
import threading
import time
import raylib_nb as rl

from iqpilot.system.ui.lib.application import gui_app, FontWeight
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.system.ui.lib.text_measure import wrap_text
from iqpilot.system.ui.widgets import Widget

FALLBACK_MOTDS = ("Drive safely. Stay focused.",)
_BUNDLE_NAME = "iqpilot_hephaestusd_private"
_MODULE_NAME = "iqpilot_private.konn3kt.hephaestus.motd"


def _dongle_id() -> str | None:
  try:
    from iqpilot.common.params import Params
    return Params().get("DongleId", encoding="utf-8")
  except Exception:
    return None


def _clean_messages(messages: object) -> list[str]:
  if not isinstance(messages, Iterable) or isinstance(messages, (str, bytes)):
    return []
  return [message.strip() for message in messages if isinstance(message, str) and message.strip()]


def load_motds(dongle_id: str | None = None) -> list[str]:
  try:
    from iqpilot.system.proprietary_runtime._verified_import import import_verified_module
    module = import_verified_module(_BUNDLE_NAME, _MODULE_NAME)
    messages = module.messages_for_dongle(_dongle_id() if dongle_id is None else dongle_id)
    cleaned = _clean_messages(messages)
    if cleaned:
      return cleaned
  except Exception:
    pass
  return list(FALLBACK_MOTDS)


PANEL_BG    = rl.Color(34, 36, 42, 255)
PANEL_BORDER = rl.Color(255, 255, 255, 26)
TEAL_DIM    = rl.Color(16, 185, 169, 22)
TEXT_COLOR  = rl.Color(235, 235, 235, 255)
LABEL_COLOR = rl.Color(16, 185, 169, 255)


class InspireWidget(Widget):
    def __init__(self):
        super().__init__()
        self._messages: list[str] = []
        self._idx = 0
        self._current: str = "Drive safely. Stay focused."
        self._loading = False
        self._load_async()

    def _load_async(self):
        if self._loading:
            return
        self._loading = True

        def worker():
            deadline = time.monotonic() + 10.0
            while gui_app.frame < 3 and time.monotonic() < deadline:
                time.sleep(0.05)
            try:
                messages = load_motds()
                random.shuffle(messages)
            finally:
                self._loading = False
            if messages:
                self._messages = messages
                self._idx = 0

        threading.Thread(target=worker, name="inspire-motd", daemon=True).start()

    def _pick(self):
        if not self._messages:
            self._load_async()
        if self._messages:
            self._current = self._messages[self._idx % len(self._messages)]
            self._idx += 1

    def show_event(self):
        self._pick()

    def _render(self, rect: rl.Rectangle):
        rl.draw_rectangle_rounded(rect, 0.06, 24, PANEL_BG)
        rl.draw_rectangle_rounded_lines_ex(rect, 0.06, 24, 2, PANEL_BORDER)

        cx = rect.x + rect.width / 2
        cy = rect.y + rect.height / 2

        font = gui_app.font(FontWeight.MEDIUM)
        font_label = gui_app.font(FontWeight.BOLD)

        TEXT_FS = 52
        LABEL_FS = 24
        LABEL_H = 48
        max_w = int(rect.width - 80)

        wrapped = wrap_text(font, self._current, TEXT_FS, max_w)
        line_h = int(TEXT_FS * 1.3)
        total_text_h = len(wrapped) * line_h

        text_block_cy = cy - LABEL_H / 2
        text_y = text_block_cy - total_text_h / 2

        for i, line in enumerate(wrapped):
            lw = measure_text_cached(font, line, TEXT_FS).x
            rl.draw_text_ex(font, line,
                            rl.Vector2(int(cx - lw / 2), int(text_y + i * line_h)),
                            TEXT_FS, 0, TEXT_COLOR)

        label = "DAILY INSPIRATION"
        LABEL_SPACING = 3
        lw = measure_text_cached(font_label, label, LABEL_FS).x + len(label) * LABEL_SPACING
        label_x = int(cx - lw / 2)
        label_y = int(rect.y + rect.height - LABEL_H - 8)

        pill = rl.Rectangle(label_x - 20, label_y - 8, lw + 40, LABEL_FS + 16)
        rl.draw_rectangle_rounded(pill, 0.5, 12, TEAL_DIM)
        rl.draw_text_ex(font_label, label,
                        rl.Vector2(label_x, label_y),
                        LABEL_FS, LABEL_SPACING, LABEL_COLOR)
