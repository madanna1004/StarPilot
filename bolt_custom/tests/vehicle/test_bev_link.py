"""The driving picture for the CommaBev phone app: right bytes, no position, no work without an app, a bad link harms nothing."""
import asyncio
import json
import math
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

try:
  import aiohttp
  from aiohttp import web  # noqa: F401
except ImportError:  # CI has no aiohttp; the module only needs the name at import time
  aiohttp = types.ModuleType("aiohttp")
  aiohttp.WSMsgType = types.SimpleNamespace(TEXT=1)
  aiohttp.web = types.SimpleNamespace()
  sys.modules["aiohttp"] = aiohttp
REAL_CONNECTION = hasattr(aiohttp, "ClientSession")  # not with a stand-in, this one or another test file's

from openpilot.cereal import messaging
from openpilot.starpilot.navigation import bev_link
from openpilot.starpilot.navigation.carrot_bridge import TURN_TYPES

# The app's side of the format, written down from CarrotPilot's tables (compact_state.py), apart from the code under test.
XYZ = (("x", "cm"), ("y", "mm"), ("z", "mm"))
LEAD = tuple((n, "f") for n in ("dRel", "yRel", "vRel", "aRel", "vLead", "aLead", "dPath", "vLat", "vLeadK", "aLeadK")) + (
  ("fcw", "B"), ("status", "B"), ("aLeadTau", "f"), ("modelProb", "f"), ("radar", "B"), ("radarTrackId", "i"), ("jLead", "f"), ("score", "f"))
TABLES = {
  "carState": (1, (("vEgo", "f"), ("aEgo", "f"), ("vEgoCluster", "f"), ("vCruiseCluster", "f"), ("steeringAngleDeg", "f"), ("brakeHoldActive", "B"),
                   ("softHoldActive", "h"), ("carrotCruise", "h"), ("gearStep", "h"), ("useLaneLineSpeed", "f"), ("brakeLights", "B"),
                   ("leftBlindspot", "B"), ("rightBlindspot", "B"), ("leftLaneLine", "h"), ("rightLaneLine", "h"), ("gearShifter", "B"),
                   ("leftBlinker", "B"), ("rightBlinker", "B"), ("fuelGauge", "f"), ("ureaGauge", "f"), ("fl", "f"), ("fr", "f"), ("rl", "f"),
                   ("rr", "f"), ("evModeValid", "B"), ("evModeActive", "B"))),
  "controlsState": (2, (("enabled", "B"), ("vCruiseCluster", "f"), ("activeLaneLine", "B"), ("curvature", "f"), ("desiredCurvature", "f"),
                        ("actualLateralAccel", "f"), ("desiredLateralAccel", "f"), ("lateralOutput", "f"))),
  "carrotMan": (5, tuple((n, "i") for n in ("activeCarrot", "nRoadLimitSpeed", "xSpdType", "xSpdLimit", "xSpdDist", "xSpdCountDown", "xTurnInfo",
                                            "xDistToTurn", "xTurnCountDown")) +
                (("atcType", "text"), ("szPosRoadName", "text"), ("szTBTMainText", "text"), ("desiredSpeed", "i"), ("xPosLat", "f"), ("xPosLon", "f"),
                 ("xPosAngle", "f"), ("xPosSpeed", "f"), ("trafficState", "i"), ("nGoPosDist", "i"), ("nGoPosTime", "i"), ("szSdiDescr", "text"),
                 ("naviPaths", "text"), ("desiredSource", "text"), ("vehicleNaviActive", "B"), ("vehicleNaviSpeed", "i"),
                 ("vehicleNaviSectionActive", "B"), ("vehicleNaviAvailable", "B"), ("vehicleNaviCurveCurrentSpeed", "f"),
                 ("vehicleNaviCurveIsRamp", "B"), ("vehicleNaviJunctionType", "B"), ("vehicleNaviJunctionSide", "B"),
                 ("vehicleNaviJunctionDistance", "i"))),
  "selfdriveState": (6, (("enabled", "B"), ("personality", "B"), ("alertStatus", "B"), ("alertSize", "B"), ("alertType", "text"),
                         ("alertText1", "text"), ("alertText2", "text"))),
  "modelV2": (9, (("frameId", "I"), ("frameIdExtra", "I"), ("position", XYZ), ("velocity", (("x", "scm"),)), ("laneLines", [XYZ]),
                  ("laneLineProbs", "floats"), ("roadEdges", [XYZ]), ("roadEdgeStds", "floats"),
                  ("leadsV3", [(("prob", "f"), ("x", "cm"), ("y", "floats"), ("v", "floats"))]), ("laneLineStds", "floats"), ("frameAge", "i"),
                  ("frameDropPerc", "f"), ("modelExecutionTime", "f"))),
  "radarState": (13, tuple((n, LEAD) for n in ("leadOne", "leadTwo", "leadRight", "leadLeft")) +
                 tuple((n, [LEAD]) for n in ("leadsLeft", "leadsCenter", "leadsRight", "leadsLeft2", "leadsRight2", "leadsCutIn"))),
}


