"""The green light notice from the wide camera (2026-12-26): a notice only, text first, a short quiet sound two seconds later
if the car still stands. All pictures and scenes are made up."""
import importlib.metadata
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.starpilot import green_light as gl
from openpilot.starpilot.audio import departure_alert
from openpilot.starpilot.audio.departure_alert import DURATION_NS, GREEN_SOUND_AFTER_NS, DepartureNotifications, departure_alerts
from openpilot.starpilot.conditional_mode.tests.test_projection import FakeSubMaster, serialized_scene

HEIGHT, WIDTH = 604, 964  # the colour planes of the comma 3 wide camera
RED, GREEN, SKY = (118, 190), (160, 20), (146, 100)  # (U, V) as measured on real lamps and sky
SECOND = 1_000_000_000
NOW, DRIVE, TICK = 100 * SECOND, 90 * SECOND, 50_000_000
CP = NS(openpilotLongitudinalControl=True, pcmCruise=False, carFingerprint="CHEVROLET_BOLT_CC_2018_2021", passive=False,
        dashcamOnly=False, notCar=False, radarUnavailable=True)


def picture(*lit):
  """Colour planes with round lamps: (colour, x, y, diameter)."""
  u, v = np.full((HEIGHT, WIDTH), SKY[0], np.uint8), np.full((HEIGHT, WIDTH), SKY[1], np.uint8)
  ys, xs = np.mgrid[:HEIGHT, :WIDTH]
  for colour, x, y, size in lit:
    inside = (xs - x) ** 2 + (ys - y) ** 2 <= (size / 2) ** 2
    u[inside], v[inside] = colour
  return u, v


def head(state, x, y, size=7.0, pitch=2.0):
  """One signal: red, amber, arrow, green in a row."""
  step = size * pitch
  return {"red": [(RED, x, y, size)], "green": [(GREEN, x + 3 * step, y, size)], "off": [],
          "red+arrow": [(RED, x, y, size), (GREEN, x + 2 * step, y, size)],
          "green+arrow": [(GREEN, x + 3 * step, y, size), (GREEN, x + 2 * step, y, size * 0.7)]}[state]


def watch(scenes, rolling=False, watcher=None):
  """[(seconds, lamps)] -> times at which the light turned green for us."""
  watcher = watcher or gl.SignalWatch()
  out, now = [], 0.0
  for seconds, lit in scenes:
    for _ in range(round(seconds / gl.INTERVAL_S)):
      if watcher.update(now, *gl.lamps(*picture(*lit)), rolling=rolling):
        out.append(now)
      now += gl.INTERVAL_S
  return out


class TestLamps(unittest.TestCase):
  def test_finds_red_and_green_lamps_where_they_are(self):
    red, green = gl.lamps(*picture((RED, 430, 224, 5), (RED, 630, 130, 9), (GREEN, 500, 140, 7)))
    self.assertEqual([(round(x), round(y)) for x, y, _ in sorted(red)], [(430, 224), (630, 130)])
    self.assertEqual([(round(x), round(y)) for x, y, _ in green], [(500, 140)])

  def test_what_is_not_a_lamp(self):
    u, v = picture((RED, 480, 320, 7), (RED, 30, 200, 7), (RED, 480, 10, 7))  # brake lights, the window frame, the edge
    v[100:103, 300:400] = 190  # a stripe
    v[100:200, 600:700] = 190  # a red bus
    v[250, 500:502] = 190      # a speck
    self.assertEqual(gl.lamps(u, v), ([], []))
    self.assertEqual(gl.lamps(*picture()), ([], []))

  def test_patches_of_any_shape_are_put_together(self):
    mask = np.zeros((12, 20), bool)
    mask[2:8, 1] = mask[2:8, 7] = mask[8, 1:8] = True  # a U: two arms that meet below
    mask[3, 12] = mask[4, 13] = mask[5, 12] = mask[4, 11] = mask[4, 12] = True  # touches by corners
    with mock.patch.object(gl, "MIN_AREA", 1):
      self.assertEqual(gl.spots(mask), [(12.0, 4.0, 5)])  # the U is one patch, too hollow for a lamp
      mask[2:8, 2:7] = True
      self.assertEqual(sorted(area for _, _, area in gl.spots(mask)), [5, 49])

  def test_a_picture_full_of_colour_is_skipped_quickly(self):
    u, v = np.random.default_rng(1).integers(0, 255, (2, HEIGHT, WIDTH), np.uint8)
    since = time.process_time()
    self.assertEqual(gl.lamps(u, v), ([], []))
    self.assertLess(time.process_time() - since, 1.0)


