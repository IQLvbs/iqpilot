"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

import raylib_nb as rl

from iqpilot.system.hardware.base import Profile
from iqpilot.system.hardware.tici.esim_manager import EsimManager, EsimUiState, get_esim_manager
from iqpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical, gui_app
from iqpilot.system.ui.lib.text_measure import measure_text_cached
from iqpilot.system.ui.widgets import DialogResult, NavWidget, Widget
from iqpilot.system.ui.widgets.label import MiciLabel
from iqpilot.system.ui.widgets.esim_scanner import EsimQrScannerDialog
from iqpilot.talos.ui.mici.widgets.stock_button import LABEL_COLOR, NeonTheme
from iqpilot.talos.ui.mici.widgets.dialog import BigDialog, BigInputDialog, BigMultiOptionDialog, BigConfirmationDialogV2
from iqpilot.system.ui.widgets.scroller import Scroller
from iqpilot.system.ui.lib.multilang import tr


class EsimCard(Widget):
  PADDING = 18
  ROUNDNESS = 0.28
  DETAIL_HEIGHT = 28
  DETAIL_FONT_SIZE = 18
  DETAIL_PADDING = 10

  def __init__(self, title: str, detail: str | None = None):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 310, 160))
    self._detail = detail
    self._born = time.monotonic()
    if len(title) < 10:
      title_size = 52
    elif len(title) < 14:
      title_size = 42
    elif len(title) < 18:
      title_size = 36
    else:
      title_size = 30
    self._label = MiciLabel(title, font_size=min(title_size, 36) if detail is not None else title_size,
                            width=int(self.rect.width) - self.PADDING * 2, font_weight=FontWeight.DISPLAY,
                            color=LABEL_COLOR, alignment_vertical=TextAlignmentVertical.TOP, wrap_text=True, elide_right=False)
    self._detail_font = gui_app.font(FontWeight.MEDIUM)

  def _render(self, rect: rl.Rectangle) -> None:
    phase = (time.monotonic() - self._born) * 5.0
    intensity = 0.65 + 0.35 * (0.5 + 0.5 * math.sin(phase))
    for expand, opacity in ((14, 18), (12, 28), (10, 40), (8, 55), (6, 72), (4, 95), (2, 120)):
      halo = rl.Rectangle(rect.x - expand, rect.y - expand, rect.width + 2 * expand, rect.height + 2 * expand)
      rl.draw_rectangle_rounded(halo, self.ROUNDNESS, 8, NeonTheme.glow_outer(int(opacity * intensity)))
    rl.draw_rectangle_rounded(rect, self.ROUNDNESS, 6, NeonTheme.bg_pressed() if self.is_pressed else NeonTheme.bg())
    rl.draw_rectangle_rounded_lines_ex(rect, self.ROUNDNESS, 8, 2.5, NeonTheme.glow(int(255 * intensity)))
    rl.draw_rectangle_rounded_lines_ex(rect, self.ROUNDNESS, 8, 1.0, rl.Color(255, 255, 255, int(180 * intensity)))

    x = rect.x + self.PADDING
    detail_height = self.DETAIL_HEIGHT + 6 if self._detail is not None else 0
    self._label.set_color(LABEL_COLOR if self.enabled else rl.Color(255, 255, 255, int(255 * 0.35)))
    self._label.render(rl.Rectangle(x, rect.y + self.PADDING, rect.width - 2 * self.PADDING, rect.height - self.PADDING - detail_height))

    if self._detail is not None:
      y = rect.y + rect.height - self.DETAIL_HEIGHT - self.PADDING // 2
      width = int(measure_text_cached(self._detail_font, self._detail, self.DETAIL_FONT_SIZE).x) + 2 * self.DETAIL_PADDING
      rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, self.DETAIL_HEIGHT), 0.5, 4, rl.Color(0x30, 0x30, 0x30, 230))
      text_pos = rl.Vector2(x + self.DETAIL_PADDING, y + (self.DETAIL_HEIGHT - self.DETAIL_FONT_SIZE) // 2)
      rl.draw_text_ex(self._detail_font, self._detail, text_pos, self.DETAIL_FONT_SIZE, 0, rl.Color(0xDD, 0xDD, 0xDD, 255))


class EsimUIMici(NavWidget):
  def __init__(self, back_callback: Callable):
    super().__init__()
    self._manager: EsimManager = get_esim_manager()
    self._state = EsimUiState()
    self._callback_registered = False
    self._scroller = Scroller([], snap_items=False)
    self._rebuild_scroller()
    self.set_back_callback(back_callback)

  def show_event(self):
    super().show_event()
    self._scroller.show_event()
    if not self._callback_registered:
      self._manager.add_callback(self._on_state_update)
      self._callback_registered = True
    self._manager.refresh_profiles()

  def hide_event(self):
    super().hide_event()
    if self._callback_registered:
      self._manager.remove_callback(self._on_state_update)
      self._callback_registered = False

  def _is_busy(self) -> bool:
    return self._state.busy

  def _status_text(self) -> str:
    if self._state.message:
      return self._state.message
    return self._state.state.value

  def _on_state_update(self, state: EsimUiState):
    self._state = state
    self._rebuild_scroller()

  def _show_choice_dialog(self, title: str, options: list[str], callback: Callable[[str], None]) -> None:
    if not options:
      return
    dlg = BigMultiOptionDialog(
      options,
      options[0],
      right_btn="check",
      right_btn_callback=lambda: callback(dlg.get_selected_option()),
    )
    gui_app.set_modal_overlay(dlg)

  def _rebuild_scroller(self):
    widgets = []

    status_btn = EsimCard(tr("status"), self._status_text())
    status_btn.set_enabled(False)
    widgets.append(status_btn)

    refresh_btn = EsimCard(tr("refresh profiles"))
    refresh_btn.set_enabled(lambda: not self._is_busy())
    refresh_btn.set_click_callback(lambda: self._manager.refresh_profiles())
    widgets.append(refresh_btn)

    add_btn = EsimCard(tr("add profile"), tr("scan qr / enter code"))
    add_btn.set_enabled(lambda: not self._is_busy())
    add_btn.set_click_callback(self._on_add_profile)
    widgets.append(add_btn)

    profiles = self._state.profiles or []
    for p in profiles:
      widgets.append(self._make_profile_button(p))

    self._scroller = Scroller(widgets, snap_items=False)

  def _make_profile_button(self, profile: Profile) -> EsimCard:
    title = profile.nickname if profile.nickname else profile.iccid
    provider = profile.provider or tr("provider unknown")
    value = f"{provider}{'  •  ' + tr('active') if profile.enabled else ''}"
    btn = EsimCard(title, value)
    btn.set_enabled(lambda: not self._is_busy())
    btn.set_click_callback(lambda profile=profile: self._on_profile_selected(profile))
    return btn

  def _on_add_profile(self):
    options = [tr("scan qr"), tr("enter code")]

    def _selected(option: str):
      if option == options[0]:
        self._scan_qr()
      elif option == options[1]:
        self._manual_entry()

    self._show_choice_dialog(tr("add esim profile"), options, _selected)

  def _scan_qr(self):
    scanner = EsimQrScannerDialog()
    self._manager.set_scanning_state(True)

    def _done(result: int):
      self._manager.set_scanning_state(False)
      if result != DialogResult.CONFIRM or not scanner.code:
        return
      self._prompt_nickname_and_add(scanner.code)

    gui_app.set_modal_overlay(scanner, _done)

  def _manual_entry(self):
    dlg = BigInputDialog(tr("enter LPA activation code..."), "", minimum_length=1,
                         confirm_callback=lambda code: self._prompt_nickname_and_add(code.strip()) if code.strip() else None)
    gui_app.set_modal_overlay(dlg)

  def _prompt_nickname_and_add(self, code: str):
    dlg = BigInputDialog(tr("optional nickname..."), "", minimum_length=0,
                         confirm_callback=lambda nickname: self._manager.add_profile(code, nickname.strip() or None))
    gui_app.set_modal_overlay(dlg)

  def _on_profile_selected(self, profile: Profile):
    options = []
    managed = self._manager.is_managed_profile(profile.iccid)
    if not profile.enabled and not self._manager.switching_locked(profile.iccid):
      options.append(tr("activate"))
    options.append(tr("rename"))
    if self._manager.is_stock_profile(profile.iccid):
      options.append(tr("remove psim"))
    elif not profile.enabled and not managed:
      options.append(tr("delete"))

    def _selected(option: str):
      if option == tr("activate"):
        self._manager.switch_profile(profile.iccid)
      elif option == tr("rename"):
        self._rename_profile(profile)
      elif option == tr("remove psim"):
        self._remove_stock_profile()
      elif option == tr("delete"):
        self._manager.delete_profile(profile.iccid)

    self._show_choice_dialog(tr("profile actions"), options, _selected)

  def _rename_profile(self, profile: Profile):
    dlg = BigInputDialog(tr("rename profile..."), profile.nickname or "", minimum_length=1,
                         confirm_callback=lambda nickname: self._manager.rename_profile(profile.iccid, nickname.strip()) if nickname.strip() else None)
    gui_app.set_modal_overlay(dlg)

  def _remove_stock_profile(self):
    dlg = BigDialog(
      tr("Warning"),
      tr("This will permanently wipe the pSIM profile from the SIM."),
      right_btn="check",
      right_btn_callback=self._remove_stock_profile_final_warning,
    )
    gui_app.set_modal_overlay(dlg)

  def _remove_stock_profile_final_warning(self):
    dlg = BigDialog(
      tr("Final Warning"),
      tr("You must use your own eSIM profile after this. You cannot use the pSIM profile again unless you buy a new SIM."),
      right_btn="check",
      right_btn_callback=self._confirm_remove_stock_profile,
    )
    gui_app.set_modal_overlay(dlg)

  def _confirm_remove_stock_profile(self):
    dlg = BigConfirmationDialogV2(
      tr("slide to remove\npsim"),
      "icons_mici/settings/network/new/trash.png",
      red=True,
      confirm_callback=self._manager.bootstrap,
    )
    gui_app.set_modal_overlay(dlg)

  def _render(self, rect: rl.Rectangle):
    if not self._manager.is_supported():
      from iqpilot.system.ui.widgets.label import gui_label
      gui_label(rect, tr("Insert the original SIM card that came with the device to use eSIM"), 48, alignment=TextAlignment.CENTER)
      return
    self._scroller.render(rect)