class Reader:
  def __init__(self, data):
    self.data, self.at = data, 0

  def take(self, form):
    values = struct.unpack_from("<" + form, self.data, self.at)
    self.at += struct.calcsize("<" + form)
    return values

  def field(self, kind):
    if isinstance(kind, list):
      return [self.fields(kind[0]) for _ in range(self.take("B")[0])]
    if isinstance(kind, tuple):
      return self.fields(kind)
    if kind == "text":
      size = self.take("H")[0]
      self.at += size
      return self.data[self.at - size:self.at].decode()
    if kind in ("cm", "scm", "mm", "floats"):
      form, scale = {"cm": ("H", 100), "scm": ("h", 100), "mm": ("h", 1000), "floats": ("f", 1)}[kind]
      size = self.take("H")[0]
      return [v / scale for v in self.take(f"{size}{form}")]
    return self.take(kind)[0]

  def fields(self, table):
    return {name: self.field(kind) for name, kind in table}


def decode(service, body):
  reader = Reader(body)
  out = reader.fields(TABLES[service][1])
  assert reader.at == len(body), f"{service}: {len(body) - reader.at} bytes left over"
  return out


def split_batch(data):
  magic, count = struct.unpack_from("<4sH", data)
  assert magic == b"CVB1"
  at, out = 6, {}
  for _ in range(count):
    size = struct.unpack_from("<I", data, at)[0]
    part = data[at + 4:at + 4 + size]
    at += 4 + size
    magic, number, zero, sequence = struct.unpack_from("<4sBBH", part)
    assert magic == b"CVS1" and zero == 0
    out[number] = (sequence, part[8:])
  assert at == len(data)
  return out


def message(service, fill):
  msg = messaging.new_message(service)
  fill(getattr(msg, service))
  return getattr(msg.as_reader(), service)


def made_up_road(m):
  m.frameId, m.frameIdExtra, m.frameAge, m.frameDropPerc, m.modelExecutionTime = 77, 78, 2, 1.5, 0.03
  m.position.x, m.position.y, m.position.z = [0.0, 1.234, 700.0], [0.0, -0.5, 40.0], [1.2, 1.1, -40.0]
  m.velocity.x = [-1.5, 10.0, 12.25]
  m.init("laneLines", 4)
  for i, line in enumerate(m.laneLines):
    line.x, line.y, line.z = [0.0, 5.0], [i - 1.5, i - 1.25], [0.1, 0.2]
  m.laneLineProbs, m.laneLineStds = [0.1, 0.9, 0.8, 0.2], [0.5, 0.25, 0.25, 0.5]
  m.init("roadEdges", 2)
  for i, line in enumerate(m.roadEdges):
    line.x, line.y, line.z = [1.0], [i * 8 - 4.0], [0.0]
  m.roadEdgeStds = [0.75, 1.0]
  m.init("leadsV3", 3)
  m.leadsV3[0].prob, m.leadsV3[0].x, m.leadsV3[0].y, m.leadsV3[0].v = 0.5, [30.0, 31.5], [0.25, 0.5], [9.0, 9.5]


NAVI = {"maneuver": "turn", "modifier": "right", "distance_m": 180, "text": "비밀로 우회전", "near": "비밀동", "far": "비밀시", "road": "비밀대로",
        "goal_distance_m": 5300, "goal_seconds": 840, "speed": {"road_limit_kph": 50, "cam_type": 1, "cam_limit_kph": 50, "cam_distance_m": 320}}


