"""StarPilot's own checks of code we changed (2026-12-24). They ran only in StarPilot's `tests` job, which is red on this
branch for other reasons, so three breakages of ours went unseen: the torque bar crashed without a window and took some
900 later tests with it, the planner added an empty path to the messages it was given, and the font that grows with road
names failed its tests."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

from openpilot.starpilot.longitudinal.tests.test_cruise_ceiling import NativePlannerCeilingTests  # noqa: F401
from openpilot.starpilot.ui import onroad_torque as tq
from openpilot.starpilot.ui import presentation as pr
from openpilot.starpilot.ui.onroad_customization import PROFILES, default_document
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.tests.test_onroad_torque_layout import TestTorqueLayout, scene  # noqa: F401
from openpilot.starpilot.ui.tests import test_presentation
from openpilot.starpilot.ui.tests.test_presentation import TestLocalizedPresentation  # noqa: F401
from openpilot.system.ui.lib.multilang import multilang


class TestBitmapFonts(test_presentation.TestBitmapFonts):
  """These expect the English interface; on the comma it is Korean."""
  @classmethod
  def setUpClass(cls):
    super().setUpClass()

    def use(language):
      multilang._language = language
      multilang.setup()
    cls.addClassCleanup(use, multilang.language)
    use("en")


class TestLargeTorqueBar(unittest.TestCase):
  def test_the_bar_hangs_from_the_users_centre_at_any_size(self):
    bounds = PROFILES["large"]["bounds"]
    rect = rl.Rectangle(*(bounds[key] for key in ("x", "y", "width", "height")))
    middle, bottom = rect.x + rect.width / 2 + 8, rect.y + rect.height   # where the painter draws the arc
    for dx, dy in ((0, 0), (40, 0), (-120, 15)):
      document = default_document()
      document["layouts"]["large"]["torque_bar"]["x"] += dx
      document["layouts"]["large"]["torque_bar"]["y"] += dy
      for size in (0.41, tq.LARGE_FIT_SCALE):
        with self.subTest(dx=dx, dy=dy, size=size):
          widget = tq.TorqueBarWidget()
          with patch.object(tq, "large_fit_scale", return_value=(size, True)), patch.object(widget._painter, "render") as render:
            widget.render(rect, scene(document), 2160)
          offset, (zoom, x, y) = render.call_args.args[5], render.call_args.kwargs["transform"]
          self.assertAlmostEqual(zoom, size)
          self.assertAlmostEqual((middle + offset[0]) * zoom + x, tq.LARGE_FIT_CENTER_X + dx)
          self.assertAlmostEqual((bottom + offset[1]) * zoom + y, bottom + dy + tq.LARGE_FIT_DOWN)


class TestGrowingFont(unittest.TestCase):
  def test_new_road_names_rebuild_the_font_at_most_every_two_seconds(self):
    fonts, now, built = object.__new__(pr.BitmapFonts), [100.0], []
    fonts.profile, fonts._fonts, fonts._headless_context = pr.Profile.LARGE, {}, False
    fonts._language_fonts, fonts._language_chars, fonts._resolved = {}, set(), {}
    fonts._measurements, fonts._vertical_ink, fonts._horizontal_ink = {}, {}, {}

    def load(path, size, points, count):
      built.append(now[0])
      return NS(texture=NS(id=len(built)), glyphCount=count, glyphs=[NS(value=int(point)) for point in points])

    with patch.object(pr, "multilang", NS(language="ko", languages={})), patch.object(pr.time, "monotonic", lambda: now[0]), \
         patch.object(pr, "_is_valid_font", return_value=True), patch.object(pr, "rl", MagicMock(load_font_ex=load)):
      for i in range(100):   # 10 s in which every tenth of a second brings a character the font does not have yet
        now[0] = 100.0 + i / 10
        fonts._text_font(chr(0x4E00 + i), pr.FontRole.NORMAL)
    self.assertEqual(built[0], 100.0)
    self.assertAlmostEqual(built[1], 100.1)   # the first one at once
    self.assertEqual(len(built), 6)
    for before, after in zip(built[1:], built[2:], strict=False):
      self.assertGreaterEqual(after - before, pr.LANGUAGE_FONT_REBUILD_S - 1e-6)


if __name__ == "__main__":
  unittest.main()
