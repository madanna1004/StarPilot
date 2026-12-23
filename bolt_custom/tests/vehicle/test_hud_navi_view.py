"""The HUD with phone navigation (2026-12-23): every map frame is decoded in order, a lost link keeps the driving view,
and the blind spot shows beside the map. No window, no GPU: the drawing library is replaced before the HUD is loaded."""
import sys
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

try:
  import aiohttp
except ImportError:  # CI has no aiohttp here; the receiver only needs these names at import time
  aiohttp = sys.modules["aiohttp"] = types.ModuleType("aiohttp")
  aiohttp.WSMsgType, aiohttp.web = NS(TEXT=1), NS()
if not hasattr(aiohttp.web, "AppKey"):  # also when another test's smaller stand-in came first
  aiohttp.web.AppKey = lambda name, kind=None: name

from openpilot.selfdrive.carrot import carrot_navi
from openpilot.selfdrive.carrot.starpilot_compat import install_camera_compat, install_params_compat

CLUSTER = Path(carrot_navi.__file__).resolve().parent / "cluster"


class FakeRl(types.ModuleType):
  """Counts rectangles; everything else the HUD asks for at import exists and does nothing."""
  def __init__(self):
    super().__init__("pyray")
    self.rects = []

  def draw_rectangle(self, x, y, w, h, color):
    self.rects.append((x, w))

  def __getattr__(self, name):
    if name.startswith("__"):
      raise AttributeError(name)
    return mock.MagicMock(name=name)


def load_hud():
  install_params_compat()  # what the HUD does before it loads on StarPilot
  install_camera_compat()
  saved = {name: sys.modules.get(name) for name in ("pyray",)}
  fake = sys.modules["pyray"] = FakeRl()
  sys.path.insert(0, str(CLUSTER))
  try:
    import cluster_navi_source as source
    import cluster_renderer as renderer
  finally:
    sys.path.remove(str(CLUSTER))
    for name, module in saved.items():
      if module is None:
        sys.modules.pop(name, None)
      else:
        sys.modules[name] = module
  return fake, source, renderer


rl, source_mod, renderer_mod = load_hud()
Renderer = renderer_mod.ClusterUiRenderer


class DeltaDecoder:
  """A stand-in codec: a key frame sets the picture, every other frame adds to the one before, like H.264."""
  log: list = []

  def __init__(self):
    self.picture = None

  def reset(self):
    self.picture = None

  def close(self):
    pass

  def decode(self, access_unit, *, sequence=0, width=0, height=0):
    kind, value = access_unit[-3], access_unit[-1]
    self.picture = value if kind == 0x65 else None if self.picture is None else (self.picture + value) % 256
    DeltaDecoder.log.append((sequence, self.picture))
    if self.picture is None:
      return None
    return source_mod.DecodedH264Frame(width=width, height=height, planes=(bytes([self.picture]),) * 3, strides=(1, 1, 1))


class Hud:
  def __init__(self):
    DeltaDecoder.log = []
    with mock.patch.object(source_mod, "EmbeddedNaviReceiverServer", lambda *a: NS(start=lambda: None, close=lambda: None)):
      self.source = source_mod.NaviSimulatorSource(host="127.0.0.1", advertise_ip="127.0.0.1", beacon_enabled=False)
    self.source._h264_worker.close()
    self.source._h264_worker = source_mod.H264DecodeWorker(decoder_factory=DeltaDecoder)
    self.receiver = self.source.receiver
    self.sequence = 0

  def session(self):
    catalog = [{"kind": k, "name": n, "schema_version": 1} for k, n in carrot_navi.CATALOG]
    self.manifest = self.receiver.negotiate({"type": "requirements_query", "protocol_version": 2,
                                             "catalog_revision": carrot_navi.CATALOG_REVISION, "streams": catalog}, "test")
    self.stream = next(s for s in self.manifest["streams"] if s["name"] == "map_main")
    self.receiver.control_connected()

  def frame(self, value, key=False, flag=None, message_type=3):
    self.sequence += 1
    payload = b"" if message_type == 4 else b"\x00\x00\x00\x01" + bytes([0x65 if key else 0x41, 0, value])
    meta = {"message_type": message_type, "format_or_reason": 2 if message_type == 4 else 3, "flags": int(key if flag is None else flag),
            "stream_handle": self.stream["stream_handle"], "manifest_revision": self.manifest["revision"],
            "sequence": self.sequence, "source_timestamp_ms": 1, "width": 960, "height": 540}
    self.receiver.record_binary(self.manifest["session_id"], "render", "map_main", meta, payload, "test")
    return self.sequence

  def tick(self):
    self.source.update()
    worker = self.source._h264_worker
    end = time.monotonic() + 2.0
    while time.monotonic() < end and (worker._pending or len(DeltaDecoder.log) < self.expected):
      time.sleep(0.002)
    self.source._apply_h264_results()
    picture = self.source._media.get("render:map_main")
    return picture.plane_data[0][0] if picture is not None and picture.present else None

  expected = 0


