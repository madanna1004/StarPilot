"""The phone link (2026-12-23): a link that is up but silent is started over, and a lost map frame never smears the map."""
import asyncio
import struct
import unittest
from types import SimpleNamespace
from unittest import mock

from openpilot.selfdrive.carrot import navi_hud_relay as relay_mod
from openpilot.starpilot.navigation import carrot_navi_ws as ws_mod

IDR, SLICE = b"\x00\x00\x00\x01\x65\x88", b"\x00\x00\x00\x01\x41\x9a"


def packet(sequence, key=False, message_type=3, payload=None):
  payload = (IDR if key else SLICE) if payload is None else payload
  return struct.pack(">4sBBBBIIQQIHH", b"CNV2", 2, message_type, 3, int(key), 1, 1, sequence, 1, len(payload), 960, 540) + payload


class FakeControl:
  def __init__(self):
    self.closed, self.codes = False, []

  async def close(self, code, message):
    self.closed = True
    self.codes.append((code, message))


class TestKeyFrames(unittest.TestCase):
  def test_idr_is_found_behind_parameter_sets(self):
    self.assertTrue(relay_mod.has_idr(b"\x00\x00\x00\x01\x67\x42\x00\x00\x01\x68\xce" + IDR))
    self.assertFalse(relay_mod.has_idr(SLICE + b"\x65\x65\x65"))
    self.assertFalse(relay_mod.has_idr(b""))
    self.assertFalse(relay_mod.has_idr(b"\x00\x00\x01"))

  def test_packets(self):
    self.assertTrue(relay_mod.video_frame(packet(1)))
    for other in (packet(1, message_type=2), "text", b"CNV2", None):
      self.assertFalse(relay_mod.video_frame(other))
    self.assertTrue(relay_mod.key_frame(packet(1, key=True)))
    self.assertTrue(relay_mod.key_frame(packet(1, payload=IDR)))  # the flag is missing, the content is not
    self.assertFalse(relay_mod.key_frame(packet(1)))


class TestRelayQueue(unittest.TestCase):
  def test_after_a_drop_nothing_is_sent_until_a_key_frame(self):
    async def body():
      stream = relay_mod.RelayStream.__new__(relay_mod.RelayStream)
      stream.kind, stream.dead, stream.dropped, stream._broken = "render", False, 0, False
      stream.queue = asyncio.Queue(maxsize=3)
      config = packet(6, message_type=2)
      for sequence in range(1, 5):
        stream.offer(packet(sequence, key=sequence == 1))  # 4 does not fit
      sent = [stream.queue.get_nowait() for _ in range(3)]
      for data in (packet(5), config, packet(7), packet(8, key=True), packet(9)):
        stream.offer(data)
      sent += [stream.queue.get_nowait() for _ in range(stream.queue.qsize())]
      return sent, stream.dropped, config
    sent, dropped, config = asyncio.run(body())
    self.assertEqual(sent, [packet(1, key=True), packet(2), packet(3), config, packet(8, key=True), packet(9)])
    self.assertEqual(dropped, 3)

  def test_texts_and_images_do_not_wait_for_key_frames(self):
    async def body(kind):
      stream = relay_mod.RelayStream.__new__(relay_mod.RelayStream)
      stream.kind, stream.dead, stream.dropped, stream._broken = kind, False, 0, False
      stream.queue = asyncio.Queue(maxsize=1)
      stream.offer("a"); stream.offer("b"); stream.queue.get_nowait(); stream.offer("c")
      return stream.queue.get_nowait()
    for kind in ("json", "image"):
      self.assertEqual(asyncio.run(body(kind)), "c")


class TestSilentLink(unittest.TestCase):
  """Drives the server's own check with a made-up clock, one step a second."""

  def run_link(self, seconds, message_at, drive_away=lambda t: False):
    closes, logs = [], []

    async def body():
      clock = SimpleNamespace(now=1000.0)
      with mock.patch.object(ws_mod.time, "monotonic", lambda: clock.now):
        server = ws_mod.CarrotNaviServer(discovery=False, log=lambda level, msg: logs.append((level, msg)))
        server.offered = {"s": {"speed"}}
        control = server._app_control = FakeControl()
        server._activate("s")
        for t in range(1, seconds + 1):
          clock.now += 1.0
          if drive_away(t):
            control.closed = True
          elif control.closed:  # the app opens a new control socket and gets a new manifest
            control = server._app_control = FakeControl()
            server._activate("s")
          if message_at(t):
            server._heard()
          if server._stalled(clock.now):
            server._restart_link(clock.now)
            await asyncio.sleep(0)
            closes.append(t)
            self.assertEqual(control.codes, [(1012, b"renegotiate")])
      return server
    server = asyncio.run(body())
    return closes, logs, server

  def test_a_talking_link_is_left_alone(self):
    self.assertEqual(self.run_link(600, lambda t: True)[0], [])
    self.assertEqual(self.run_link(600, lambda t: t % 15 == 0)[0], [])

  def test_the_12_23_drive_two_values_then_silence(self):
    closes, logs, _ = self.run_link(120, lambda t: t <= 2)
    self.assertLessEqual(closes[0], 25)  # it was 37 minutes
    self.assertEqual(logs[0][0], "warning")
    self.assertIn("no data", logs[0][1])

  def test_an_idle_app_is_asked_less_and_less_often(self):
    closes, _, _ = self.run_link(3600, lambda t: False)
    gaps = [b - a for a, b in zip(closes, closes[1:], strict=False)]
    self.assertEqual(gaps, sorted(gaps))
    self.assertGreaterEqual(gaps[-1], ws_mod.STALL_MAX_S)
    self.assertLess(len(closes), 20)

  def test_working_data_makes_it_quick_again(self):
    _, _, server = self.run_link(400, lambda t: t > 200)
    self.assertEqual(server.stall_wait, ws_mod.STALL_FIRST_S)

  def test_a_closed_link_is_not_closed_again(self):
    self.assertEqual(self.run_link(600, lambda t: False, drive_away=lambda t: True)[0], [])


if __name__ == "__main__":
  unittest.main()
