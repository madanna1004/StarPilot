"""StarPilot's own checks of code we changed (2026-12-24). They ran only in StarPilot's `tests` job, which is red on this
branch for other reasons, so two breakages of ours went unseen: the torque bar crashed without a window and took some 900
later tests with it, and the planner added an empty path to the messages it was given."""
import unittest
from unittest.mock import patch

from openpilot.starpilot.longitudinal.tests.test_cruise_ceiling import NativePlannerCeilingTests  # noqa: F401
from openpilot.starpilot.ui import onroad_torque as tq
from openpilot.starpilot.ui.onroad_customization import PROFILES, default_document
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.tests.test_onroad_torque_layout import TestTorqueLayout, scene  # noqa: F401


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


if __name__ == "__main__":
  unittest.main()
