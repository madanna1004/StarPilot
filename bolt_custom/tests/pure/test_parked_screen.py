"""The HUD's parked screen (2026-12-22): only in P and standing still, never instead of the speed, and never fatal."""
import struct
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

CLUSTER = Path(__file__).resolve().parents[3] / "openpilot/selfdrive/carrot/cluster"
sys.path.insert(0, str(CLUSTER))
import cluster_parked as cp  # noqa: E402

NOON = 1797908400   # 2026-12-22 12:00 KST
FULL = cp.ParkedReadings(12.7, 48.0, 14900.0, 1586.0)


def state(speed=0.0, gear="P", onroad=True):
  return SimpleNamespace(speed_kph=speed, gear_text=gear, onroad=onroad)


class FakeRl:
  """Records what is drawn; text is 0.6 em wide a character."""
  def __init__(self, broken=False):
    self.broken, self.texts, self.rects = broken, [], []
    self.ffi = SimpleNamespace(new=lambda kind, v: v, cast=lambda kind, v: v)
    self.TextureFilter = SimpleNamespace(TEXTURE_FILTER_BILINEAR=1)
    self.TextureWrap = SimpleNamespace(TEXTURE_WRAP_CLAMP=1)

  def load_font_ex(self, path, size, points, count):
    if self.broken:
      raise RuntimeError("no font")
    return SimpleNamespace(texture=SimpleNamespace(id=1), glyphCount=count, points=set(points))

  def draw_text_ex(self, font, text, pos, size, spacing, color):
    assert all(ord(c) in font.points for c in text), text
    self.texts.append((text, pos.x, pos.y, size))

  def draw_rectangle_rounded(self, rect, roundness, segments, color):
    self.rects.append(rect)

  Vector2 = staticmethod(lambda x, y: SimpleNamespace(x=x, y=y))
  Rectangle = staticmethod(lambda x, y, w, h: SimpleNamespace(x=x, y=y, width=w, height=h))
  Color = staticmethod(lambda r, g, b, a: (r, g, b, a))

  def __getattr__(self, name):
    if name.startswith(("draw_", "set_", "unload_")):
      return lambda *a, **k: None
    raise AttributeError(name)


class Hud(cp.ParkedScreenMixin):
  _AMBIENT_FONT_PATHS = {"bold": Path("b.ttf"), "semibold": Path("s.ttf")}

  def __init__(self):
    self._text_measure_cache = {}

  def _load_icon_texture(self, path, label):
    return SimpleNamespace(width=480, height=120) if path.exists() else None

  def _measure_text_with_font(self, font, text, size, spacing):
    return len(text) * size * 0.6, size