class TestBytes(unittest.TestCase):
  def near(self, got, want):
    for key, value in want.items():
      if isinstance(value, list):
        self.assertEqual(len(got[key]), len(value), key)
        for a, b in zip(got[key], value, strict=True):
          self.assertAlmostEqual(a, b, 3, key)
      else:
        self.assertAlmostEqual(got[key], value, 4, key)

  def test_numbers_of_the_services(self):
    self.assertEqual(bev_link.SERVICE_ID, {name: table[0] for name, table in TABLES.items()})

  def test_car(self):
    def fill(cs):
      cs.vEgo, cs.aEgo, cs.vEgoCluster, cs.vCruiseCluster, cs.steeringAngleDeg = 12.5, -0.75, 12.75, 60.0, -8.5
      cs.leftBlindspot, cs.rightBlinker, cs.fuelGauge, cs.gearShifter = True, True, 0.5, "low"
    got = decode("carState", bev_link.car_state(message("carState", fill)))
    self.near(got, {"vEgo": 12.5, "aEgo": -0.75, "vEgoCluster": 12.75, "vCruiseCluster": 60.0, "steeringAngleDeg": -8.5, "leftBlindspot": 1,
                    "rightBlindspot": 0, "leftBlinker": 0, "rightBlinker": 1, "fuelGauge": 0.5, "gearShifter": 6, "brakeLights": 0, "evModeValid": 0})
    for pedal in ("brakePressed", "regenBraking"):
      got = decode("carState", bev_link.car_state(message("carState", lambda cs, pedal=pedal: setattr(cs, pedal, True))))
      self.assertEqual(got["brakeLights"], 1)
    self.assertEqual({str(name) for name in message("carState", lambda cs: None).schema.fields["gearShifter"].schema.enumerants} - set(bev_link.GEARS), set())

  def test_controls(self):
    def fill(cs):
      cs.deprecated.enabled, cs.deprecated.vCruiseCluster, cs.curvature, cs.desiredCurvature = True, 70.0, 0.01, 0.02
      torque = cs.lateralControlState.init("torqueState")
      torque.actualLateralAccel, torque.desiredLateralAccel, torque.output = 0.5, 0.75, -0.25
    self.near(decode("controlsState", bev_link.controls_state(message("controlsState", fill))),
              {"enabled": 1, "vCruiseCluster": 70.0, "activeLaneLine": 0, "curvature": 0.01, "desiredCurvature": 0.02, "actualLateralAccel": 0.5,
               "desiredLateralAccel": 0.75, "lateralOutput": -0.25})
    other = message("controlsState", lambda cs: cs.lateralControlState.init("debugState"))
    self.near(decode("controlsState", bev_link.controls_state(other)), {"lateralOutput": 0.0})

  def test_alert(self):
    def fill(ss):
      ss.enabled, ss.personality, ss.alertStatus, ss.alertSize = True, "relaxed", "critical", "mid"
      ss.alertType, ss.alertText1, ss.alertText2 = "a/b", "운전대를 잡으세요", ""
    self.assertEqual(decode("selfdriveState", bev_link.selfdrive_state(message("selfdriveState", fill))),
                     {"enabled": 1, "personality": 2, "alertStatus": 2, "alertSize": 2, "alertType": "a/b", "alertText1": "운전대를 잡으세요", "alertText2": ""})

  def test_road(self):
    got = decode("modelV2", bev_link.model(message("modelV2", made_up_road)))
    self.near(got, {"frameId": 77, "frameIdExtra": 78, "frameAge": 2, "frameDropPerc": 1.5, "modelExecutionTime": 0.03,
                    "laneLineProbs": [0.1, 0.9, 0.8, 0.2], "laneLineStds": [0.5, 0.25, 0.25, 0.5], "roadEdgeStds": [0.75, 1.0]})
    # beyond the range of the format: cut at its end, never wrapped around
    self.near(got["position"], {"x": [0.0, 1.23, 655.35], "y": [0.0, -0.5, 32.767], "z": [1.2, 1.1, -32.768]})
    self.near(got["velocity"], {"x": [-1.5, 10.0, 12.25]})
    self.assertEqual([line["y"] for line in got["laneLines"]], [[-1.5, -1.25], [-0.5, -0.25], [0.5, 0.75], [1.5, 1.75]])
    self.assertEqual([line["y"] for line in got["roadEdges"]], [[-4.0], [4.0]])
    self.assertEqual(got["leadsV3"], [{"prob": 0.5, "x": [30.0, 31.5], "y": [0.25], "v": [9.0]}] + [{"prob": 0.0, "x": [], "y": [], "v": []}] * 2)

  def test_road_with_nothing_or_nonsense_in_it(self):
    empty = decode("modelV2", bev_link.model(message("modelV2", lambda m: None)))
    self.assertEqual((empty["laneLines"], empty["leadsV3"], empty["position"]["x"]), ([], [], []))

    def nonsense(m):
      m.position.x, m.position.y, m.position.z = [math.nan, math.inf], [-math.inf, 1.0], [math.nan] * 2
      m.laneLineProbs, m.frameDropPerc = [math.nan], math.inf
    got = decode("modelV2", bev_link.model(message("modelV2", nonsense)))
    self.assertEqual(got["position"], {"x": [0.0, 0.0], "y": [0.0, 1.0], "z": [0.0, 0.0]})
    self.assertEqual((got["laneLineProbs"], got["frameDropPerc"]), ([0.0], 0.0))

  def test_cars_ahead(self):
    def fill(rs):
      one = rs.leadOne
      one.present, one.dRel, one.yRel, one.vRel, one.vLead, one.vLeadK, one.aLeadK, one.aLeadTau, one.modelProb = True, 24.5, 0.5, -2.0, 8.0, 8.25, -0.5, 1.5, 0.75
      rs.leadTwo.dRel = 99.0  # not there: its old numbers are not sent
    got = decode("radarState", bev_link.radar_state(message("radarState", fill)))
    self.near(got["leadOne"], {"status": 1, "dRel": 24.5, "yRel": 0.5, "vRel": -2.0, "vLead": 8.0, "vLeadK": 8.25, "aLead": -0.5, "aLeadK": -0.5,
                               "aLeadTau": 1.5, "modelProb": 0.75, "radar": 0})
    for name in ("leadTwo", "leadRight", "leadLeft"):
      self.assertEqual({key: value for key, value in got[name].items() if value}, {"radarTrackId": -1}, name)
    self.assertEqual([got[name] for name in ("leadsLeft", "leadsCenter", "leadsRight", "leadsLeft2", "leadsRight2", "leadsCutIn")], [[]] * 6)


