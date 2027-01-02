"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from functools import lru_cache
from collections.abc import Callable
from iqpilot.talos.ui.widgets.screen_header import ScreenHeader, HEADER_HEIGHT
import threading
import time
import raylib_nb as rl

from iqpilot.common.api import Api, api_get
from iqpilot.common.constants import CV
from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog
from iqpilot.common.time_helpers import system_time_valid
from iqpilot.talos.ui.ui_state import ui_state, device
from iqpilot.konn3kt.registration import UNREGISTERED_DONGLE_ID
from iqpilot.system.ui.lib.application import gui_app, FontWeight, FONT_SCALE
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.system.ui.widgets import Widget
from iqpilot.common.realtime import config_background_thread

TOKEN_EXPIRY_HOURS = 2


@lru_cache(maxsize=1)
def _get_token(dongle_id: str, t: int):
  if not system_time_valid():
    raise RuntimeError("System time is not valid, cannot generate token")

  return Api(dongle_id).get_token(expiry_hours=TOKEN_EXPIRY_HOURS)


def get_token(dongle_id: str):
  return _get_token(dongle_id, int(time.monotonic() / (TOKEN_EXPIRY_HOURS / 2 * 60 * 60)))


_STATS_PARAM = "ApiCache_DriveStats"
_POLL_SECONDS = 30

class _DriveStatsSource:
  def __init__(self):
    self._params = Params()
    self._http = None
    self.snapshot = self._params.get(_STATS_PARAM) or {}
    self._alive = True
    self._worker = threading.Thread(target=self._poll, daemon=True)
    self._worker.start()

  def close(self) -> None:
    self._alive = False
    try:
      if self._worker.is_alive():
        self._worker.join(timeout=1.0)
    except Exception:
      pass

  def _poll(self) -> None:
    config_background_thread()
    while self._alive:
      if not ui_state.started and device._awake:
        self._pull_once()
      time.sleep(_POLL_SECONDS)

  def _pull_once(self) -> None:
    try:
      dongle_id = self._params.get("DongleId")
      if not dongle_id or dongle_id == UNREGISTERED_DONGLE_ID:
        return
      if not system_time_valid():
        return
      if self._http is None:
        import requests
        self._http = requests.Session()
      resp = api_get(f"v1.1/devices/{dongle_id}/stats", access_token=get_token(dongle_id), session=self._http)
      if resp.status_code == 200:
        payload = resp.json()
        self.snapshot = payload
        self._params.put(_STATS_PARAM, payload)
    except Exception as e:
      cloudlog.error(f"Failed to fetch drive stats: {e}")


class TripsLayout(Widget):
  PARAM_KEY = _STATS_PARAM
  UPDATE_INTERVAL = _POLL_SECONDS

  _CARD_FILL = rl.Color(38, 40, 46, 255)
  _CARD_EDGE = rl.Color(255, 255, 255, 18)
  _ACCENT = rl.Color(30, 200, 168, 255)
  _UNIT = rl.WHITE
  _RULE = rl.Color(255, 255, 255, 16)

  def __init__(self):
    super().__init__()
    self._params = Params()
    self._source = _DriveStatsSource()
    self._ic_drives = gui_app.texture("icons_mici/wheel.png", 64, 64, keep_aspect_ratio=True)
    self._ic_distance = gui_app.texture("icons/road.png", 88, 64, keep_aspect_ratio=True)
    self._ic_hours = gui_app.texture("icons/clock.png", 64, 64, keep_aspect_ratio=True)

  def __del__(self):
    self._source.close()

  def _columns(self, bucket: dict, is_metric: bool):
    routes = int(bucket.get("routes", 0))
    distance = bucket.get("distance", 0)
    distance_val = int(distance * CV.MPH_TO_KPH) if is_metric else int(distance)
    hours = int(bucket.get("minutes", 0) / 60)
    dist_unit = tr("KM") if is_metric else tr("Miles")
    return (
      (self._ic_drives, str(routes), tr("Drives")),
      (self._ic_distance, str(distance_val), dist_unit),
      (self._ic_hours, str(hours), tr("Hours")),
    )

  def _paint_card(self, x, y, width, height, title, columns) -> None:
    card = rl.Rectangle(x, y, width, height)
    rl.draw_rectangle_rounded(card, 0.10, 20, self._CARD_FILL)
    rl.draw_rectangle_rounded_lines_ex(card, 0.10, 20, 2, self._CARD_EDGE)
    pad = 44
    label_y = y + 36
    title_size = 38 * FONT_SCALE
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), title,
                    rl.Vector2(x + pad, label_y), title_size, 4, self._ACCENT)
    col_width = width / 3
    content_top = label_y + title_size + 20
    content_bottom = y + height - 30
    number_font = gui_app.font(FontWeight.BOLD)
    unit_font = gui_app.font(FontWeight.MEDIUM)
    number_size = 84 * FONT_SCALE
    unit_size = 36 * FONT_SCALE
    unit_spacing = 2.0
    icon_gap = 16
    num_gap = 14
    for i in (1, 2):
      dx = x + col_width * i
      rl.draw_line_ex(rl.Vector2(dx, content_top + 4), rl.Vector2(dx, content_bottom - 4), 1, self._RULE)

    for idx, (icon, value, unit) in enumerate(columns):
      center_x = x + col_width * idx + col_width / 2
      unit = unit.upper()
      val_w = measure_text_cached(number_font, value, int(number_size)).x
      unit_w = measure_text_cached(unit_font, unit, int(unit_size)).x + unit_spacing * max(0, len(unit) - 1)
      block_h = icon.height + icon_gap + number_size + num_gap + unit_size
      start_y = content_top + max(0.0, (content_bottom - content_top - block_h) / 2)
      rl.draw_texture(icon, int(center_x - icon.width / 2), int(start_y), self._ACCENT)
      num_y = start_y + icon.height + icon_gap
      rl.draw_text_ex(number_font, value, rl.Vector2(center_x - val_w / 2, num_y), number_size, 0, rl.WHITE)
      unit_y = num_y + number_size + num_gap
      rl.draw_text_ex(unit_font, unit, rl.Vector2(center_x - unit_w / 2, unit_y), unit_size, unit_spacing, self._UNIT)

  def _render(self, rect: rl.Rectangle):
    is_metric = self._params.get_bool("IsMetric")
    stats = self._source.snapshot
    spacing = 28
    card_height = (rect.height - spacing) / 2

    self._paint_card(rect.x, rect.y, rect.width, card_height, tr("ALL TIME"),
                     self._columns(stats.get("all", {}), is_metric))
    self._paint_card(rect.x, rect.y + card_height + spacing, rect.width, card_height, tr("PAST WEEK"),
                     self._columns(stats.get("week", {}), is_metric))
    return -1


MARGIN = 40
SPACING = 25


class StatsLayout(Widget):

  def __init__(self):
    super().__init__()
    self._header = self._child(ScreenHeader(lambda: tr("Stats")))
    self._trips = self._child(TripsLayout())

  def set_on_back(self, cb: Callable[[], None]) -> None:
    self._header.set_on_back(cb)

  def _render(self, rect: rl.Rectangle):
    header_rect = rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - 2 * MARGIN, HEADER_HEIGHT)
    self._header.render(header_rect)

    content_y = header_rect.y + HEADER_HEIGHT + SPACING
    content_rect = rl.Rectangle(
      rect.x + MARGIN, content_y, rect.width - 2 * MARGIN, rect.y + rect.height - content_y - MARGIN
    )
    self._trips.render(content_rect)
