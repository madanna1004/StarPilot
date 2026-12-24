"""StarPilot's horizon widget bar at the bottom left (b31ea4f43), taken over on 2026-12-24 with one change the user chose:
it opens only for a reason (red light, car ahead, curve, slowing). The timelines here are made up."""
import json
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

from openpilot.starpilot.ui import onroad_carrot_hud as hud
from openpilot.starpilot.ui import onroad_carrot_navi as navi
from openpilot.starpilot.ui import onroad_horizon_dock as dock
from openpilot.starpilot.ui import onroad_lead_distance as lead
from openpilot.starpilot.ui import onroad_speed_camera as cam
from openpilot.starpilot.ui.onroad_customization import default_document, placement, validate_document, widget_size
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert, OnroadState, SpeedLimitObservation
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl

LAYOUT_FILE = Path(__file__).resolve().parents[2] / "layout" / "onroad_layout.json"
FRAME = 1 / 20
BAR = (63.0, 525.0, 170.0, 480.0)  # x, y, w, h fully open; test_drawn_size measures it
CENTRE_LANES = (682.0, 692.0, 728.0, 154.0)
CLOCK_BOX = (79.0, 53.0, 416.0, 214.0)
LEAD = {"e2e_slowdown": "Lead vehicle"}
STOP = {"e2e_slowdown": "Stopping"}
SLOW = {"e2e_slowdown": "Slowing"}


def overlap(a, b):
  return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


class Drive:
  def __init__(self):
    self.road = OnroadState(True, True, 12., 50., SpeedLimitObservation(), drive_frame=1, longitudinal_active=True,
                            horizon_layout=True, viewport_width=2160, e2e_selected=True, metric=True)
    self.bar, self.now, self.seen, self.edge = dock.HorizonDock(NS(profile=Profile.LARGE)), 100., [], rl.GREEN

  def run(self, seconds, **changes):
    state = replace(self.road, **changes)
    for _ in range(round(seconds / FRAME)):
      self.now += FRAME
      self.bar.update(state, self.edge, self.now)
      self.seen.append((self.bar.extension, self.bar.frame_cue))
    return self.bar.extension

  @property
  def openings(self):
    return sum(1 for (before, _), (after, _) in zip(self.seen, self.seen[1:], strict=False) if before == 0 < after)


class TestOpensOnlyForAReason(unittest.TestCase):
  def test_stays_closed_while_only_colours_speeds_and_settings_change(self):
    drive = Drive()
    for i in range(40):
      drive.edge = (rl.GREEN, rl.ORANGE, rl.BLUE)[i % 3]
      drive.run(1.5, cruise_kph=50. + i % 5, longitudinal_overridden=bool(i % 2), personality=i % 3)
    self.assertTrue(drive.bar.enabled)
    self.assertEqual({extension for extension, _ in drive.seen}, {0.})

  def test_opens_half_a_second_into_a_reason_and_closes_after_it(self):
    for reason, name, after in ((LEAD, "lead", dock.CLOSE_AFTER_S), (SLOW, "slowdown", dock.CLOSE_AFTER_S),
                                (STOP, "stop", dock.STOP_CLOSE_AFTER_S)):
      with self.subTest(reason=name):
        drive = Drive()
        drive.run(3)
        self.assertEqual(drive.run(dock.OPEN_AFTER_S - .1, **reason), 0)
        self.assertEqual(drive.run(1.2, **reason), 1)
        self.assertEqual(drive.run(30, **reason), 1)
        drive.seen.clear()
        self.assertEqual(drive.run(after - .1), 1)
        self.assertEqual(drive.run(.5), 0)
        self.assertEqual({cue for extension, cue in drive.seen if extension}, {name})   # never the moon in between

  def test_a_flickering_car_ahead_does_not_open_it(self):
    drive = Drive()
    for on, off in ((.1, 1.4), (.4, .5), (.1, .8), (.3, 2.5), (.2, .4), (.4, 1.6)) * 5:
      drive.run(on, **LEAD)
      drive.run(off)
    self.assertEqual({extension for extension, _ in drive.seen}, {0.})

  def test_short_dropouts_neither_delay_nor_close_it(self):
    drive = Drive()
    for _ in range(3):
      drive.run(.2, **LEAD)
      drive.run(.1)
    drive.run(.6, **LEAD)
    for off in (.2, 1., 1.8, .5):
      drive.run(off)
      drive.run(.3, **LEAD)
    self.assertEqual(drive.openings, 1)
    self.assertEqual(drive.bar.extension, 1)

  def test_a_red_light_that_ends_in_a_car_ahead_stays_open(self):
    drive = Drive()
    drive.run(5, **STOP)
    self.assertEqual(drive.run(3, **LEAD), 1)
    self.assertEqual((drive.openings, drive.bar.frame_cue), (1, "lead"))

  def test_a_new_drive_starts_closed(self):
    drive = Drive()
    drive.run(5, **LEAD)
    drive.road = replace(drive.road, drive_frame=2)
    self.assertEqual(drive.run(FRAME), 0)
    self.assertNotEqual(drive.bar.frame_cue, "lead")

  def test_hidden_under_alerts(self):
    drive = Drive()
    drive.run(5, **LEAD)
    self.assertEqual(drive.run(1, alert=OnroadAlert(AlertSize.FULL, "Take control", "", True), **LEAD), 0)
    self.assertEqual(drive.run(1, **LEAD), 1)