class TestSignalWatch(unittest.TestCase):
  def test_red_to_green(self):
    for name, states in {"straight": ("red", "green"), "with arrow": ("red", "green+arrow"), "after a left phase": ("red+arrow", "red", "green")}.items():
      with self.subTest(name):
        *before, last = [head(state, 430, 220) + head(state, 520, 222) for state in states]
        got = watch([(3.0, lit) for lit in before] + [(3.0, last)])
        self.assertEqual(len(got), 1)  # once, also with two heads
        self.assertAlmostEqual(got[0], 3.0 * len(before) + 0.5, delta=0.01)

  def test_three_lamp_signals_near_and_far(self):
    for size, across in ((4.0, 14), (5.0, 20), (9.0, 27)):  # as measured
      with self.subTest(size=size):
        self.assertEqual(len(watch([(2.0, [(RED, 450, 200, size)]), (2.0, [(GREEN, 450 + across, 200 - across * 0.15, size)])])), 1)

  def test_red_with_a_left_arrow_stays_red(self):
    self.assertEqual(watch([(3.0, head("red", 430, 220)), (8.0, head("red+arrow", 430, 220)), (3.0, head("red", 430, 220))]), [])

  def test_left_turn_signal_goes_while_ours_stays_red(self):
    left, ours = head("green", 400, 220), head("red", 500, 220)
    self.assertEqual(watch([(3.0, head("red", 400, 220) + ours), (5.0, left + ours)]), [])

  def test_next_crossing_goes_while_ours_stays_red(self):
    far = 470, 260, 5.0
    self.assertEqual(watch([(3.0, head("red", *far) + head("red", 430, 160, 8.0)), (5.0, head("green", *far) + head("red", 430, 160, 8.0))]), [])

  def test_pedestrian_and_bicycle_signals_do_not_count(self):
    self.assertEqual(watch([(3.0, [(RED, 600, 240, 6)]), (5.0, [(GREEN, 600, 254, 6)])]), [])  # green below red
    self.assertEqual(watch([(3.0, head("red", 430, 220) + [(RED, 600, 240, 6)]), (5.0, head("red", 430, 220) + [(GREEN, 600, 254, 6)])]), [])

  def test_a_green_lamp_somewhere_else_does_not_count(self):
    for name, dx, dy in (("left of the red one", -21, 0), ("touching it", 7, 0), ("far to the right", 90, 0), ("lower right", 21, 15), ("upper right", 21, -15)):
      with self.subTest(name):
        self.assertEqual(watch([(3.0, [(RED, 450, 200, 7)]), (5.0, [(GREEN, 450 + dx, 200 + dy, 7)])]), [])
    for size in (3.0, 16.0):  # not the same kind of lamp
      with self.subTest(size=size):
        self.assertEqual(watch([(3.0, [(RED, 450, 200, 7)]), (5.0, [(GREEN, 480, 200, size)])]), [])

  def test_a_red_lamp_elsewhere_does_not_hide_the_change(self):
    truck = [(RED, 264, 228, 6)]  # measured: the top brake light of a truck in the next lane
    self.assertEqual(len(watch([(3.0, truck + head("red", 449, 241)), (3.0, truck + head("green", 449, 241))])), 1)

  def test_needs_a_steady_red_before_and_a_steady_green_after(self):
    red, green = head("red", 430, 220), head("green", 430, 220)
    self.assertEqual(watch([(0.5, red), (3.0, green)]), [])   # a short red flash
    self.assertEqual(watch([(5.0, green)]), [])               # green all along
    self.assertEqual(watch([(3.0, red), (0.5, green), (3.0, red)]), [])
    self.assertEqual(watch([(3.0, red), (2.0, []), (3.0, green)]), [])  # a bus was in between: not sure, so quiet
    self.assertEqual(watch([(3.0, red), (6.0, [])]), [])

  def test_both_lamps_in_one_picture_at_the_change(self):
    red, green = head("red", 430, 220), head("green", 430, 220)
    self.assertEqual(len(watch([(3.0, red), (0.25, red + green), (3.0, green)])), 1)

  def test_the_next_change_counts_again(self):
    red, green = head("red", 430, 220), head("green", 430, 220)
    self.assertEqual(len(watch([(3.0, red), (4.0, green), (3.0, red), (4.0, green)])), 2)

  def test_while_the_car_rolls_up_to_the_line(self):
    now, watcher, got = 0.0, gl.SignalWatch(), []
    for tick in range(24):
      state = "red" if tick < 14 else "green"
      if watcher.update(now, *gl.lamps(*picture(*head(state, 430 - 2 * tick, 220 - 2 * tick))), rolling=True):
        got.append(tick)
      now += gl.INTERVAL_S
    self.assertEqual(got, [16])


