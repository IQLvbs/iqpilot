import copy

from iqpilot.common.params import Params
from iqpilot.talos.talosd.offroad_alert_table import OFFROAD_ALERTS


def set_offroad_alert(alert: str, show_alert: bool, extra_text: str | None = None) -> None:
  if show_alert:
    a = copy.copy(OFFROAD_ALERTS[alert])
    a['extra'] = extra_text or ''
    Params().put(alert, a)
  else:
    Params().remove(alert)