class TestParkedScreen(unittest.TestCase):
  def setUp(self):
    self.saved = sys.modules.get("cluster_layout2_draw")
    sys.modules["cluster_layout2_draw"] = types.SimpleNamespace(release_cluster_glyphs=lambda font: None)

  def tearDown(self):
    sys.modules.pop("cluster_layout2_draw")
    if self.saved is not None:
      sys.modules["cluster_layout2_draw"] = self.saved

  def test_only_in_park_and_standing_still(self):
    self.assertTrue(cp.parked(state()))
    self.assertTrue(cp.parked(state(gear=None, onroad=False)))       # ignition off
    for gear in ("D", "L", "R", "N", "S", None, ""):
      self.assertFalse(cp.parked(state(gear=gear)), gear)            # an unknown gear with the ignition on is driving
    for speed in (1.0, 5.0, 80.0, -3.0, None, float("nan")):
      self.assertFalse(cp.parked(state(speed=speed)), speed)
    self.assertFalse(cp.parked(SimpleNamespace()))

  def test_clock_and_date(self):
    noon = cp.parked_text(FULL, NOON)
    self.assertEqual((noon.ampm, noon.clock, noon.date), ("오후", "12:00", "12월 22일 화요일"))
    midnight = cp.parked_text(FULL, NOON - 12 * 3600)
    self.assertEqual((midnight.ampm, midnight.clock), ("오전", "12:00"))
    self.assertEqual(cp.parked_text(FULL, NOON + 9 * 3600 + 35 * 60).clock, "9:35")

  def test_only_values_the_car_sends(self):
    text = cp.parked_text(FULL, NOON)
    self.assertEqual(text.trip, ("14.9km", "26분"))
    self.assertEqual(text.readings, (("comma", "48°C"), ("보조 배터리", "12.7V")))
    fresh = cp.parked_text(cp.ParkedReadings(12.7, None), NOON)     # after a restart there is no drive to show
    self.assertIsNone(fresh.trip)
    self.assertEqual(fresh.readings, (("보조 배터리", "12.7V"),))
    empty = cp.parked_text(cp.ParkedReadings(), NOON)
    self.assertEqual((empty.trip, empty.readings), (None, ()))
    self.assertEqual(cp.duration_text(3900), "1시간 5분")

  def test_every_text_has_its_glyphs(self):
    have = set(cp.GLYPHS)
    for day in range(0, 370, 5):
      for hour in (0, 11, 12, 23):
        t = cp.parked_text(cp.ParkedReadings(12.7, 48.0, 123456.0, 7500.0), NOON + day * 86400 + hour * 3600)
        shown = t.ampm + t.clock + t.date + "".join(t.trip) + "".join(a + b for a, b in t.readings) + "최근 주행" + cp.STATUS_TEXT
        self.assertLessEqual(set(shown), have)
        self.assertLessEqual(set(t.ampm + t.clock + t.trip[0]), set(cp.BIG_GLYPHS))

  def test_draws_inside_the_panel(self):
    for readings in (FULL, cp.ParkedReadings(), cp.ParkedReadings(12.7, 48.0), cp.ParkedReadings(None, None, 123400.0, 9000.0)):
      hud, rl = Hud(), FakeRl()
      hud.parked_readings = readings
      self.assertTrue(hud._draw_parked_screen(rl, state()))
      self.assertIn(cp.STATUS_TEXT, [t[0] for t in rl.texts])
      for text, x, y, size in rl.texts:
        self.assertGreaterEqual(x, 0, text)
        self.assertLessEqual(x + len(text) * size * 0.6, 1920, text)
        self.assertGreaterEqual(y, 0, text)
        self.assertLessEqual(y + size, 462, text)

  def test_nothing_overlaps_at_the_widest(self):
    saved, cp.kst_time_tuple = cp.kst_time_tuple, lambda now=None: saved(NOON + 38 * 60)     # 오후 12:38
    try:
      hud, rl = Hud(), FakeRl()
      hud.parked_readings = cp.ParkedReadings(12.7, 48.0, 412300.0, 20100.0)
      self.assertTrue(hud._draw_parked_screen(rl, state()))
    finally:
      cp.kst_time_tuple = saved
    pill = rl.rects[0]
    self.assertAlmostEqual(pill.x + pill.width / 2, 960.0)                      # the note is centred
    boxes = {(t, round(z)): (x, y + z * 0.12, x + len(t) * z * 0.6, y + z * 0.88) for t, x, y, z in rl.texts}   # ink, not line height
    self.assertIn(("12", 290), boxes)
    self.assertIn(("412.3km", 112), boxes)
    items = list(boxes.items())
    for n, (a, (ax0, ay0, ax1, ay1)) in enumerate(items):
      for b, (bx0, by0, bx1, by1) in items[n + 1:]:
        self.assertFalse(ax0 < bx1 - 0.01 and bx0 < ax1 - 0.01 and ay0 < by1 and by0 < ay1, (a, b))

  def test_driving_never_reaches_the_drawing(self):
    self.assertFalse(Hud()._draw_parked_screen(None, state(speed=40.0, gear="D")))

  def test_a_failure_leaves_the_dashboard_for_good(self):
    hud, rl = Hud(), FakeRl(broken=True)
    self.assertFalse(hud._draw_parked_screen(rl, state()))
    self.assertTrue(hud._parked_failed)
    rl.broken = False
    self.assertFalse(hud._draw_parked_screen(rl, state()))

  def test_wiring(self):
    renderer = (CLUSTER / "cluster_renderer.py").read_text(encoding="utf-8")
    body = renderer.split("def _draw_ambient_dashboard(", 1)[1].split("\n    def ", 1)[0]
    self.assertLess(body.index("self._draw_parked_screen(rl, state)"), body.index("_draw_ambient_background"))
    self.assertIn("self._close_parked_resources(rl)", renderer.split("def _close_ambient_resources(", 1)[1].split("\n    def ", 1)[0])
    self.assertIn("if parked(state) and now >= next_parked_read:", (CLUSTER / "main.py").read_text(encoding="utf-8"))

  def test_backdrop_is_small(self):
    data = cp.BACKDROP_PATH.read_bytes()
    self.assertEqual(struct.unpack(">II", data[16:24]), (480, 120))
    self.assertLess(len(data), 120_000)


if __name__ == "__main__":
  unittest.main()