class TestMapVideo(unittest.TestCase):
  def setUp(self):
    self.hud = Hud()
    self.hud.session()
    self.addCleanup(self.hud.source.close)

  def test_two_frames_between_two_hud_frames_do_not_smear(self):
    """10 Hz video into a 10 Hz screen: 0, 1 or 2 frames arrive per HUD frame. The picture must equal the true one."""
    true = 10
    self.hud.frame(10, key=True)
    shown = []
    for step, arriving in enumerate([0, 1, 2, 1, 0, 2, 3, 1, 2, 0, 1, 2]):
      for _ in range(arriving):
        true = (true + 3 + step) % 256
        self.hud.frame(3 + step)
      self.hud.expected = self.hud.sequence
      shown.append((self.hud.tick(), true))
    self.assertTrue(all(got == want for got, want in shown), shown)
    self.assertEqual([sequence for sequence, _ in DeltaDecoder.log], list(range(1, self.hud.sequence + 1)))

  def test_joined_in_the_middle_shows_nothing_until_a_key_frame(self):
    self.hud.frame(5); self.hud.frame(6)
    self.assertIsNone(self.hud.tick())
    self.assertEqual(DeltaDecoder.log, [])
    self.hud.frame(40, key=True); self.hud.frame(2); self.hud.expected = 2
    self.assertEqual(self.hud.tick(), 42)

  def test_key_frames_without_the_flag_still_start_the_map(self):
    self.hud.frame(40, key=True, flag=0); self.hud.expected = 1
    self.assertEqual(self.hud.tick(), 40)

  def test_cleared_map_starts_again_at_a_key_frame(self):
    self.hud.frame(40, key=True); self.hud.expected = 1
    self.assertEqual(self.hud.tick(), 40)
    self.hud.frame(0, message_type=4)
    self.assertIsNone(self.hud.tick())
    self.hud.frame(1)
    self.assertIsNone(self.hud.tick())
    self.hud.frame(70, key=True); self.hud.expected = 2
    self.assertEqual(self.hud.tick(), 70)

  def test_new_session_forgets_the_old_video(self):
    self.hud.frame(40, key=True); self.hud.expected = 1
    self.hud.tick()
    self.hud.session()
    self.hud.frame(9)
    self.assertIsNone(self.hud.tick())
    self.assertEqual(self.hud.receiver.dashboard_snapshot(drain_media=True)["media_updates"], [])

  def test_old_values_go_with_the_connection(self):
    """The driving view now stays when the link is lost, so an old speed limit must not stay with it."""
    live = NS(vehicle=None, speed=NS(current_kph=0.0, road_limit_kph=50))
    self.hud.source.update()
    self.hud.source._navi_live = live
    self.assertEqual(self.hud.source.update().speed_limit_kph, 50)
    self.hud.receiver.control_disconnected()
    state = self.hud.source.update()
    self.assertIsNone(state.speed_limit_kph)
    self.assertIsNone(state.navi_live)
    self.assertFalse(state.navi_dashboard.connected)


def view(onroad=True, connected=False, dashboard=True):
  return NS(onroad=onroad, external_nav_active=False, navi_live=None,
            navi_dashboard=NS(connected=connected) if dashboard else None, left_blindspot=True, right_blindspot=False)