class TestNavigation(unittest.TestCase):
  def test_turn_limit_camera_and_way_left_without_any_place(self):
    body = bev_link.navigation(NAVI)
    got = decode("carrotMan", body)
    want = {"activeCarrot": 2, "nRoadLimitSpeed": 50, "xSpdType": 1, "xSpdLimit": 50, "xSpdDist": 320, "xTurnInfo": 2, "xDistToTurn": 180,
            "szTBTMainText": "우회전", "nGoPosDist": 5300, "nGoPosTime": 840, "xSpdCountDown": 100, "xTurnCountDown": 100, "desiredSpeed": 250}
    self.assertEqual({key: value for key, value in got.items() if value}, want)
    self.assertNotIn("비밀".encode(), body)
    self.assertEqual([got[key] for key in ("xPosLat", "xPosLon", "xPosAngle", "xPosSpeed", "szPosRoadName", "naviPaths")], [0.0, 0.0, 0.0, 0.0, "", ""])

  def test_nothing_to_show(self):
    for state in (None, {}, {"maneuver": "", "speed": None, "distance_m": 50}, {"distance_m": math.nan, "goal_seconds": "x", "speed": []}):
      got = decode("carrotMan", bev_link.navigation(state))
      self.assertEqual((got["xTurnInfo"], got["xDistToTurn"], got["xSpdType"], got["xSpdLimit"], got["nGoPosTime"]), (-1, 0, -1, 0, 0))
      self.assertEqual(got["activeCarrot"], 1 if state else 0)

  def test_every_turn_has_carrotpilots_number(self):
    want = {1: (12, 16), 2: (13, 19), 3: (102, 105, 112, 115, 7, 44, 17, 75, 76, 118), 4: (101, 104, 111, 114, 6, 43, 73, 74, 123, 124, 117),
            5: tuple(range(131, 143)), 6: (153, 154, 249), 7: (14,), 8: (201,), -1: (51, 52, 53, 54, 55)}
    numbers = {code: number for number, codes in want.items() for code in codes}
    self.assertEqual({code: bev_link.turn_of(*turn)[0] for code, turn in TURN_TYPES.items()}, numbers)

  def test_old_missing_or_broken_state_is_nothing(self):
    with tempfile.TemporaryDirectory() as folder:
      path = os.path.join(folder, "navi.json")
      self.assertIsNone(bev_link.read_navigation(path, 100.0))
      for text, now, there in ((json.dumps({"mono": 100.0}), 102.0, True), (json.dumps({"mono": 100.0}), 104.0, False),
                               (json.dumps({"mono": 100.0}), 99.0, False), ("{", 100.0, False), ("[]", 100.0, False), ("{}", 100.0, False)):
        with open(path, "w", encoding="utf-8") as f:
          f.write(text)
        self.assertEqual(bev_link.read_navigation(path, now) is not None, there, (text, now))


