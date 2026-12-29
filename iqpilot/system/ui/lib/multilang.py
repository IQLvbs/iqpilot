from collections.abc import Callable
from importlib.resources import files
import os
import json
import gettext
import time


class _LazyCloudlog:
  def __getattr__(self, name):
    from iqpilot.common.swaglog import cloudlog as real

    globals()["cloudlog"] = real
    return getattr(real, name)


cloudlog = _LazyCloudlog()


PARAMS_DIR = os.getenv("PARAMS_ROOT", "/data/params/d")
UI_DIR = files("iqpilot.talos.ui")
TRANSLATIONS_DIR = UI_DIR.joinpath("translations")
LANGUAGES_FILE = TRANSLATIONS_DIR.joinpath("languages.json")

UNIFONT_LANGUAGES = [
  "ar",
  "th",
  "zh-CHT",
  "zh-CHS",
  "ko",
  "ja",
]


def _language_setting() -> str:
  try:
    with open(os.path.join(PARAMS_DIR, "LanguageSetting")) as f:
      return f.read().strip()
  except OSError:
    pass
  try:
    from iqpilot.common.params import Params

    return str(Params().get("LanguageSetting"))
  except Exception:
    return ""


class Multilang:
  def __init__(self):
    self._language: str = "en"
    self.languages = {}
    self.codes = {}
    self._translation: gettext.NullTranslations | gettext.GNUTranslations = gettext.NullTranslations()
    self._change_callbacks: list[Callable[[], None]] = []
    self._next_refresh = 0.0
    self._load_languages()

  @property
  def language(self) -> str:
    return self._language

  def requires_unifont(self) -> bool:
    return self._language in UNIFONT_LANGUAGES

  def setup(self):
    try:
      with TRANSLATIONS_DIR.joinpath(f'app_{self._language}.mo').open('rb') as fh:
        translation = gettext.GNUTranslations(fh)
      translation.install()
      self._translation = translation
    except FileNotFoundError:
      cloudlog.error(f"No translation file found for language: {self._language}, using default.")
      gettext.install('app')
      self._translation = gettext.NullTranslations()

  def add_change_callback(self, callback: Callable[[], None]) -> None:
    self._change_callbacks.append(callback)

  def change_language(self, language_code: str) -> None:
    from iqpilot.common.params import Params

    Params().put("LanguageSetting", language_code)
    self._apply_language(language_code)

  def _apply_language(self, language_code: str) -> None:
    self._language = language_code
    self.setup()
    for callback in self._change_callbacks:
      try:
        callback()
      except Exception:
        cloudlog.exception("multilang: language change callback failed")

  def refresh(self, *, force: bool = False) -> None:
    now = time.monotonic()
    if not force and now < self._next_refresh:
      return
    self._next_refresh = now + 1.0
    try:
      language = _language_setting().removeprefix("main_")
      if language in self.codes and language != self._language:
        self._apply_language(language)
    except Exception:
      cloudlog.exception("multilang: language refresh failed")

  def tr(self, text: str) -> str:
    return self._translation.gettext(text)

  def trn(self, singular: str, plural: str, n: int) -> str:
    return self._translation.ngettext(singular, plural, n)

  def _load_languages(self):
    with LANGUAGES_FILE.open(encoding='utf-8') as f:
      self.languages = json.load(f)
    self.codes = {v: k for k, v in self.languages.items()}

    lang = _language_setting().removeprefix("main_")
    if lang in self.codes:
      self._language = lang


multilang = Multilang()
multilang.setup()

tr, trn = multilang.tr, multilang.trn


def tr_noop(s: str) -> str:
  return s
