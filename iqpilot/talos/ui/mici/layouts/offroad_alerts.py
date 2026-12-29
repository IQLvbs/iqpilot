import math
import raylib_nb as rl
import re
import time
from enum import IntEnum
from iqpilot.common.params import Params
from iqpilot.talos.talosd.offroad_alert_table import OFFROAD_ALERTS
from iqpilot.system.ui.widgets import Widget
from iqpilot.system.ui.widgets.label import UnifiedLabel
from iqpilot.system.ui.widgets.scroller import Scroller
from iqpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment, TextAlignmentVertical
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.power_request import request_install

REFRESH_INTERVAL = 5.0


class AlertSize(IntEnum):
  SMALL = 0
  MEDIUM = 1
  BIG = 2


class AlertItem(Widget):
  ALERT_WIDTH = 520
  ALERT_HEIGHT_SMALL = 212
  ALERT_HEIGHT_MED = 240
  ALERT_HEIGHT_BIG = 324
  ALERT_PADDING = 28
  ICON_SIZE = 64
  ICON_MARGIN = 12
  TEXT_COLOR = rl.Color(255, 255, 255, int(255 * 0.9))
  TITLE_BODY_SPACING = 24

  def __init__(self, key: str, severity: int):
    super().__init__()
    self.key = key
    self.text = ""
    self.severity = severity
    self.visible = False

    self._bg_small = gui_app.texture("icons_mici/offroad_alerts/small_alert.png", self.ALERT_WIDTH, self.ALERT_HEIGHT_SMALL)
    self._bg_small_pressed = gui_app.texture("icons_mici/offroad_alerts/small_alert_pressed.png", self.ALERT_WIDTH, self.ALERT_HEIGHT_SMALL)
    self._bg_medium = gui_app.texture("icons_mici/offroad_alerts/medium_alert.png", self.ALERT_WIDTH, self.ALERT_HEIGHT_MED)
    self._bg_medium_pressed = gui_app.texture("icons_mici/offroad_alerts/medium_alert_pressed.png", self.ALERT_WIDTH, self.ALERT_HEIGHT_MED)
    self._bg_big = gui_app.texture("icons_mici/offroad_alerts/big_alert.png", self.ALERT_WIDTH, self.ALERT_HEIGHT_BIG)
    self._bg_big_pressed = gui_app.texture("icons_mici/offroad_alerts/big_alert_pressed.png", self.ALERT_WIDTH, self.ALERT_HEIGHT_BIG)

    self._icon_orange = gui_app.texture("icons_mici/offroad_alerts/orange_warning.png", self.ICON_SIZE, self.ICON_SIZE)
    self._icon_red = gui_app.texture("icons_mici/offroad_alerts/red_warning.png", self.ICON_SIZE, self.ICON_SIZE)
    self._icon_green = gui_app.texture("icons_mici/offroad_alerts/green_wheel.png", self.ICON_SIZE, self.ICON_SIZE)

    self._title_label = UnifiedLabel(text="", font_size=32, font_weight=FontWeight.SEMI_BOLD, text_color=self.TEXT_COLOR,
                                     alignment=TextAlignment.LEFT,
                                     alignment_vertical=TextAlignmentVertical.TOP, line_height=0.95)

    self._body_label = UnifiedLabel(text="", font_size=28, font_weight=FontWeight.ROMAN, text_color=self.TEXT_COLOR,
                                    alignment=TextAlignment.LEFT,
                                    alignment_vertical=TextAlignmentVertical.BOTTOM, line_height=0.95)

    self._title_text = ""
    self._body_text = ""
    self._alert_size = AlertSize.SMALL

    self._update_content()

  def _split_text(self, text: str) -> tuple[str, str]:
    match = re.search(r'[.!?](?:\s+|$)', text)
    if match:
      title = text[:match.start()].strip()
      body = text[match.end():].strip()
      return title, body
    else:
      return "", text

  def _update_content(self):
    if not self.visible or not self.text:
      self.set_visible(False)
      return

    self.set_visible(True)

    self._title_text, self._body_text = self._split_text(self.text)

    title_width = self.ALERT_WIDTH - (self.ALERT_PADDING * 2) - self.ICON_SIZE - self.ICON_MARGIN
    body_width = self.ALERT_WIDTH - (self.ALERT_PADDING * 2)

    self._title_label.set_text(self._title_text)
    self._body_label.set_text(self._body_text)

    title_height = self._title_label.get_content_height(title_width) if self._title_text else 0
    body_height = self._body_label.get_content_height(body_width) if self._body_text else 0
    spacing = self.TITLE_BODY_SPACING if (self._title_text and self._body_text) else 0
    header_height = max(title_height + spacing, self.ICON_SIZE)
    total_text_height = header_height + body_height

    min_height_with_padding = total_text_height + (self.ALERT_PADDING * 2)
    if min_height_with_padding > self.ALERT_HEIGHT_MED:
      self._alert_size = AlertSize.BIG
      height = max(self.ALERT_HEIGHT_BIG, math.ceil(min_height_with_padding))
    elif min_height_with_padding > self.ALERT_HEIGHT_SMALL:
      self._alert_size = AlertSize.MEDIUM
      height = self.ALERT_HEIGHT_MED
    else:
      self._alert_size = AlertSize.SMALL
      height = self.ALERT_HEIGHT_SMALL

    self.set_rect(rl.Rectangle(0, 0, self.ALERT_WIDTH, height))

  def _draw_background(self):
    if self._alert_size == AlertSize.BIG:
      bg_texture = self._bg_big_pressed if self.is_pressed else self._bg_big
    elif self._alert_size == AlertSize.MEDIUM:
      bg_texture = self._bg_medium_pressed if self.is_pressed else self._bg_medium
    else:
      bg_texture = self._bg_small_pressed if self.is_pressed else self._bg_small

    x, y = int(self._rect.x), int(self._rect.y)
    extra = int(self._rect.height) - self.ALERT_HEIGHT_BIG
    if extra <= 0:
      rl.draw_texture(bg_texture, x, y, rl.WHITE)
    else:
      # Repeat only the straight sides so the rounded ends keep their shape.
      edge = 64
      offset = 0
      top = 0
      while True:
        bottom = offset + self.ALERT_HEIGHT_BIG - (edge if offset < extra else 0)
        rl.begin_scissor_mode(x, y + top, self.ALERT_WIDTH, bottom - top)
        rl.draw_texture(bg_texture, x, y + offset, rl.WHITE)
        rl.end_scissor_mode()
        if offset == extra:
          break
        top = bottom
        offset = min(extra, top - edge)

  def _render(self, _):
    if not self.visible or not self.text:
      return

    self._draw_background()
    title_width = self.ALERT_WIDTH - (self.ALERT_PADDING * 2) - self.ICON_SIZE - self.ICON_MARGIN
    body_width = self.ALERT_WIDTH - (self.ALERT_PADDING * 2)
    text_x = self._rect.x + self.ALERT_PADDING
    text_y = self._rect.y + self.ALERT_PADDING

    if self._title_text:
      title_rect = rl.Rectangle(
        text_x,
        text_y,
        title_width,
        self._title_label.get_content_height(title_width),
      )
      self._title_label.render(title_rect)
      text_y += title_rect.height + self.TITLE_BODY_SPACING

    if self._body_text:
      body_rect = rl.Rectangle(
        text_x,
        text_y,
        body_width,
        self._rect.height - text_y + self._rect.y - self.ALERT_PADDING,
      )
      self._body_label.render(body_rect)

    if self.severity == -1:
      icon_texture = self._icon_green
    elif self.severity > 0:
      icon_texture = self._icon_red
    else:
      icon_texture = self._icon_orange
    icon_x = self._rect.x + self.ALERT_WIDTH - self.ALERT_PADDING - self.ICON_SIZE
    icon_y = self._rect.y + self.ALERT_PADDING
    rl.draw_texture(icon_texture, int(icon_x), int(icon_y), rl.WHITE)


