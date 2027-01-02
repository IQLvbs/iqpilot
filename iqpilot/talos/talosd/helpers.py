from iqpilot.cereal import messaging

CRITICAL_SERVICES = {
  'modelV2': "Driving Model",
  'longitudinalPlan': "Planner",
  'radarState': "Lead Tracking",
  'deviceMotion': "Localizer",
  'controlsState': "Controls",
}

FALLBACK_COVERED_PROCESSES = {'iqegpumodeld', 'iqreasond', 'maciqmodeld'}

NON_BLOCKING_PROCESSES = {'micd', 'iqmapd', 'navd', 'iqsentryd', 'dmonitoringmodeld', 'k3wgd', 'tailnetd', 'webrtcd',
                          'stream_encoderd', 'card_helper', 'iqlfgd'}


def unresponsive_critical_services(sm: messaging.SubMaster) -> list[str]:
  return [s for s in CRITICAL_SERVICES if s in sm.alive and s not in sm.ignore_alive and not sm.alive[s]]