class FakeSource:
  def __init__(self):
    self.reads = 0
    self.error: Exception | None = None

  def read(self, due):
    self.reads += 1
    if self.error is not None:
      raise self.error
    time.sleep(0.005)
    out = {"modelV2": bytes(100), "carState": bytes(10)}
    if due("carrotMan"):
      out["carrotMan"] = bev_link.navigation(NAVI)
    return out


PROCESS = """
import sys
from openpilot.starpilot.navigation import bev_link
_, source, _, _ = bev_link.BevLink.__init__.__defaults__
bev_link.BevLink.__init__.__defaults__ = (int(sys.argv[1]), source, lambda: "127.0.0.1", None)
print("up", flush=True)
bev_link.main()
print("down", flush=True)
"""


class Bench:
  """A link with a made-up source, on a free port of this device."""

  def __init__(self, **kwargs):
    self.lines, self.sources = [], []

    def source():
      self.sources.append(FakeSource())
      return self.sources[-1]
    with socket.socket() as s:
      s.bind(("127.0.0.1", 0))
      port = s.getsockname()[1]
    self.link = bev_link.BevLink(**{"port": port, "source": source, "own_address": lambda: "127.0.0.1", "log": lambda *line: self.lines.append(line), **kwargs})
    self.url = f"http://127.0.0.1:{port}/ws/compact_state?services="


def until(condition, seconds=3.0):
  end = time.monotonic() + seconds
  while not condition() and time.monotonic() < end:
    time.sleep(0.005)
  return condition()