class TestPlace(unittest.TestCase):
  def document(self, **moved):
    doc = default_document()
    for key, value in moved.items():
      doc["layouts"]["large"][key].update(value)
    return validate_document(doc)

  def test_drawn_size(self):
    bar = dock.HorizonDock(NS(profile=Profile.LARGE))
    bar.enabled, bar.extension, bar.frame_cue, bar.capsule, bar.atlas = True, 1., "lead", object(), object()
    canvas = MagicMock(Rectangle=rl.Rectangle, Color=rl.Color, Vector2=rl.Vector2)
    with patch.object(dock, "rl", canvas), patch.object(bar, "_confidence_ball") as ball, patch.object(bar.personality, "render"):
      bar.render_dock(Drive().road)
    boxes = [call.args[2] for call in canvas.draw_texture_pro.call_args_list] + [ball.call_args.args[0]]
    left, top = min(box.x for box in boxes), min(box.y for box in boxes)
    right, bottom = max(box.x + box.width for box in boxes), max(box.y + box.height for box in boxes)
    self.assertEqual((left, top, right - left, bottom - top), BAR)

  def test_the_users_layout_has_room_for_it(self):
    doc = validate_document(json.loads(LAYOUT_FILE.read_text(encoding="utf-8")))
    state = NS(customization=doc, viewport_width=2160., right_hand_drive=False)
    icon = placement(doc, "large", "driver_monitor")
    cx, cy = cam.sign_center(state, 330.)
    radius = cam.CLOCK_SIGN_RADIUS
    for name, box in (("clock", CLOCK_BOX), ("driver icon", (icon["x"], icon["y"], *widget_size(doc, Profile.LARGE, "driver_monitor"))),
                      ("camera sign", (cx - radius, cy - radius, 2 * radius + cam.TEXT_GAP + 330., 2 * radius)),
                      ("navigation card", navi.card_rect(state)), ("lanes", CENTRE_LANES), ("car ahead", lead.CARD)):
      with self.subTest(other=name):
        self.assertFalse(overlap(BAR, box))
    drive = Drive()
    drive.road = replace(drive.road, customization=doc)
    self.assertEqual(drive.run(5, **LEAD), 1)

  def test_left_out_when_the_hud_card_has_the_corner(self):
    self.assertTrue(overlap(BAR, hud.CARD))
    x, y = hud.DM_PLACEMENT   # the card needs the driver icon moved to its right, and then there is no bar
    drive = Drive()
    drive.road = replace(drive.road, customization=self.document(driver_monitor={"x": x, "y": y}))
    self.assertEqual(drive.run(5, **LEAD), 0)
    self.assertFalse(drive.bar.enabled)


if __name__ == "__main__":
  unittest.main()
