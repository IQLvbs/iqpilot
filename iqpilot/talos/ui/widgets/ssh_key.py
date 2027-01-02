"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import raylib_nb as rl
import threading
from types import ModuleType
from collections.abc import Callable
from enum import Enum

from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.ui.lib.application import gui_app, FontWeight
from iqpilot.system.ui.lib.multilang import tr, tr_noop
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.system.ui.widgets import DialogResult
from iqpilot.system.ui.widgets.button import Button, ButtonStyle
from iqpilot.system.ui.widgets.confirm_dialog import alert_dialog
from iqpilot.system.ui.widgets.keyboard import Keyboard
from iqpilot.system.ui.widgets.list_view import (
  ItemAction,
  ListItem,
  BUTTON_HEIGHT,
  BUTTON_BORDER_RADIUS,
  BUTTON_FONT_SIZE,
  BUTTON_WIDTH,
)

VALUE_FONT_SIZE = 48


def _fetch_and_store_ssh_key(params: Params, username: str, timeout: int, http: ModuleType) -> str | None:
  try:
    response = http.get(f"https://github.com/{username}.keys", timeout=timeout)
    response.raise_for_status()
    keys = response.text.strip()
    if not keys:
      return tr("No SSH keys found for user '{}'").format(username)
    params.put("GithubUsername", username)
    params.put("GithubSshKeys", keys)
  except http.exceptions.Timeout:
    return tr("Request timed out")
  except http.exceptions.HTTPError as e:
    status = e.response.status_code if e.response is not None else None
    if status == 404:
      return tr("No SSH keys found for user '{}'").format(username)
    cloudlog.exception("SSH key fetch HTTP error")
    return tr("GitHub error ({}) fetching keys").format(status or "?")
  except http.exceptions.SSLError:
    cloudlog.exception("SSH key fetch SSL error")
    return tr("Couldn't verify GitHub - check device time")
  except http.exceptions.ConnectionError:
    cloudlog.exception("SSH key fetch connection error")
    return tr("Couldn't reach GitHub - check connection")
  except Exception:
    cloudlog.exception("SSH key fetch failed")
    return tr("Couldn't fetch SSH keys - see logs")
  return None


class SshKeyFetcher:
  HTTP_TIMEOUT = 15

  def __init__(self, params: Params):
    self._params = params
    self._on_response: Callable[[str | None], None] | None = None
    self._done: bool = False
    self._error: str | None = None

  def fetch(self, username: str, on_response: Callable[[str | None], None]):
    self._error = None
    self._on_response = on_response
    threading.Thread(target=self._fetch_thread, args=(username,), daemon=True).start()

  def update(self):
    if not self._done:
      return
    self._done = False
    if self._error is not None:
      self.clear()
    if self._on_response:
      self._on_response(self._error)

  def clear(self):
    self._params.remove("GithubUsername")
    self._params.remove("GithubSshKeys")

  def _fetch_thread(self, username: str):
    import requests
    try:
      error = _fetch_and_store_ssh_key(self._params, username, self.HTTP_TIMEOUT, requests)
      if error is not None:
        self._error = error
    finally:
      self._done = True


class SshKeyActionState(Enum):
  LOADING = tr_noop("LOADING")
  ADD = tr_noop("ADD")
  REMOVE = tr_noop("REMOVE")


class SshKeyAction(ItemAction):
  HTTP_TIMEOUT = 15
  MAX_WIDTH = 500

  def __init__(self):
    super().__init__(self.MAX_WIDTH, True)

    self._keyboard = Keyboard(min_text_size=1)
    self._params = Params()
    self._error_message: str = ""
    self._text_font = gui_app.font(FontWeight.NORMAL)
    self._button = Button("", click_callback=self._handle_button_click, button_style=ButtonStyle.LIST_ACTION,
                          border_radius=BUTTON_BORDER_RADIUS, font_size=BUTTON_FONT_SIZE)

    self._refresh_state()

  def set_touch_valid_callback(self, touch_callback: Callable[[], bool]) -> None:
    super().set_touch_valid_callback(touch_callback)
    self._button.set_touch_valid_callback(touch_callback)

  def _refresh_state(self):
    self._username = self._params.get("GithubUsername")
    self._state = SshKeyActionState.REMOVE if self._params.get("GithubSshKeys") else SshKeyActionState.ADD

  def _render(self, rect: rl.Rectangle) -> bool:
    if self._error_message:
      message = self._error_message
      gui_app.set_modal_overlay(alert_dialog(message))
      self._username = ""
      self._error_message = ""

    if self._username:
      text_size = measure_text_cached(self._text_font, self._username, VALUE_FONT_SIZE)
      rl.draw_text_ex(
        self._text_font,
        self._username,
        rl.Vector2(rect.x + rect.width - BUTTON_WIDTH - text_size.x - 30, rect.y + (rect.height - text_size.y) / 2),
        VALUE_FONT_SIZE,
        1.0,
        rl.Color(170, 170, 170, 255),
      )

    button_rect = rl.Rectangle(rect.x + rect.width - BUTTON_WIDTH, rect.y + (rect.height - BUTTON_HEIGHT) / 2, BUTTON_WIDTH, BUTTON_HEIGHT)
    self._button.set_rect(button_rect)
    self._button.set_text(tr(self._state.value))
    self._button.set_enabled(self._state != SshKeyActionState.LOADING)
    self._button.render(button_rect)
    return False

  def _handle_button_click(self):
    if self._state == SshKeyActionState.ADD:
      self._keyboard.reset()
      self._keyboard.set_title(tr("Enter your GitHub username"))
      gui_app.set_modal_overlay(self._keyboard, callback=self._on_username_submit)
    elif self._state == SshKeyActionState.REMOVE:
      self._params.remove("GithubUsername")
      self._params.remove("GithubSshKeys")
      self._refresh_state()

  def _on_username_submit(self, result: DialogResult):
    if result != DialogResult.CONFIRM:
      return

    username = self._keyboard.text.strip()
    if not username:
      return

    self._state = SshKeyActionState.LOADING
    threading.Thread(target=lambda: self._fetch_ssh_key(username), daemon=True).start()

  def _fetch_ssh_key(self, username: str):
    import requests
    error = _fetch_and_store_ssh_key(self._params, username, self.HTTP_TIMEOUT, requests)
    if error is not None:
      self._error_message = error
      self._state = SshKeyActionState.ADD
    else:
      self._state = SshKeyActionState.REMOVE
      self._username = username


def ssh_key_item(title: str | Callable[[], str], description: str | Callable[[], str]) -> ListItem:
  return ListItem(title=title, description=description, action_item=SshKeyAction())