class TestDrivingView(unittest.TestCase):
  def wanted(self, *states):
    me = NS(screen_mode=0, _navi_live_panel_visible=Renderer._navi_live_panel_visible)
    return [Renderer._navi_split_wanted(me, state) for state in states]

  def test_plain_dashboard_stays_without_navigation(self):
    self.assertEqual(self.wanted(view(), view(dashboard=False)), [False, False])

  def test_a_lost_link_keeps_the_driving_view_until_the_drive_ends(self):
    self.assertEqual(self.wanted(view(connected=True), view(), view(dashboard=False), view(onroad=False), view()),
                     [True, True, True, False, False])

  def test_parked_navigation_does_not_stick(self):
    self.assertEqual(self.wanted(view(onroad=False, connected=True), view(onroad=False), view()), [True, False, False])

  def test_the_panel_beside_it_says_what_is_wrong(self):
    for connected, text in ((False, "폰 내비 연결 끊김, 다시 연결 중"), (True, "폰 내비 데이터를 기다리는 중")):
      drawn = []
      me = NS(language="main_ko", _current_theme=lambda: NS(faint=(0, 0, 0), route_panel_bg=(0, 0, 0), muted=(9, 9, 9)),
              _information_panel_x=lambda x: x, _rounded_rect=lambda *a: None, _navi_live_panel_visible=Renderer._navi_live_panel_visible,
              _draw_text=lambda text, *a, **k: drawn.append(text))
      me._text = types.MethodType(Renderer._text, me)
      Renderer._draw_navi_live_panel(me, NS(navi_live=None, navi_dashboard=NS(connected=connected, map_stream_stalled=False, media=())))
      self.assertEqual(drawn, [text])

  def test_a_lost_link_shows_the_panel_and_park_still_shows_the_trip(self):
    me = NS(screen_mode=0, _navi_live_panel_visible=Renderer._navi_live_panel_visible, _navi_this_drive=True)
    driving, parked = view(), view()
    driving.gear_text, parked.gear_text = "D", "P"
    self.assertEqual(Renderer._effective_screen_mode(me, driving), renderer_mod.CLUSTER_SCREEN_MODE_DEFAULT)
    self.assertEqual(Renderer._effective_screen_mode(me, parked), renderer_mod.CLUSTER_SCREEN_MODE_TRIP_REPORT)

  def edges(self, left, right, *place):
    me = NS(_current_theme=lambda: NS(is_dark=True), _ambient_bsm_updated_at=None, _ambient_bsm_left_opacity=1.0 if left else 0.0,
            _ambient_bsm_right_opacity=1.0 if right else 0.0)
    me._draw_ambient_bsm_edge = types.MethodType(Renderer._draw_ambient_bsm_edge, me)
    rl.rects.clear()
    Renderer._draw_ambient_bsm_edges(me, NS(left_blindspot=left, right_blindspot=right), *place)
    return list(rl.rects)

  def test_blind_spot_edges_stay_on_the_driving_side(self):
    width = renderer_mod.CAMERA_BACKGROUND_W
    for x0 in (0.0, renderer_mod.NAVI_LIVE_PANEL_W):
      place = (x0, width, renderer_mod.SPLIT_BSM_W)
      left, right = self.edges(True, False, *place), self.edges(False, True, *place)
      self.assertEqual(min(x for x, _ in left), x0)
      self.assertLess(max(x + w for x, w in left), x0 + width * 0.2)
      self.assertGreater(min(x for x, _ in right), x0 + width * 0.8)
      self.assertLessEqual(max(x + w for x, w in right), x0 + width + 3)
      self.assertLess(len(left), 60)  # fewer rectangles than on the plain dashboard
    self.assertEqual(self.edges(False, False, *place), [])

  def test_plain_dashboard_edges_are_unchanged(self):
    left, right = self.edges(True, False), self.edges(False, True)
    self.assertEqual((min(x for x, _ in left), len(left)), (0, 70))
    self.assertEqual(max(x + w for x, w in right), renderer_mod.DESIGN_WIDTH)


class TestCommaScreen(unittest.TestCase):
  def test_lead_distance_moves_metre_by_metre(self):
    from openpilot.starpilot.ui.onroad_lead_distance import distance_text
    self.assertEqual([distance_text(d) for d in (4.4, 29.6, 30.4, 47.0, 52.6, 149.7)],
                     ["4 m", "30 m", "30 m", "47 m", "53 m", "150 m"])

  def test_comma_3_runs_at_the_rate_of_the_3x(self):
    text = (CLUSTER.parents[2] / "system/ui/lib/application.py").read_text(encoding="utf-8")
    self.assertIn("{'tizi': 20, 'tici': 20}.get(HARDWARE.get_device_type(), 60)", text)


if __name__ == "__main__":
  unittest.main()
