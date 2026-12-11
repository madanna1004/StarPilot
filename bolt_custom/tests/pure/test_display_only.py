"""Phone route, turn, lane and section data are for display. Only the speed camera module may feed the planner."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONTROL_FOLDERS = ("openpilot/selfdrive/controls", "openpilot/selfdrive/car", "openpilot/starpilot/longitudinal", "openpilot/starpilot/lateral",
                   "openpilot/starpilot/conditional_mode", "opendbc_repo/opendbc/car/gm")
PLANNER = ROOT / "openpilot/selfdrive/controls/lib/longitudinal_planner.py"


def custom_files():
  return [path for path in (ROOT / "openpilot").rglob("*.py") if "carrot" in path.name or path.name in ("lead_guard.py", "navi_rx_log.py")]


class TestDisplayOnly(unittest.TestCase):
  def test_control_code_reads_phone_data_only_through_the_camera_module(self):
    for folder in CONTROL_FOLDERS:
      files = [path for path in (ROOT / folder).rglob("*.py") if "tests" not in path.parts]
      self.assertTrue(files, folder)
      for path in files:
        text = path.read_text(encoding="utf-8")
        for name in ("carrot_navi.json", "carrot_bridge", "carrot_navi_ws"):
          self.assertNotIn(name, text, path)
        if "carrot_camera import" in text:
          self.assertEqual(path, PLANNER)

  def test_camera_module_reads_only_point_camera_fields(self):
    tree = ast.parse((ROOT / "openpilot/selfdrive/carrot_camera.py").read_text(encoding="utf-8"))
    reader = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "read_camera")
    keys = {node.slice.value for node in ast.walk(reader) if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)}
    self.assertEqual(keys, {"mono", "speed", "cam_limit_kph", "cam_distance_m"})

  def test_route_guidance_speed_control_stays_off(self):
    values = [node.value.value for node in ast.parse(PLANNER.read_text(encoding="utf-8")).body if isinstance(node, ast.Assign)
              and getattr(node.targets[0], "id", "") == "NAVIGATION_SPEED_CONTROL"]
    self.assertEqual(values, [False])

  def test_phone_receiver_runs_only_while_driving(self):
    text = (ROOT / "openpilot/system/manager/process_config.py").read_text(encoding="utf-8")
    self.assertIn('PythonProcess("carrot_navi", "openpilot.starpilot.navigation.carrot_navi_ws", only_onroad)', text)

  def test_custom_files_compile(self):
    files = custom_files()
    self.assertGreaterEqual(len(files), 6)
    for path in files:
      compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
  unittest.main()