class TestWatcher(unittest.TestCase):
  def setUp(self):
    self.state, self.notes, self.looks = "red", [], 0

  def camera(self):
    self.looks += 1
    return picture(*head(self.state, 430, 220))

  def drive(self, watcher, start, seconds, speed=0.0, ahead=False):
    return [watcher.step(start + i * gl.INTERVAL_S, speed, ahead) for i in range(round(seconds / gl.INTERVAL_S))]

  def test_leaves_one_note(self):
    watcher = gl.Watcher(self.camera, self.notes.append)
    self.drive(watcher, 10.0, 3.0)
    self.state = "green"
    self.drive(watcher, 13.0, 3.0)
    self.assertEqual(self.notes, [round(13.5 * SECOND)])

  def test_does_not_look_while_driving_or_waiting_behind_a_car(self):
    watcher = gl.Watcher(self.camera, self.notes.append)
    self.assertFalse(any(self.drive(watcher, 10.0, 3.0, speed=10.0)))
    self.assertEqual(self.looks, 0)
    self.assertEqual(self.drive(watcher, 13.0, 4.0, ahead=True), [True] * 8 + [False] * 8)  # sure after two seconds
    self.assertEqual(self.looks, 8)
    self.assertTrue(all(self.drive(watcher, 17.0, 1.0)))

  def test_forgets_the_last_crossing(self):
    watcher = gl.Watcher(self.camera, self.notes.append)
    self.drive(watcher, 10.0, 3.0)
    self.drive(watcher, 13.0, 0.5, speed=10.0)
    self.state = "green"
    self.drive(watcher, 13.5, 3.0)
    self.assertEqual(self.notes, [])

  def test_no_picture(self):
    watcher = gl.Watcher(lambda: None, self.notes.append)
    self.assertTrue(all(self.drive(watcher, 10.0, 3.0)))
    self.assertEqual(self.notes, [])

  def test_reads_the_colour_planes_out_of_the_camera_buffer(self):
    stride, start = 2048, 2048 * 1216  # rows are longer than the picture, and there is a gap after the brightness
    u, v = picture((RED, 430, 220, 7))
    raw = np.zeros(start + stride * HEIGHT + 4096, np.uint8)
    colours = raw[start:start + stride * HEIGHT].reshape(HEIGHT, stride)
    colours[:, 0:2 * WIDTH:2], colours[:, 1:2 * WIDTH:2] = u, v
    clock = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    client = mock.Mock(stride=stride, width=2 * WIDTH, height=2 * HEIGHT, uv_offset=start, timestamp_eof=clock)
    client.recv.return_value = NS(data=raw)
    camera = gl.WideCamera()
    camera.client = client
    planes = camera()
    np.testing.assert_array_equal(planes[0], u)
    np.testing.assert_array_equal(planes[1], v)
    client.timestamp_eof = clock - 2 * SECOND
    self.assertIsNone(camera())  # an old picture
    client.timestamp_eof, client.recv.return_value = clock, NS(data=raw[:-stride * 8])
    self.assertIsNone(camera())  # cut short
    client.recv.return_value = None
    self.assertIsNone(camera())
    client.is_connected.return_value, client.connect.return_value = False, False
    self.assertIsNone(camera())