class TestReader(unittest.TestCase):
  def run_reader(self, link):
    frames = []
    loop = types.SimpleNamespace(call_soon_threadsafe=lambda f, x: frames.append(x))
    thread = threading.Thread(target=link._read_loop, args=(loop,), daemon=True)
    thread.start()

    def end():
      link.quit.set()
      link.wanted.set()
      thread.join(3)
      self.assertFalse(thread.is_alive())
    self.addCleanup(end)
    return frames, thread

  def test_no_app_no_reading_and_the_places_are_taken_once(self):
    bench = Bench()
    frames, _ = self.run_reader(bench.link)
    self.assertTrue(until(lambda: bench.sources))
    for _ in range(3):  # an app comes and goes three times
      time.sleep(0.05)
      before = bench.sources[0].reads
      time.sleep(0.1)
      self.assertEqual(bench.sources[0].reads, before)
      bench.link.wanted.set()
      self.assertTrue(until(lambda before=before: bench.sources[0].reads > before + 3))
      bench.link.wanted.clear()
    self.assertEqual(len(bench.sources), 1)
    numbers = [struct.unpack_from("<4sBBH", f["modelV2"])[3] for f in frames]
    self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
    self.assertLess(sum("carrotMan" in f for f in frames), len(frames))  # the slow ones at their own pace

  def test_an_error_is_logged_once_and_the_next_message_goes_on(self):
    bench = Bench()
    frames, thread = self.run_reader(bench.link)
    self.assertTrue(until(lambda: bench.sources))
    bench.link.quit.wait = lambda seconds: time.sleep(0.01)
    bench.sources[0].error = ValueError("odd message")
    bench.link.wanted.set()
    self.assertTrue(until(lambda: bench.sources[0].reads > 5))
    self.assertEqual(bench.lines, [("error", "bev_link: ValueError: odd message")])
    bench.sources[0].error = None
    self.assertTrue(until(lambda: frames))
    self.assertTrue(thread.is_alive())
    self.assertEqual(len(bench.sources), 1)

  def test_sockets_that_do_not_open_are_not_tried_again(self):
    tries = []

    def source():
      tries.append(1)
      raise RuntimeError("no queue")
    bench = Bench(source=source)
    _, thread = self.run_reader(bench.link)
    bench.link.wanted.set()
    self.assertTrue(until(lambda: not thread.is_alive()))
    self.assertEqual((len(tries), bench.lines), (1, [("error", "bev_link: RuntimeError: no queue")]))

  def test_a_slow_app_gets_the_newest_picture(self):
    async def check():
      link = Bench().link
      phone = link.phones["ws"] = bev_link.Phone("ws", None, "phone", frozenset(("modelV2",)))
      for i in range(50):
        link._offer({"modelV2": bytes((i,)), "carState": b"not asked for"})
      self.assertEqual(phone.waiting, {"modelV2": bytes((49,))})
    asyncio.run(check())

  def test_real_messages_through_the_real_sockets(self):
    prefix = f"bev_link_test_{os.getpid()}"
    with mock.patch.dict(os.environ, {"OPENPILOT_PREFIX": prefix}):  # a private message bus: nothing reaches the car
      os.makedirs(f"/dev/shm/msgq_{prefix}", exist_ok=True)
      pub = messaging.PubMaster(list(bev_link.ENCODERS))
      source = bev_link.CerealSource()
      self.assertEqual(set(source.read(lambda name: False)), set())
      for _ in range(3):
        for name in bev_link.ENCODERS:
          msg = messaging.new_message(name)
          if name == "modelV2":
            made_up_road(msg.modelV2)
          pub.send(name, msg)
      got = source.read(lambda name: name != "carrotMan")
      self.assertEqual(set(got), set(bev_link.ENCODERS))
      for name, body in got.items():
        decode(name, body)
      self.assertEqual(decode("modelV2", got["modelV2"])["frameId"], 77)
      for name in bev_link.ENCODERS:
        os.remove(f"/dev/shm/msgq_{prefix}/{name}")
      os.rmdir(f"/dev/shm/msgq_{prefix}")