class MiciOffroadAlerts(Widget):

  def __init__(self):
    super().__init__()
    self.params = Params()
    self._last_refresh = 0.0

    self._scroller = Scroller([], horizontal=False, spacing=12, pad_start=0, pad_end=0, snap_items=False)

    self._empty_label = UnifiedLabel(tr("no alerts"), 65, FontWeight.DISPLAY, rl.WHITE,
                                     alignment=TextAlignment.CENTER,
                                     alignment_vertical=TextAlignmentVertical.MIDDLE)

    update_alert_item = AlertItem("UpdateAvailable", -1)
    update_alert_item.set_click_callback(lambda: request_install(self.params))
    self._scroller.add_widget(update_alert_item)

    for key, config in sorted(OFFROAD_ALERTS.items(), key=lambda x: x[1].get("severity", 0), reverse=True):
      self._scroller.add_widget(AlertItem(key, config.get("severity", 0)))

  def active_alerts(self) -> int:
    return sum(alert.visible for alert in self._scroller.items)

  def refresh(self) -> int:
    active_count = 0

    update_available = self.params.get_bool("UpdateAvailable")
    update_alert = next((alert for alert in self._scroller.items if alert.key == "UpdateAvailable"), None)

    if update_alert:
      if update_available:
        version_string = ""

        new_desc = self.params.get("UpdaterNewDescription") or ""
        if new_desc:
          parts = new_desc.split(" / ")
          if len(parts) > 3:
            version, date = parts[0], parts[3]
            version_string = f"\nIQ.Pilot {version}, {date}\n"

        update_alert.text = f"Update available {version_string}. Click to update."
        update_alert.visible = True
        active_count += 1
      else:
        update_alert.text = ""
        update_alert.visible = False

    for alert in self._scroller.items:
      if alert.key == "UpdateAvailable":
        continue

      text = ""
      alert_json = self.params.get(alert.key)

      if alert_json:
        text = alert_json.get("text", "").replace("%1", alert_json.get("extra", ""))

      alert.text = text
      alert.visible = bool(text)

      if alert.visible:
        active_count += 1

    for alert_item in self._scroller.items:
      alert_item._update_content()

    return active_count

  def show_event(self):
    self._scroller.show_event()
    self._last_refresh = time.monotonic()
    self.refresh()

  def _update_state(self):
    current_time = time.monotonic()
    if current_time - self._last_refresh >= REFRESH_INTERVAL:
      self.refresh()
      self._last_refresh = current_time

  def _render(self, rect: rl.Rectangle):
    if self.active_alerts() == 0:
      self._empty_label.render(rect)
    else:
      self._scroller.render(rect)
