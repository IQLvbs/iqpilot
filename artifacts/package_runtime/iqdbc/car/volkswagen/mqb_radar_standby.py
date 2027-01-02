from iqdbc.car.volkswagen.mqbcan import volkswagen_mqb_meb_checksum
from iqdbc.car.volkswagen.values import VolkswagenSafetyFlags


def configured(CP):
  return any(config.safetyParam & VolkswagenSafetyFlags.MQB_RADAR_STANDBY for config in CP.safetyConfigs)


class MqbRadarStandby:
  def __init__(self, bus):
    self.bus = bus
    self.last_sent = {}

  def update(self, sources, can_time_nanos):
    sends = []
    for address, (raw, timestamp) in sources.items():
      if (len(raw) != 8 or timestamp <= self.last_sent.get(address, 0) or
          not 0 <= can_time_nanos - timestamp <= 100_000_000):
        continue
      dat = bytearray(raw)
      if address == 0x12B:
        dat[2] &= 0xF0
      elif address == 0x120:
        if (dat[3] & 7) in (3, 4, 5):
          dat[3] = (dat[3] & 0xF8) | 2
      else:
        continue
      dat[0] = volkswagen_mqb_meb_checksum(address, None, dat)
      sends.append((address, bytes(dat), self.bus))
      self.last_sent[address] = timestamp
    return sends
