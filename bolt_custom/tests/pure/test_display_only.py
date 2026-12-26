"""Phone route, turn, lane and section data are for display. Only the speed camera module may feed the planner."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
CONTROL_FOLDERS = ("openpilot/selfdrive/controls", "openpilot/selfdrive/car", "openpilot/starpilot/longitudinal", "openpilot/starpilot/lateral",
                   "openpilot/starpilot/conditional_mode", "opendbc_repo/opendbc/car/gm")
PLANNER = ROOT / "openpilot/selfdrive/controls/lib/longitudinal_planner.py"


def custom_files():
  return [path for path in (ROOT / "openpilot").rglob("*.py") if "carrot" in path.name or
          path.name in ("lead_guard.py", "navi_rx_log.py", "bev_link.py")]


class TestDisplayOnly(unittest.TestCase):
  def test_control_code_reads_phone_data_only_through_the_camera_module(self):
    for folder in CONTROL_FOLDERS:
      files = [path for path in (ROOT / folder).rglob("*.py") if "tests" not in path.parts]
      self.assertTrue(files, folder)
      for path in files:
        text = path.read_text(encoding="utf-8")
        for name in ("carrot_navi.json", "carrot_bridge", "carrot_navi_ws", "bev_link"):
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

  def test_phone_receiver_runs_while_driving_and_parked_only_for_the_hud(self):
    # Parked, nothing in control runs, so the receiver may keep going for the external HUD's map.
    source = (ROOT / "openpilot/system/manager/process_config.py").read_text(encoding="utf-8")
    self.assertIn('PythonProcess("carrot_navi", "openpilot.starpilot.navigation.carrot_navi_ws", carrot_navi_receiver)', source)
    tree = ast.parse(source)
    rules = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ("cluster_hud", "carrot_navi_receiver")]
    self.assertEqual(len(rules), 2)
    for rule in rules:  # the type names (Params, car.CarParams) are not needed to run the rules
      for arg in rule.args.args:
        arg.annotation = None
      rule.returns = None
    namespace: dict = {}
    exec(compile(ast.Module(body=rules, type_ignores=[]), "process_config", "exec"), namespace)

    class FakeParams:
      def __init__(self, hud):
        self.hud = hud

      def get(self, key, return_default=False):
        if self.hud is None:
          raise RuntimeError("unreadable")
        return self.hud if key == "ClusterHud" else None

    receiver = namespace["carrot_navi_receiver"]
    for hud in (0, 1, None):
      self.assertTrue(receiver(True, FakeParams(hud), None), hud)
    self.assertFalse(receiver(False, FakeParams(0), None))
    self.assertTrue(receiver(False, FakeParams(1), None))
    self.assertFalse(receiver(False, FakeParams(None), None))

  def test_bev_link_only_reads_and_driving_does_not_need_it(self):
    source = (ROOT / "openpilot/starpilot/navigation/bev_link.py").read_text(encoding="utf-8")
    for word in ("pub_sock", "PubMaster", "PubSocket", "Params", "sendcan", "subprocess", "config_realtime_process", "SCHED_FIFO"):
      self.assertNotIn(word, source)
    config = (ROOT / "openpilot/system/manager/process_config.py").read_text(encoding="utf-8")
    # no restart_on_exit: every start takes places in the message queues that are never given back
    self.assertIn('PythonProcess("bev_link", "openpilot.starpilot.navigation.bev_link", bev_link, enabled=COMMA_HARDWARE),', config)
    rule = next(node for node in ast.parse(config).body if isinstance(node, ast.FunctionDef) and node.name == "bev_link")
    for arg in rule.args.args:
      arg.annotation = None
    rule.returns = None
    asked = []

    def exists(path):
      asked.append(path)
      return switched_off
    namespace: dict = {"os": SimpleNamespace(path=SimpleNamespace(exists=exists))}
    exec(compile(ast.Module(body=[rule], type_ignores=[]), "process_config", "exec"), namespace)
    for switched_off, started, runs in ((False, True, True), (False, False, False), (True, True, False), (True, False, False)):
      self.assertEqual(namespace["bev_link"](started, None, None), runs)
    self.assertEqual(set(asked), {"/data/starpilot_bev_link/disabled"})
    health: dict = {}
    exec((ROOT / "openpilot/system/manager/process_health.py").read_text(encoding="utf-8"), health)
    dead = [SimpleNamespace(name=name, shouldBeRunning=True, running=False) for name in ("bev_link", "controlsd")]
    self.assertEqual(health["driving_process_failures"](dead), {"controlsd"})

  def test_green_light_reader_only_tells_the_driver(self):
    source = (ROOT / "openpilot/starpilot/green_light.py").read_text(encoding="utf-8")
    for word in ("pub_sock", "PubMaster", "PubSocket", "Params", "sendcan", "subprocess", "config_realtime_process", "SCHED_FIFO"):
      self.assertNotIn(word, source)
    # the only way out is the driver's notice: nothing else reads the note or imports the reader
    users = {path.relative_to(ROOT).as_posix() for path in (ROOT / "openpilot").rglob("*.py") if "tests" not in path.parts and
             any(name in path.read_text(encoding="utf-8") for name in ("starpilot.green_light", "starpilot_green_light"))}
    self.assertEqual(users, {"openpilot/starpilot/green_light.py", "openpilot/starpilot/audio/departure_alert.py",
                             "openpilot/system/manager/process_config.py"})
    planner = PLANNER.read_text(encoding="utf-8")
    self.assertEqual(planner.count("self.departure_notifications"), 2)
    self.assertIn("hold.departureAlertKind, hold.departureAlertMonoTime = self.departure_notifications.sample(sm, self.CP, self)", planner)

    config = (ROOT / "openpilot/system/manager/process_config.py").read_text(encoding="utf-8")
    self.assertIn('PythonProcess("green_light", "openpilot.starpilot.green_light", green_light, enabled=COMMA_HARDWARE),', config)
    rule = next(node for node in ast.parse(config).body if isinstance(node, ast.FunctionDef) and node.name == "green_light")
    for arg in rule.args.args:
      arg.annotation = None
    rule.returns = None
    for started, wanted, off, runs in ((True, True, False, True), (False, True, False, False), (True, False, False, False), (True, True, True, False)):
      namespace: dict = {"os": SimpleNamespace(path=SimpleNamespace(exists={"/data/starpilot_green_light/disabled": off}.__getitem__))}
      exec(compile(ast.Module(body=[rule], type_ignores=[]), "process_config", "exec"), namespace)
      self.assertEqual(namespace["green_light"](started, SimpleNamespace(get_bool={"GreenLightAlert": wanted}.__getitem__), None), runs)
    health: dict = {}
    exec((ROOT / "openpilot/system/manager/process_health.py").read_text(encoding="utf-8"), health)
    self.assertEqual(health["driving_process_failures"]([SimpleNamespace(name="green_light", shouldBeRunning=True, running=False)]), set())

  def test_custom_files_compile(self):
    files = custom_files()
    self.assertGreaterEqual(len(files), 6)
    for path in files:
      compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
  unittest.main()