@unittest.skipUnless(REAL_CONNECTION, "no aiohttp here; runs on the comma")
class TestConnection(unittest.IsolatedAsyncioTestCase):
  async def begin(self, **kwargs):
    bench = Bench(**kwargs)
    await bench.link.start()
    self.addAsyncCleanup(bench.link.stop)
    return bench

  def session(self, address="127.0.0.1"):
    session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(local_addr=(address, 0)))
    self.addAsyncCleanup(session.close)
    return session

  async def quiet(self, bench):
    end = time.monotonic() + 3
    while (bench.link.phones or bench.link.wanted.is_set()) and time.monotonic() < end:
      await asyncio.sleep(0.01)
    self.assertFalse(bench.link.phones or bench.link.wanted.is_set())

  async def test_the_app_gets_what_it_asks_for_except_the_position(self):
    bench = await self.begin()
    asked = ["carState", "controlsState", "carrotMan", "gpsLocationExternal", "modelV2", "carrotNavi"]
    async with self.session().ws_connect(bench.url + ",".join(asked)) as ws:
      self.assertEqual(json.loads(await ws.receive_str(timeout=3)), {"mode": "carrot-state-v1", "services": asked})
      seen = set()
      for _ in range(80):
        seen |= split_batch(await ws.receive_bytes(timeout=3)).keys()
      self.assertEqual(seen, {1, 5, 9})
      await ws.send_str('{"cmd": "brake"}')  # nobody listens
      split_batch(await ws.receive_bytes(timeout=3))
    await self.quiet(bench)
    self.assertRegex(bench.lines[-1][1], r"^bev_link: app left after \d+ s, [\d.]+ pictures/s, [\d.]+% of a core$")
    self.assertNotIn("127.0.0.1", str(bench.lines))

  async def test_who_may_connect(self):
    bench = await self.begin()
    session = self.session()
    for url, headers, status in ((bench.url + "carState", {"Origin": "http://web.page"}, 403), (bench.url, {}, 400), (bench.url + "gpsLocationExternal", {}, 400),
                                 (bench.url.replace("compact_state", "bev_objects"), {}, 404)):
      with self.assertRaises(aiohttp.WSServerHandshakeError) as refused:
        await session.ws_connect(url, headers=headers)
      self.assertEqual(refused.exception.status, status, url)
    bench.link.own_address = lambda: "192.0.2.1"  # came in some other way than over the Wi-Fi
    with self.assertRaises(aiohttp.WSServerHandshakeError) as refused:
      await session.ws_connect(bench.url + "carState")
    self.assertEqual(refused.exception.status, 403)
    self.assertFalse(bench.link.wanted.is_set())

  async def test_two_phones_at_most_and_a_phone_replaces_its_own_old_link(self):
    bench = await self.begin()
    phones = [await self.session(f"127.0.0.{i}").ws_connect(bench.url + "carState") for i in (2, 3)]
    with self.assertRaises(aiohttp.WSServerHandshakeError) as refused:
      await self.session("127.0.0.4").ws_connect(bench.url + "carState")
    self.assertEqual(refused.exception.status, 503)
    again = await self.session("127.0.0.2").ws_connect(bench.url + "carState")
    await again.receive_str(timeout=3)
    split_batch(await again.receive_bytes(timeout=3))
    self.assertEqual(sorted(phone.address for phone in bench.link.phones.values()), ["127.0.0.2", "127.0.0.3"])
    while (await phones[0].receive(timeout=3)).type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
      pass  # the old link ends
    for ws in (*phones, again):
      await ws.close()
    await self.quiet(bench)
    self.assertEqual(len(bench.sources), 1)

  async def test_a_phone_that_stops_listening_is_dropped(self):
    with mock.patch.object(bev_link, "SEND_TIMEOUT_S", 0.3):
      bench = await self.begin()
      big = {"modelV2": bytes(20000)}
      original = FakeSource.read
      with mock.patch.object(FakeSource, "read", lambda self, due: {**original(self, due), **big}):
        reader, writer = await asyncio.open_connection("127.0.0.1", bench.link.port, limit=1024)
        writer.write(b"GET /ws/compact_state?services=modelV2 HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\n\r\n")
        self.assertIn(b"101", await reader.readline())
        reader._transport.pause_reading()
        await self.quiet(bench)
        writer.close()
    self.assertTrue(bench.link.reader.is_alive())

  async def test_the_process_ends_at_once_and_without_a_crash(self):
    prefix = f"bev_link_end_{os.getpid()}"
    folder = f"/dev/shm/msgq_{prefix}"
    os.makedirs(folder, exist_ok=True)
    self.addCleanup(shutil.rmtree, folder, True)
    for connected in (False, True):
      with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
      process = await asyncio.create_subprocess_exec(sys.executable, "-c", PROCESS, str(port), stdout=asyncio.subprocess.PIPE,
                                                     env={**os.environ, "OPENPILOT_PREFIX": prefix})
      self.assertEqual(await asyncio.wait_for(process.stdout.readline(), 30), b"up\n")
      end = time.monotonic() + 10
      ws = None
      while ws is None and time.monotonic() < end:
        try:
          ws = await self.session().ws_connect(f"http://127.0.0.1:{port}/ws/compact_state?services=modelV2")
        except aiohttp.ClientConnectorError:
          await asyncio.sleep(0.1)
      await ws.receive_str(timeout=3)
      if not connected:
        await ws.close()
      await asyncio.sleep(0.3)
      start = time.monotonic()
      process.terminate()
      self.assertEqual(await asyncio.wait_for(process.communicate(), 10), (b"down\n", None))
      self.assertEqual(process.returncode, 0)
      self.assertLess(time.monotonic() - start, 3.0)  # the manager waits 5 s
      await ws.close()

  async def test_port_in_use_then_free(self):
    first = await self.begin()
    second = Bench()
    second.link.port = first.link.port
    with self.assertRaises(OSError):
      await second.link.start()
    await second.link.close()
    await first.link.close()
    await second.link.start()
    self.addAsyncCleanup(second.link.stop)
    ws = await self.session().ws_connect(first.url + "carState")
    await ws.receive_str(timeout=3)
    split_batch(await ws.receive_bytes(timeout=3))
    await ws.close()
    self.assertTrue(until(lambda: len(second.sources) == 1))


if __name__ == "__main__":
  unittest.main()