def notices(green_at=5.0, *, gear="low", gas_at=None, left=False, lead=None, on=True, seconds=12.0, stands_from=0.0, model_clears_at=None, off=()):
  """Ticks of one stop -> (kind, stamp) and the seconds in which it was shown. The model sees nothing, as at a real stop line."""
  with tempfile.TemporaryDirectory() as d:
    params, note = Params(d + "/params"), d + "/note.json"
    path = Path(params.get_param_path("GreenLightAlert"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"1" if on else b"0")
    owner, out = DepartureNotifications(params), {}
    owner.green.read = lambda: gl.read_note(note)
    planner = NS(mpc=NS(params=np.array([[0.0, 0.0, 0.0, 0.0, 1.45]])))
    for tick in range(round(seconds * 20)):
      now, at = NOW + tick * TICK, tick / 20
      if green_at is not None and tick == round(green_at * 20):
        gl.write_note(now, note)
      stands = at >= stands_from
      gone = model_clears_at is not None and at >= model_clears_at
      scene = {k: v.as_builder() for k, v in serialized_scene(now, speed=0.0 if stands else 1.0 if model_clears_at is None else 10.0, standstill=stands, horizon=80.0 if gone else 30.0,
                                                              lead_present=lead is not None, lead_distance=lead or 50.0, lead_speed=0.0).items()}
      car = scene["carState"]
      car.gearShifter, car.gasPressed, car.leftBlinker = gear, gas_at is not None and at >= gas_at, left
      scene["controlsState"].curvature = 0.0
      model = scene["modelV2"]
      model.action.shouldStop = not gone
      if model_clears_at is None:
        model.timestampEof = now - SECOND  # not usable for the model's own notice
      ahead = scene["radarState"].leadOne
      ahead.radar, ahead.radarTrackId, ahead.modelProb, ahead.yRel = False, -1, 0.95 if lead else 0.0, 0.0
      scene["deviceState"] = NS(started="parked" not in off, startedMonoTime=DRIVE)
      sm = FakeSubMaster(scene, now)
      for name in ("valid", "alive", "seen"):
        getattr(sm, name)["deviceState"] = True
      sm.logMonoTime["deviceState"], sm.recv_time["deviceState"] = now, now / 1e9
      sm.all_checks = lambda names: "stale" not in off
      kind, stamp = owner.sample(sm, CP, planner, clocks=(now, now, 0))
      if kind:
        out.setdefault((kind, (stamp - NOW) / SECOND), []).append(at)
    return {key: (times[0], times[-1]) for key, times in out.items()}


class TestNotice(unittest.TestCase):
  def test_told_once_and_for_three_seconds(self):
    for gear in ("low", "drive"):
      with self.subTest(gear=gear):
        self.assertEqual(notices(gear=gear), {(1, 5.0): (5.0, 7.95)})

  def test_ends_when_the_driver_goes(self):
    self.assertEqual(notices(gas_at=6.0), {(1, 5.0): (5.0, 5.95)})
    self.assertEqual(notices(gas_at=4.0), {})

  def test_the_light_changed_just_before_the_car_stood(self):
    self.assertEqual(notices(stands_from=6.0), {(1, 6.0): (6.0, 8.95)})
    self.assertEqual(notices(stands_from=9.0), {})  # too long ago

  def test_quiet(self):
    for name, scene in {"no change": {"green_at": None}, "left turn signal": {"left": True}, "a car ahead": {"lead": 6.0}, "in park": {"gear": "park"},
                        "in reverse": {"gear": "reverse"}, "switched off": {"on": False}, "parked": {"off": ("parked",)}, "old data": {"off": ("stale",)}}.items():
      with self.subTest(name):
        self.assertEqual(notices(**scene), {})

  def test_a_car_far_ahead_does_not_matter(self):
    self.assertEqual(list(notices(lead=30.0)), [(1, 5.0)])

  def test_not_told_twice_when_the_model_sees_it_too(self):
    self.assertEqual(notices(green_at=None, stands_from=3.0, model_clears_at=5.0), {(1, 5.0): (5.0, 7.95)})  # the model alone, as before
    self.assertEqual(notices(green_at=5.5, stands_from=3.0, model_clears_at=5.0), {(1, 5.0): (5.0, 7.95)})
    self.assertEqual(notices(green_at=5.0, stands_from=3.0, model_clears_at=9.0), {(1, 5.0): (5.0, 7.95)})

  def test_the_note(self):
    with tempfile.TemporaryDirectory() as d:
      path = d + "/note.json"
      self.assertEqual(gl.read_note(path), 0)
      gl.write_note(123, path)
      self.assertEqual(gl.read_note(path), 123)
      for text in ("", "{", "[]", "{}", '{"green_ns": "5"}', '{"green_ns": -5}', '{"green_ns": true}', '{"green_ns": 1.5}', "5"):
        Path(path).write_text(text)
        self.assertEqual(gl.read_note(path), 0, text)

  def test_a_note_from_before_this_drive_or_from_the_future(self):
    for stamp in (DRIVE - 1, NOW + SECOND):
      notice = gl.GreenNotice(read=lambda stamp=stamp: stamp)
      got = notice.step(now_ns=NOW, model_ns=NOW, drive=DRIVE, waiting=True, ahead=False, enabled=True, told=False, duration_ns=DURATION_NS)
      self.assertEqual(got, (0, 0))


class TestAlert(unittest.TestCase):
  def alert(self, kind, age_ns):
    plan = NS(departureAlertKind=kind, departureAlertMonoTime=NOW - age_ns, version=1, driveStartMonoTime=DRIVE,
              modelMonoTime=NOW - TICK // 2, sourcePlanMonoTime=NOW - TICK // 2)
    sm = FakeSubMaster({"starpilotLongitudinalPlan": plan, "deviceState": NS(started=True, startedMonoTime=DRIVE)}, NOW)
    for name in ("starpilotLongitudinalPlan", "deviceState"):
      sm.logMonoTime[name], sm.recv_time[name] = NOW - TICK // 2, (NOW - TICK // 2) / 1e9
    sm.all_checks = lambda names: True
    from opendbc.car.structs import car
    cs = car.CarState.new_message(canValid=True, standstill=True, gearShifter="low")
    alert, = departure_alerts(sm, cs, enabled=(True, True), now_ns=NOW, car_ns=NOW - 5_000_000, car_valid=True)
    return alert.alert_text_1, alert.audible_alert

  def test_text_first_and_the_sound_only_if_the_car_still_stands(self):
    from openpilot.selfdrive.selfdrived.events import AudibleAlert
    self.assertEqual(self.alert(1, TICK), ("Green Light", AudibleAlert.none))
    self.assertEqual(self.alert(1, GREEN_SOUND_AFTER_NS - 1), ("Green Light", AudibleAlert.none))
    self.assertEqual(self.alert(1, GREEN_SOUND_AFTER_NS), ("Green Light", AudibleAlert.prompt))
    self.assertEqual(self.alert(2, TICK), ("Lead Vehicle Departing", AudibleAlert.prompt))  # as before
    self.assertLess(GREEN_SOUND_AFTER_NS + SECOND // 2, DURATION_NS)  # time enough for the sound

  def test_a_small_sound_of_its_own(self):
    from openpilot.selfdrive.ui import soundd
    from openpilot.starpilot.audio.axis_alerts import AxisAlerts
    from openpilot.starpilot.audio.sound_pack import read_wav
    prompt = soundd.AudibleAlert.prompt
    owner = soundd.Soundd.__new__(soundd.Soundd)
    owner.loaded_sounds = {key: np.zeros(100, np.float32) for key in soundd.sound_list}
    owner.axis_alerts, owner.selfdrive_timeout_alert, owner.pending_stop = AxisAlerts(), False, False

    def hear(alert_type):
      owner.current_alert = owner.current_sound = soundd.AudibleAlert.none
      owner.current_sound_frame = 0
      state = NS(alertSound=NS(raw=prompt), alertType=alert_type)
      with mock.patch.object(AxisAlerts, "update", lambda self, sm, alert, now: alert):
        owner.get_audible_alert(type("SM", (dict,), {"updated": {"selfdriveState": True}})(selfdriveState=state))
      return owner.current_alert, owner.current_sound
    self.assertEqual(hear(departure_alert.ALERT_TYPES[0]), (prompt, soundd.GREEN_LIGHT))
    self.assertEqual(hear(departure_alert.ALERT_TYPES[1]), (prompt, prompt))
    self.assertEqual(hear("laneChangeBlocked/warning"), (prompt, prompt))
    self.assertEqual(owner.alert_volume_key(prompt), "PromptVolume")  # its loudness follows the saved prompt volume

    assets = Path(BASEDIR) / "openpilot/selfdrive/assets"
    name, plays, _ = soundd.sound_list[soundd.GREEN_LIGHT]
    small = read_wav(assets / "sounds" / name)
    self.assertEqual(plays, 1)
    self.assertLessEqual(len(small), 0.2 * soundd.SAMPLE_RATE)
    for usual in ("sounds_starpilot/warning_1.wav", "sounds/warning.wav"):
      other = read_wav(assets / usual)
      self.assertLess(np.abs(small).max(), 0.6 * np.abs(other).max(), usual)
      self.assertLess((small ** 2).sum(), 0.15 * (other ** 2).sum(), usual)
    self.assertGreater(np.abs(small).max(), 0.2)  # still there

  def test_the_note_file_is_what_both_sides_use(self):
    self.assertEqual(gl.read_note.__defaults__, (gl.NOTE_PATH,))
    self.assertEqual(gl.write_note.__defaults__, (gl.NOTE_PATH,))
    self.assertTrue(gl.NOTE_PATH.startswith("/dev/shm/"))
    with tempfile.TemporaryDirectory() as d:
      gl.write_note(5, d + "/x")
      self.assertEqual(json.loads(Path(d + "/x").read_text()), {"green_ns": 5})


CHILD = """
import sys
from openpilot.starpilot import green_light
green_light.write_note.__defaults__ = (sys.argv[1],)
green_light.main()
"""


class TestWholeProcess(unittest.TestCase):
  def test_from_the_camera_stream_to_the_note(self):
    """The real process on a private message bus, with a made-up camera."""
    from msgq.visionipc import VisionIpcServer
    from openpilot.cereal import messaging
    from openpilot.cereal.visionipc import VisionStreamType
    prefix = f"green_light_test_{os.getpid()}"
    bus = Path("/dev/shm") / f"msgq_{prefix}"
    child = None
    with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"OPENPILOT_PREFIX": prefix}):
      bus.mkdir()
      try:
        pm = messaging.PubMaster(["carState", "radarState"])
        server = VisionIpcServer("camerad")
        server.create_buffers(VisionStreamType.VISION_STREAM_WIDE_ROAD, 4, 2 * WIDTH, 2 * HEIGHT)
        server.start_listener()
        frames = {}
        for state in ("red", "green"):
          colours = np.stack(picture(*head(state, 430, 220)), axis=-1)
          frames[state] = np.concatenate((np.full(4 * WIDTH * HEIGHT, 120, np.uint8), colours.ravel())).tobytes()
        note = d + "/note.json"
        child = subprocess.Popen([sys.executable, "-c", CHILD, note], cwd=BASEDIR)
        green_at = start = time.monotonic()
        count = 0
        while time.monotonic() - start < 40 and not os.path.exists(note):
          now = time.monotonic()
          for name in ("carState", "radarState"):
            pm.send(name, messaging.new_message(name, valid=True))
          state, count = "green" if now - start > 12 else "red", count + 1
          green_at = green_at if state == "green" else now
          stamp = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
          server.send(VisionStreamType.VISION_STREAM_WIDE_ROAD, frames[state], count, stamp, stamp)
          time.sleep(0.05)
        told = gl.read_note(note) / SECOND
        self.assertTrue(green_at + 0.2 < told < green_at + 2.0, (green_at, told))
        self.assertIsNone(child.poll())
        child.send_signal(signal.SIGINT)
        child.wait(10)
      finally:
        if child is not None and child.poll() is None:
          child.kill()
          child.wait()
        shutil.rmtree(bus, ignore_errors=True)


UPSTREAM = ("openpilot/starpilot/audio/tests/test_departure_alert.py", "openpilot/starpilot/audio/tests/test_stock_event_parity.py",
            "openpilot/starpilot/audio/tests/test_complete_alert_assets.py", "openpilot/starpilot/audio/tests/test_builtin_sounds.py",
            "openpilot/starpilot/audio/tests/test_soundd_output.py", "openpilot/starpilot/ui/tests/test_sounds_settings.py",
            "openpilot/selfdrive/ui/tests/test_soundd_critical_merge.py")


def has_pytest():
  try:
    return bool(importlib.metadata.version("pytest"))
  except importlib.metadata.PackageNotFoundError:
    return False


@unittest.skipUnless(has_pytest(), "no pytest on the comma")
class TestUpstreamSoundChecks(unittest.TestCase):
  """StarPilot's own checks of the notices and sounds: not part of our CI list, and this change touches them."""

  def test_they_still_pass(self):
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "--import-mode=importlib", *UPSTREAM], cwd=BASEDIR, capture_output=True, text=True, check=False)
    self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-6000:])


if __name__ == "__main__":
  unittest.main()
