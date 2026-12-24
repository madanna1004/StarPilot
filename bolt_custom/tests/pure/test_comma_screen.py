"""The parked HUD follows the comma's screen, the HUD's window leaves that screen alone, and the phone's direct Wi-Fi
link is refused (2026-12-24)."""
import asyncio
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from openpilot.common import comma_screen
from openpilot.starpilot.navigation import carrot_navi_ws as ws_mod
from openpilot.starpilot.navigation import wifi_direct


class TestCommaScreen(unittest.TestCase):
  def setUp(self):
    folder = tempfile.TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.panel = Path(folder.name)
    for name, value in (("NOTE_PATH", str(self.panel / "note")), ("PANEL", str(self.panel))):
      guard = mock.patch.object(comma_screen, name, value)
      guard.start()
      self.addCleanup(guard.stop)

  def set_panel(self, power, brightness):
    (self.panel / "bl_power").write_text(f"{power}\n")
    (self.panel / "brightness").write_text(f"{brightness}\n")

  def read_panel(self):
    return tuple((self.panel / name).read_text().strip() for name in ("bl_power", "brightness"))

  def test_without_a_note_the_hud_stays_on(self):
    self.assertTrue(comma_screen.lit())
    (self.panel / "note").write_text("")
    self.assertTrue(comma_screen.lit())

  def test_the_note_is_what_the_ui_said_last(self):
    for on in (False, True, True, False):
      comma_screen.note(on)
      self.assertEqual(comma_screen.lit(), on)
    self.assertEqual([p.name for p in self.panel.iterdir()], ["note"])  # nothing left beside it

  def test_opening_a_window_does_not_change_the_panel(self):
    comma_screen.note(True)
    self.set_panel(0, 818)
    with comma_screen.keep_panel():
      self.set_panel(0, 664)  # what raylib does
    self.assertEqual(self.read_panel(), ("0", "818"))

  def test_a_dark_panel_stays_dark(self):
    comma_screen.note(False)
    self.set_panel(4, 0)
    with comma_screen.keep_panel():
      self.set_panel(0, 664)
    self.assertEqual(self.read_panel(), ("4", "0"))

  def test_the_ui_falls_asleep_while_the_window_opens(self):
    comma_screen.note(True)
    self.set_panel(0, 818)
    with comma_screen.keep_panel():
      comma_screen.note(False)
      self.set_panel(4, 0)
      self.set_panel(0, 664)
    self.assertEqual(self.read_panel(), ("4", "0"))

  def test_the_panel_is_put_back_when_the_window_fails(self):
    comma_screen.note(True)
    self.set_panel(0, 818)
    with self.assertRaises(RuntimeError), comma_screen.keep_panel():
      self.set_panel(0, 664)
      raise RuntimeError("no window")
    self.assertEqual(self.read_panel(), ("0", "818"))

  def test_no_panel_here(self):
    with comma_screen.keep_panel():
      pass
    self.assertEqual(list(self.panel.iterdir()), [])


class TestDirectLink(unittest.TestCase):
  def test_command(self):
    asked = []

    def run(command, **kw):
      asked.append((command, kw["timeout"]))
      return NS(stdout="OK\n")

    self.assertTrue(wifi_direct.refuse(run))
    self.assertEqual(asked, [(("wpa_cli", "-i", "wlan0", "set", "tdls_disabled", "1"), 3)])

  def test_a_refusal_that_fails_is_only_false(self):
    self.assertFalse(wifi_direct.refuse(lambda *a, **k: NS(stdout="FAIL\n")))
    for error in (FileNotFoundError(), subprocess.TimeoutExpired("wpa_cli", 3)):
      self.assertFalse(wifi_direct.refuse(mock.Mock(side_effect=error)))

  def test_a_new_answer_is_logged_and_the_same_one_is_not(self):
    log = []
    server = ws_mod.CarrotNaviServer(log=lambda level, msg: log.append((level, msg)),
                                     refuse_direct=mock.Mock(side_effect=[True, True, False, True]))

    async def body():
      for _ in range(4):
        await server._refuse_direct()

    asyncio.run(body())
    self.assertEqual([level for level, _ in log], ["info", "warning", "info"])

  def control(self, closes=1, last_data=None):
    """Phone connections that end at once: what is asked of the Wi-Fi and what is logged."""
    log, asked = [], mock.Mock(return_value=True)
    server = ws_mod.CarrotNaviServer(log=lambda level, msg: log.append(msg), refuse_direct=asked)

    class Socket:
      close_code, closed = 1006, False

      def __aiter__(self):
        return self

      async def __anext__(self):
        raise StopAsyncIteration

    async def opened(request, size):
      server.sockets += 1
      return Socket()

    async def body():
      server._open = opened
      if last_data is not None:
        server.last_stream = ws_mod.time.monotonic() - last_data
      for _ in range(closes):
        await server.control(NS(match_info={"app_version": "1"}, remote="phone"))
      for task in asyncio.all_tasks() - {asyncio.current_task()}:
        await task

    asyncio.run(body())
    return asked.call_count, [m for m in log if "control closed" in m]

  def test_every_connection_refuses_the_direct_link(self):
    self.assertEqual(self.control(closes=3)[0], 3)

  def test_every_lost_connection_is_logged(self):
    closes = self.control(closes=3)[1]
    self.assertEqual(len(closes), 3)
    self.assertIn("code 1006", closes[0])
    self.assertIn("without any data", closes[0])
    self.assertIn("9 s after the last data", self.control(last_data=9.0)[1][0])


if __name__ == "__main__":
  unittest.main()
