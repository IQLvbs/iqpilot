import pytest

from iqdbc.can import CANParser
from iqdbc.car.structs import CarParams
from iqdbc.car.volkswagen.interface import CarInterface
from iqdbc.car.volkswagen.values import CAR, VolkswagenSafetyFlags

GEN2_FRAMES = {
  0x0DB: [
    "b00afcf1fefe0000fc0fffc0ff00000002000000fe3fffff0f0000000000000000000000000000000000000000000000",
    "700cfcf1fefe0000fc0fffc0ff00000002000000fe3fffff0f0000000000000000000000000000000000000000000000",
    "a60ffcf1fefe0000fc0fffc0ff00000002000000fe3fffff0f0000000000000000000000000000000000000000000000",
  ],
  0x0FC: [
    "a30c00007e0040065a044803c904c003000010fefefefe000000000000000000000000000080fff7fffebfffeffffbff00000000000000000000000000000000",
    "fa0e00007e0040065d044903ce04be03000010fefefefe000000000000000000000000000080fff7fffebfffeffffbff00000000000000000000000000000000",
    "b10000007e0040065d044a03d504c403000010fefefefe000000000000000000000000000080fff7fffebfffeffffbff00000000000000000000000000000000",
  ],
  0x10B: [
    "87330240144b7efe000000020008ff01feff000000000000000000000000000000000000000000000000000000000000",
    "75350240144b7efe000000020008ff01feff000000000000000000000000000000000000000000000000000000000000",
    "6c370240144b7efe000000020008ff01feff000000000000000000000000000000000000000000000000000000000000",
  ],
  0x13D: [
    "de13220232c5d5000020340ac555000000000000000000000000000000000000",
    "0d15220232d1d50000b0350ad155000000000000000000000000000000000000",
    "4a17220232d9d5000060360ad955000000000000000000000000000000000000",
  ],
}

NAMES = {0x0DB: "AWV_03", 0x0FC: "ESC_51", 0x10B: "Motor_51", 0x13D: "QFK_01"}


@pytest.mark.parametrize("address", sorted(GEN2_FRAMES))
def test_mqbevo_parser_accepts_gen2_checksums(address):
  parser = CANParser("vw_mqbevo", [(NAMES[address], 1)], 0)
  for i, frame in enumerate(GEN2_FRAMES[address]):
    parser.update([(i * 10_000_000, [(address, bytes.fromhex(frame), 0)])])
  assert len(parser.message_states[address].timestamps) == len(GEN2_FRAMES[address])


def _fingerprints(motor_51_len, esc_51_len):
  fingerprints = {bus: {} for bus in range(8)}
  fingerprints[0] = {0x10B: motor_51_len, 0xFC: esc_51_len, 0x520: 8, 0x24C: 8}
  return fingerprints


def test_mqbevo_gen2_message_lengths_select_the_gen2_safety_checks():
  params = CarInterface.get_params(CAR.VOLKSWAGEN_GOLF_MK8, _fingerprints(48, 64), [], alpha_long=False, is_release=False, docs=False)
  assert params.safetyConfigs[0].safetyParam & VolkswagenSafetyFlags.ALT_CRC_VARIANT_1


def test_mqbevo_gen1_message_lengths_keep_the_gen1_safety_checks():
  params = CarInterface.get_params(CAR.VOLKSWAGEN_GOLF_MK8, _fingerprints(32, 48), [], alpha_long=False, is_release=False, docs=False)
  assert not params.safetyConfigs[0].safetyParam & VolkswagenSafetyFlags.ALT_CRC_VARIANT_1
