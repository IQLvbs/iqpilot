"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from collections.abc import Callable

from iqpilot.common.settings_profiles import ProfileError, SettingsProfiles
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.ui.mici.widgets.dialog import BigInputDialog, BigMultiOptionDialog
from iqpilot.talos.ui.mici.widgets.stock_button import BigButton
from iqpilot.talos.ui.mici.widgets.stock_dialog import BigConfirmationDialog, BigDialog
from iqpilot.talos.ui.ui_state import ui_state
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.widgets.scroller import NavScroller

ACTIONS = ("apply", "update", "rename", "delete")


class ProfilesLayoutMici(NavScroller):
  def __init__(self, service_factory: Callable[[], SettingsProfiles] = SettingsProfiles):
    super().__init__()
    self._service_factory = service_factory
    self._icon = gui_app.texture("icons_mici/settings/device/info.png", 64, 64)
    self._rebuild()

  def show_event(self):
    self._rebuild()
    super().show_event()

  def _rebuild(self):
    self._scroller.items.clear()
    save_btn = BigButton(tr("save current\nas new profile"), "", self._icon)
    save_btn.set_click_callback(self._prompt_new)
    widgets = [save_btn]
    try:
      summaries = self._service_factory().summaries()
    except ProfileError as error:
      summaries = []
      widgets.append(BigButton(tr("profiles\nunreadable"), str(error)[:40], self._icon))
    for profile in summaries:
      button = BigButton(profile["name"].lower(), tr("{} settings").format(profile["settingCount"]), self._icon)
      button.set_click_callback(lambda p=profile: self._choose_action(p["id"], p["name"]))
      widgets.append(button)
    self._scroller.add_widgets(widgets)

  def _prompt_new(self):
    gui_app.push_widget(BigInputDialog(tr("profile name..."), "", minimum_length=1, confirm_callback=self._create))

  def _create(self, name: str):
    self._run(lambda service: service.create_from_current(name), tr("profile saved"))

  def _choose_action(self, profile_id: str, name: str):
    labels = {tr("apply"): "apply", tr("update from current"): "update", tr("rename"): "rename", tr("delete"): "delete"}
    dialog = BigMultiOptionDialog(list(labels), None, right_btn="check",
                                  right_btn_callback=lambda: self._on_action(labels[dialog.get_selected_option()], profile_id, name))
    gui_app.push_widget(dialog)

  def _on_action(self, action: str, profile_id: str, name: str):
    if action == "apply":
      if not ui_state.is_offroad():
        gui_app.push_widget(BigDialog("", tr("Turn off the ignition to apply a profile")))
        return
      self._slide(tr("slide to\napply"), lambda: self._run(lambda service: service.apply(profile_id), tr("profile applied")))
    elif action == "update":
      self._slide(tr("slide to\nupdate"), lambda: self._run(lambda service: service.save_current(profile_id), tr("profile updated")))
    elif action == "rename":
      gui_app.push_widget(BigInputDialog(tr("new name..."), name, minimum_length=1,
                                         confirm_callback=lambda new: self._run(lambda service: service.rename(profile_id, new),
                                                                                tr("profile renamed"))))
    elif action == "delete":
      self._slide(tr("slide to\ndelete"), lambda: self._run(lambda service: service.delete(profile_id), tr("profile deleted")),
                  red=True)

  def _slide(self, title: str, callback: Callable[[], None], red: bool = False):
    gui_app.push_widget(BigConfirmationDialog(title, self._icon, callback, red=red))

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
    self._rebuild()
    gui_app.push_widget(BigDialog("", message))
