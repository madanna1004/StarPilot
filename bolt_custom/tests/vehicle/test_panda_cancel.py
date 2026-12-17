"""Vehicle safety firmware: our cancel button passes once per real button message, and nothing else does."""
import unittest

from opendbc.car.gm.gmcan import create_shifted_cancel
from opendbc.car.gm.values import BOLT_PEDAL_WORDS, CAR
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests import test_gm_cc_pedal as fixtures

WORD = int(BOLT_PEDAL_WORDS[CAR.CHEVROLET_BOLT_CC_2018_2021])


def frame(counter, button=1):
  checksum = 0xF0 + ((counter + 3) % 4) * 0x3F0 - ((button - 1) << 4)
  return bytes((0, 0, 0, 0, counter, (button << 4) | (checksum >> 8), checksum & 0xFF))


class TestShiftedCancel(unittest.TestCase):
  def setUp(self):
    self.car = fixtures.TestGmCcPedal("configure_native")
    self.car.configure_native(libsafety_py.libsafety)
    self.safety = self.car.safety
    self.car.init(WORD)

  def ready(self, active=True, gear=4, brake=False):
    self.car.feed(active=active, gear=gear, brake=brake)
    self.car.rx(0xBD, bytes(7))
    for i in range(1, 5):
      self.safety.set_timer(i * 30_000)
      self.car.feed(counter=i, active=active, gear=gear, brake=brake)
      self.car.rx(0xBD, bytes(7))
      self.car.rx(0x1E1, frame(i % 4))

  def cancel(self, counter):
    return self.safety.safety_tx_hook(self.car.packet(create_shifted_cancel(0, counter)))

  def test_cancel_passes_once_per_physical_message(self):
    for gear in (4, 6):
      with self.subTest(gear=gear):
        self.car.init(WORD)
        self.ready(gear=gear)
        self.assertTrue(self.cancel(1))
        self.assertFalse(self.cancel(1))

  def test_wrong_counter_or_other_buttons_are_blocked(self):
    for data in (frame(0, 6), frame(2, 6), frame(1, 2), frame(1, 3), frame(1, 5), frame(1, 1)):
      with self.subTest(data=data.hex()):
        self.car.init(WORD)
        self.ready()
        self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(0x1E1, 0, data)))

  def test_nothing_to_cancel_or_wrong_gear_is_blocked(self):
    for kwargs in ({"active": False}, {"gear": 0}, {"gear": 2}):
      with self.subTest(**kwargs):
        self.car.init(WORD)
        self.ready(**kwargs)
        self.assertFalse(self.cancel(1))

  def test_old_button_message_is_not_enough(self):
    self.ready()
    self.safety.set_timer(900_000)
    self.assertFalse(self.cancel(1))


if __name__ == "__main__":
  unittest.main()