"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from collections.abc import Callable

from iqpilot.common.settings_profiles import ProfileError, SettingsProfiles
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.ui.ui_state import ui_state
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.widgets import DialogResult
from iqpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from iqpilot.system.ui.widgets.keyboard import Keyboard
from iqpilot.system.ui.widgets.option_dialog import MultiOptionDialog

NEW_PROFILE = "+ New profile from current settings"
ACTIONS = ("Apply", "Update with current settings", "Rename", "Delete")


class ProfilesFlow:
  def __init__(self, service_factory: Callable[[], SettingsProfiles] = SettingsProfiles):
    self._service_factory = service_factory
    self._keyboard = Keyboard(max_text_size=32, min_text_size=1)
    self._list_dialog: MultiOptionDialog | None = None
    self._action_dialog: MultiOptionDialog | None = None

  def open(self):
    try:
      service = self._service_factory()
      names = [profile["name"] for profile in service.summaries()]
    except ProfileError as error:
      gui_app.set_modal_overlay(alert_dialog(str(error)))
      return
    self._ids = {profile["name"]: profile["id"] for profile in service.summaries()}
    options = names + [tr(NEW_PROFILE)]
    self._list_dialog = MultiOptionDialog(tr("Settings Profiles"), options, "")
    gui_app.set_modal_overlay(self._list_dialog, callback=self._on_profile_selected)

  def _on_profile_selected(self, result: int):
    dialog, self._list_dialog = self._list_dialog, None
    if result != DialogResult.CONFIRM or dialog is None or not dialog.selection:
      return
    if dialog.selection == tr(NEW_PROFILE):
      self._prompt_name(tr("New profile name"), "", self._create)
    elif dialog.selection in self._ids:
      self._choose_action(self._ids[dialog.selection], dialog.selection)

  def _choose_action(self, profile_id: str, name: str):
    self._action_dialog = MultiOptionDialog(name, [tr(action) for action in ACTIONS], "")
    gui_app.set_modal_overlay(self._action_dialog, callback=lambda result: self._on_action(result, profile_id, name))

  def _on_action(self, result: int, profile_id: str, name: str):
    dialog, self._action_dialog = self._action_dialog, None
    if result != DialogResult.CONFIRM or dialog is None:
      return
    action = dict(zip((tr(a) for a in ACTIONS), ACTIONS, strict=True)).get(dialog.selection)
    if action == "Apply":
      if not ui_state.is_offroad():
        gui_app.set_modal_overlay(alert_dialog(tr("Park and turn off the ignition to apply a profile")))
        return
      self._confirm(tr("Apply profile \"{}\"? Current settings will be replaced.").format(name), tr("Apply"),
                    lambda: self._run(lambda service: service.apply(profile_id), tr("Profile applied")))
    elif action == "Update with current settings":
      self._confirm(tr("Overwrite profile \"{}\" with the current settings?").format(name), tr("Update"),
                    lambda: self._run(lambda service: service.save_current(profile_id), tr("Profile updated")))
    elif action == "Rename":
      self._prompt_name(tr("Rename profile"), name,
                        lambda new_name: self._run(lambda service: service.rename(profile_id, new_name), tr("Profile renamed")))
    elif action == "Delete":
      self._confirm(tr("Delete profile \"{}\"?").format(name), tr("Delete"),
                    lambda: self._run(lambda service: service.delete(profile_id), tr("Profile deleted")))

  def _create(self, name: str):
    self._run(lambda service: service.create_from_current(name), tr("Profile saved"))

  def _prompt_name(self, title: str, initial: str, on_done: Callable[[str], None]):
    self._keyboard.reset(min_text_size=1)
    self._keyboard.set_title(title, tr("Enter a profile name"))
    self._keyboard.set_text(initial)

    def finished(result: int):
      if result == DialogResult.CONFIRM and self._keyboard.text.strip():
        on_done(self._keyboard.text.strip())

    gui_app.set_modal_overlay(self._keyboard, callback=finished)

  def _confirm(self, text: str, confirm_text: str, on_confirm: Callable[[], None]):
    def finished(result: int):
      if result == DialogResult.CONFIRM:
        on_confirm()

    gui_app.set_modal_overlay(ConfirmDialog(text, confirm_text), callback=finished)

  def _run(self, operation: Callable[[SettingsProfiles], object], success_text: str):
    try:
      result = operation(self._service_factory())
    except ProfileError as error:
      message = str(error)
    except Exception:
      cloudlog.exception("settings profile operation failed")
      message = tr("Profile operation failed")
    else:
      failed = result.get("failed") if isinstance(result, dict) else None
      message = tr("Profile could not be applied; nothing was changed") if failed else success_text
    gui_app.set_modal_overlay(alert_dialog(message))
