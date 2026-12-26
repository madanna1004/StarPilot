"""Our overlays on the driving screen: one that fails neither stops the others nor floods the log, and the time each of
them takes is reported once a minute. Work the navigation receiver starts without waiting is kept until it is done."""
import asyncio
import unittest
from unittest import mock

from openpilot.starpilot.navigation.carrot_navi_ws import CarrotNaviServer
from openpilot.starpilot.ui import overlay_runner


class TestOverlayRunner(unittest.TestCase):
  def setUp(self):
    self.now, self.log = 100.0, mock.Mock()
    for name, value in (("cloudlog", self.log), ("time", mock.Mock(monotonic=lambda: self.now, process_time=lambda: self.now / 1000.0))):
      patch = mock.patch.object(overlay_runner, name, value)
      patch.start()
      self.addCleanup(patch.stop)
    self.runner = overlay_runner.OverlayRunner()

  def test_a_failing_overlay_stays_contained_and_is_logged_once_a_minute(self):
    drawn, broken = mock.Mock(), mock.Mock(side_effect=ValueError)
    for _ in range(100):
      self.runner.run("broken", broken, 1)
      self.runner.run("other", drawn, 2)
      self.now += 0.5
    self.assertEqual((broken.call_count, drawn.call_count), (100, 100))
    drawn.assert_called_with(2)
    self.log.exception.assert_called_once_with("broken overlay failed")
    self.now += 60.0
    self.runner.run("broken", broken, 1)
    self.assertEqual(self.log.exception.call_count, 2)

  def test_the_time_of_each_overlay_is_reported_once_a_minute(self):
    def slow():
      self.now += 0.25  # 0.25 ms of processor time here

    for _ in range(240):
      self.runner.report()
      self.runner.run("slow", slow)
      self.now += 0.05
    self.log.warning.assert_called_once()
    self.assertRegex(self.log.warning.call_args.args[0], r"^overlay cpu ms/frame over 201 frames: slow 0\.25$")

  def test_a_report_that_cannot_be_written_does_not_reach_the_screen(self):
    self.log.warning.side_effect = OSError
    self.now += 61.0
    self.runner.report()
    self.log.warning.assert_called_once()


class TestStartedWork(unittest.TestCase):
  def test_kept_until_done_then_let_go(self):
    async def check():
      server, done, gate = CarrotNaviServer(discovery=False), [], asyncio.Event()

      async def work():
        await gate.wait()
        done.append(True)

      server._background(work())
      await asyncio.sleep(0)
      self.assertEqual(len(server._running), 1)
      gate.set()
      for _ in range(3):
        await asyncio.sleep(0)
      self.assertEqual((done, len(server._running)), ([True], 0))
    asyncio.run(check())


if __name__ == "__main__":
  unittest.main()
