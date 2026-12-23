"""The HUD's automatic brightness on the comma 3 (2026-12-23): its camera reads several times higher than the comma 4's
the curve was made for, which left the HUD at 2 % all evening."""
import ast
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from openpilot.selfdrive.navdy.ambient_direct import CameraBrightness  # noqa: E402

MAIN = ROOT / "openpilot/selfdrive/carrot/cluster/main.py"


def brightness_functions(theme_percent):
  """The functions themselves, without the HUD's drawing library."""
  tree = ast.parse(MAIN.read_text(encoding="utf-8"))
  body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("resolved_usb_brightness", "cluster_camera_brightness")]
  body += [n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "").startswith("HUD_CAMERA_BRIGHTNESS_")]
  scope = {"CameraBrightness": CameraBrightness, "OpenpilotLiveSource": object, "time": None,
           "cluster_theme_brightness_percent": lambda mode: theme_percent}
  exec(compile(ast.Module(body=body, type_ignores=[]), "brightness", "exec"), scope)
  return scope


class TestComma3Brightness(unittest.TestCase):
  def settle(self, exposure, comma3, setting=0, theme=20):
    f = brightness_functions(theme)
    camera, value = f["cluster_camera_brightness"](comma3), None
    live = SimpleNamespace(wide_camera_exposure=lambda: (exposure, None))
    for i in range(80):
      value = f["resolved_usb_brightness"](setting, live, auto_enabled=True, camera=camera, now=i * 0.1,
                                           floor=f["HUD_CAMERA_BRIGHTNESS_COMMA3"][1] if comma3 else 0)
    return value

  def test_readable_at_every_light_the_comma_3_reads(self):
    for exposure, expected in ((1.0, 100), (2.4, 100), (11.9, 80), (16.9, 80), (60.0, 80), (100.0, 80)):
      self.assertEqual(self.settle(exposure, True), expected, exposure)

  def test_never_darker_than_before(self):
    for step in range(40):
      exposure = math.exp(math.log(0.1) + step * math.log(1000) / 39)
      self.assertGreaterEqual(self.settle(exposure, True), self.settle(exposure, False), exposure)

  def test_the_comma_4_keeps_its_own_curve(self):
    for exposure, expected in ((0.5, 100), (2.4, 40), (11.0, 8), (30.0, 3), (100.0, 2)):
      self.assertEqual(self.settle(exposure, False), expected, exposure)

  def test_parked_after_dark_has_the_same_floor(self):
    f = brightness_functions(20)
    self.assertEqual(f["resolved_usb_brightness"](0, None, auto_enabled=True, floor=80), 80)
    self.assertEqual(f["resolved_usb_brightness"](0, None, auto_enabled=True), 20)

  def test_a_set_brightness_is_kept(self):
    for setting in (1, 5, 50, 100):
      self.assertEqual(self.settle(100.0, True, setting=setting), setting)

  def test_the_comma_screen_has_the_same_floor_on_the_comma_3_only(self):
    source = (ROOT / "openpilot/selfdrive/ui/ui_state.py").read_text(encoding="utf-8")
    names = ("MICI_NIGHT_MODE", "COMMA3", "BACKLIGHT_OFFROAD", "BACKLIGHT_MIN", "BACKLIGHT_MIN_COMMA3")
    lines = [line for line in source.splitlines() if line.split(" = ")[0] in names]
    self.assertEqual(len(lines), 5)
    self.assertEqual(source.count("floor = BACKLIGHT_MIN_COMMA3 if COMMA3 else BACKLIGHT_MIN"), 1)
    for device, parked, floor in (("tici", 80, 80), ("tizi", 50, 30), ("mici", 65, 30)):
      scope = {"HARDWARE": SimpleNamespace(get_device_type=lambda device=device: device)}
      exec("\n".join(lines), scope)
      low = scope["BACKLIGHT_MIN_COMMA3" if scope["COMMA3"] else "BACKLIGHT_MIN"]
      self.assertEqual((scope["BACKLIGHT_OFFROAD"], low), (parked, floor), device)

  def test_the_hud_uses_them(self):
    source = MAIN.read_text(encoding="utf-8")
    self.assertIn("cluster_camera_brightness(comma3)", source)
    self.assertEqual(source.count("floor=brightness_floor"), 2)


if __name__ == "__main__":
  unittest.main()
