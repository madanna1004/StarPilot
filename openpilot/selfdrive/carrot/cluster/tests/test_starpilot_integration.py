"""The cluster HUD's hooks into StarPilot: param keys, the manager entry, the onroad flag and the build."""
import ast
import re
import sys
from pathlib import Path
from types import SimpleNamespace

CLUSTER = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[5]
OPENPILOT = REPO / "openpilot"
sys.path.insert(0, str(OPENPILOT.parent))


def registered_keys() -> set[str]:
  return set(re.findall(r'\{"([A-Za-z0-9_]+)",\s*\{', (OPENPILOT / "common" / "params_keys.h").read_text(encoding="utf-8")))


def literal_params_reads(path: Path) -> set[str]:
  reads = set()
  for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("get", "get_bool", "get_int", "get_float", "put", "put_bool", "put_int", "put_nonblocking")
        and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
        and node.args[0].value.startswith(("ClusterHud", "UsbGpu", "ClusterNavi", "CarrotNavi"))):
      reads.add(node.args[0].value)
  return reads


def test_hud_param_keys_are_registered():
  keys = registered_keys()
  wanted = {"ClusterHud", "ClusterHudDisplayMode", "ClusterHudOrientation", "ClusterHudMirror", "ClusterHudFps",
            "ClusterHudConnected", "ClusterHudTheme", "ClusterHudPanelLayout", "ShowDateTime", "UsbGpuActive"}
  assert wanted <= keys
  for path in [*CLUSTER.glob("*.py"), CLUSTER.parent / "cluster_autorun.py"]:
    assert literal_params_reads(path) <= keys, path.name
  assert "IsOnroad" not in keys  # StarPilot has IsOffroad; params_is_onroad falls back to it


def test_hud_process_is_registered():
  text = (OPENPILOT / "system" / "manager" / "process_config.py").read_text(encoding="utf-8")
  assert 'PythonProcess("carrot_cluster", "openpilot.selfdrive.carrot.cluster_autorun", cluster_hud' in text
  tree = ast.parse(text)
  fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "cluster_hud")
  namespace: dict = {}
  exec(compile(ast.Module(body=[fn], type_ignores=[]), "process_config", "exec"),
       {"Params": object, "car": SimpleNamespace(CarParams=object)}, namespace)
  cluster_hud = namespace["cluster_hud"]

  class P:
    def __init__(self, value):
      self.value = value

    def get(self, key, block=False, return_default=False):
      assert key == "ClusterHud"
      if isinstance(self.value, Exception):
        raise self.value
      return self.value

  assert cluster_hud(False, P(1), None) is True     # parked too
  assert cluster_hud(True, P(0), None) is False
  assert cluster_hud(True, P(KeyError("ClusterHud")), None) is False


def test_onroad_falls_back_to_isoffroad():
  from openpilot.selfdrive.carrot.starpilot_compat import params_is_onroad

  class StarPilotParams:
    def __init__(self, offroad):
      self.offroad = offroad

    def get_bool(self, key):
      if key == "IsOffroad":
        return self.offroad
      raise KeyError(key)  # UnknownKeyName on a real Params

  class CarrotParams:
    def get_bool(self, key):
      return {"IsOnroad": True}[key]

  assert params_is_onroad(StarPilotParams(offroad=False)) is True
  assert params_is_onroad(StarPilotParams(offroad=True)) is False
  assert params_is_onroad(CarrotParams()) is True


def test_no_direct_isonroad_reads_left():
  for path in [*CLUSTER.glob("*.py"), CLUSTER.parent / "cluster_autorun.py"]:
    assert 'get_bool("IsOnroad")' not in path.read_text(encoding="utf-8"), path.name


def test_cluster_library_builds_on_starpilot_arch():
  assert "'openpilot/selfdrive/carrot/cluster/SConscript'" in (REPO / "SConstruct").read_text(encoding="utf-8")
  assert "comma_arm64" in (CLUSTER / "SConscript").read_text(encoding="utf-8")


def test_params_compat_adds_typed_int_and_float_reads():
  from openpilot.selfdrive.carrot.starpilot_compat import install_params_compat

  class StarPilotParams:
    values = {"ClusterHudFps": 10, "Ratio": 1.5, "Blank": None}

    def get(self, key, block=False, return_default=False):
      return self.values[key]

  install_params_compat(StarPilotParams)
  p = StarPilotParams()
  assert p.get_int("ClusterHudFps") == 10
  assert p.get_float("Ratio") == 1.5
  assert p.get_int("Blank") == 0 and p.get_float("Blank") == 0.0

  class CarrotParams:
    def get_int(self, key):
      return 7

  install_params_compat(CarrotParams)
  assert CarrotParams().get_int("x") == 7  # an existing get_int is kept


def test_vehicle_slot_keys_registered():
  assert {f"ClusterHudVehicleSlot{n}" for n in range(1, 5)} <= registered_keys()


def test_params_compat_adds_nonblocking_puts():
  from openpilot.selfdrive.carrot.starpilot_compat import install_params_compat

  class StarPilotParams:
    def __init__(self):
      self.calls = []

    def put(self, key, value, block=False):
      self.calls.append(("put", key, value, block))

    def put_bool(self, key, value, block=False):
      self.calls.append(("put_bool", key, value, block))

  install_params_compat(StarPilotParams)
  p = StarPilotParams()
  p.put_bool_nonblocking("ClusterHudConnected", True)
  p.put_nonblocking("ClusterHudFps", 10)
  assert p.calls == [("put_bool", "ClusterHudConnected", True, False), ("put", "ClusterHudFps", 10, False)]


def test_camera_compat_keeps_carrot_names():
  from dataclasses import dataclass
  from openpilot.selfdrive.carrot.starpilot_compat import install_camera_compat

  @dataclass(frozen=True)
  class DeviceCameraConfig:
    narrow_road: str
    cabin: str
    wide_road: str

  install_camera_compat(DeviceCameraConfig)
  config = DeviceCameraConfig("road", "driver", "wide")
  assert (config.fcam, config.dcam, config.ecam) == ("road", "driver", "wide")


def test_hud_takes_tici_from_compat():
  for path in (CLUSTER.parent / "cluster_autorun.py", CLUSTER.parent / "cluster_run.py", CLUSTER / "main.py"):
    text = path.read_text(encoding="utf-8")
    assert "openpilot.system.hardware import TICI" not in text, path.name
    assert "starpilot_compat import TICI" in text, path.name


def test_hud_raylib_dir_goes_first_when_present():
  import os
  import sys
  import tempfile
  from openpilot.selfdrive.carrot import starpilot_compat

  saved_path, saved_env = list(sys.path), os.environ.get("PYTHONPATH")
  saved_mods = {name: sys.modules.pop(name) for name in ("raylib", "pyray") if name in sys.modules}
  try:
    with tempfile.TemporaryDirectory() as root:
      assert not starpilot_compat.prefer_hud_raylib(root)  # no GPU raylib copied there
      os.makedirs(os.path.join(root, "raylib"))
      open(os.path.join(root, starpilot_compat.HUD_RAYLIB_BINARY), "wb").close()
      assert starpilot_compat.prefer_hud_raylib(root)
      assert sys.path[0] == root
      assert os.environ["PYTHONPATH"].split(os.pathsep)[0] == root
      sys.modules["pyray"] = object()
      assert not starpilot_compat.prefer_hud_raylib(root)  # graphics already loaded
  finally:
    sys.path[:] = saved_path
    sys.modules.pop("pyray", None)
    sys.modules.update(saved_mods)
    if saved_env is None:
      os.environ.pop("PYTHONPATH", None)
    else:
      os.environ["PYTHONPATH"] = saved_env


def test_h264_bridges_built_for_the_comma():
  loggerd = REPO / "openpilot" / "system" / "loggerd"
  sconscript = (loggerd / "SConscript").read_text(encoding="utf-8")
  rule = sconscript[sconscript.index('if arch == "comma_arm64":\n  bridge_libs'):]
  for name in ("cluster_h264_encoder_bridge", "cluster_h264_decoder_bridge"):
    assert f"'{name}'" in rule, name
  for source in ("encoder/cluster_h264_encoder_bridge.cc", "encoder/cluster_h264_encoder.cc",
                 "decoder/cluster_h264_decoder_bridge.cc", "decoder/cluster_h264_decoder.cc"):
    text = (loggerd / source).read_text(encoding="utf-8")
    assert "third_party/linux/include/v4l2-controls.h" not in text, source  # StarPilot has no copy there
  assert (REPO / "openpilot" / "common" / "poll_timeout.h").is_file()
  pipeline = (CLUSTER / "cluster_h264_pipeline.py").read_text(encoding="utf-8")
  assert '"system" / "loggerd" / "libcluster_h264_encoder_bridge.so"' in pipeline


def test_navi_receiver_runs_parked_only_with_the_hud():
  text = (OPENPILOT / "system" / "manager" / "process_config.py").read_text(encoding="utf-8")
  assert 'PythonProcess("carrot_navi", "openpilot.starpilot.navigation.carrot_navi_ws", carrot_navi_receiver)' in text
  tree = ast.parse(text)
  fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("cluster_hud", "carrot_navi_receiver")]
  namespace: dict = {"Params": object, "car": SimpleNamespace(CarParams=object)}  # one dict: the functions call each other
  exec(compile(ast.Module(body=fns, type_ignores=[]), "process_config", "exec"), namespace)
  receiver = namespace["carrot_navi_receiver"]

  class P:
    def __init__(self, value):
      self.value = value

    def get(self, key, block=False, return_default=False):
      return self.value

  assert receiver(True, P(0), None) is True    # onroad, as before
  assert receiver(False, P(0), None) is False  # parked without the HUD, as before
  assert receiver(False, P(1), None) is True   # parked with the HUD: the map shows while parked


def test_hud_gets_navi_through_the_relay_on_starpilot():
  autorun = (CLUSTER.parent / "cluster_autorun.py").read_text(encoding="utf-8")
  assert "args.extend(_navi_relay_args())" in autorun
  for flag in ('"--navi-overlay"', '"--navi-no-beacon"', '"--navi-map-params"', "HUD_NAVI_HOST", "HUD_NAVI_PORT"):
    assert flag in autorun, flag
  assert '"carrotNavi" in SERVICE_LIST' in autorun  # carrotpilot keeps reading carrotNavi as before
  main = (CLUSTER / "main.py").read_text(encoding="utf-8")
  assert '"--navi-map-params"' in main and "map_config=_navi_map_config_from_params() if navi_map_params" in main
  relay = (CLUSTER.parent / "navi_hud_relay.py").read_text(encoding="utf-8")
  assert 'HUD_NAVI_HOST = "127.0.0.1"' in relay  # never on the phone's network
  ws = (OPENPILOT / "starpilot" / "navigation" / "carrot_navi_ws.py").read_text(encoding="utf-8")
  assert "relay = HudNaviRelay(log=log)" in ws and "CarrotNaviServer(log=log, relay=relay, " in ws


def test_decoder_found_without_the_by_path_link(tmp_path=None):
  import tempfile
  sys.path.insert(0, str(CLUSTER))
  from cluster_h264_decoder import resolve_decoder_device

  root = Path(tmp_path or tempfile.mkdtemp())
  platform = root / "devices" / "aa00000.qcom,vidc"
  camera = root / "devices" / "cam_sync"
  platform.mkdir(parents=True)
  camera.mkdir(parents=True)
  sysfs, dev = root / "sysfs", root / "dev"
  sysfs.mkdir()
  dev.mkdir()
  for name, target, index in (("video1", camera, "0"), ("video32", platform, "0"), ("video33", platform, "1")):
    (sysfs / name).mkdir()
    (sysfs / name / "index").write_text(index + "\n")
    try:
      (sysfs / name / "device").symlink_to(target, target_is_directory=True)
    except OSError:
      return  # no symlinks on this PC (Windows without developer mode); the comma checks it
    (dev / name).write_text("")
  missing = str(root / "by-path" / "platform-aa00000.qcom_vidc-video-index0")
  assert resolve_decoder_device(missing, sysfs, dev) == str(dev / "video32")  # AGNOS 20.8: no index0 link
  link = root / "by-path-present"
  link.write_text("")
  assert resolve_decoder_device(str(link), sysfs, dev) == str(link)  # AGNOS 19.8 / carrot: the link, as before


def test_replay_reads_starpilot_service_names():
  sys.path.insert(0, str(CLUSTER))
  from cluster_route_replay import carrot_which

  class Event:
    def __init__(self, name):
      self.name = name
      setattr(self, name, object())

    def which(self):
      return self.name

  # StarPilot's own logs, and carrotpilot logs read with StarPilot's schema, use the new names
  assert carrot_which(Event("extrinsicsCalibration")) == ("liveCalibration", "extrinsicsCalibration")
  assert carrot_which(Event("deviceMotion")) == ("livePose", "deviceMotion")
  assert carrot_which(Event("narrowRoadCameraState")) == ("roadCameraState", "narrowRoadCameraState")
  assert carrot_which(Event("radarTracks")) == ("liveTracks", "radarTracks")
  assert carrot_which(Event("carState")) == ("carState", "carState")  # unchanged names pass through
  assert carrot_which(Event("liveCalibration")) == ("liveCalibration", "liveCalibration")  # carrot schema


FONT_FALLBACKS_NOT_SHIPPED = {"malgun.ttf", "JetBrainsMono-Bold.ttf"}  # a PC's Windows font; an optional fallback


def test_hud_fonts_ship_with_starpilot():
  # StarPilot ships no Korean HUD font: without these the HUD fell back to JetBrains Mono and drew "설정" as "??".
  sources = [path for path in [*CLUSTER.glob("*.py"), *(OPENPILOT / "selfdrive" / "navdy").glob("*.py")]]
  named = set()
  for path in sources:
    named |= set(re.findall(r'"([A-Za-z0-9_-]+\.(?:ttf|otf))"', path.read_text(encoding="utf-8")))
  fonts = OPENPILOT / "selfdrive" / "assets" / "fonts"
  assert "KaiGenGothicKR-Bold.ttf" in named
  missing = sorted(name for name in named - FONT_FALLBACKS_NOT_SHIPPED
                   if not (fonts / name).is_file() and not (fonts / "wanted" / name).is_file())
  assert not missing, missing
  assert (fonts / "Pretendard-LICENSE.txt").is_file() and (fonts / "wanted" / "OFL.txt").is_file()


def _module_constant(path: Path, name: str):
  for node in ast.parse(path.read_text(encoding="utf-8")).body:
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
      return eval(compile(ast.Expression(node.value), str(path), "eval"), {"frozenset": frozenset})
  raise AssertionError(f"{name} not in {path.name}")


def test_hud_camera_sign_follows_starpilots_camera_rule():
  sys.path.insert(0, str(CLUSTER))
  import cluster_navi
  ws = OPENPILOT / "starpilot" / "navigation" / "carrot_navi_ws.py"
  assert cluster_navi.CAMERA_SDI_TYPES == _module_constant(ws, "CAMERA_SDI_TYPES")
  assert cluster_navi.SECTION_SDI_TYPES == _module_constant(ws, "SECTION_SDI_TYPES")
  assert cluster_navi.CAMERA_SHOW_M == _module_constant(OPENPILOT / "starpilot" / "ui" / "onroad_carrot_hud.py", "CARROT_CAM_SHOW_M")


def test_hud_camera_sign_picks_the_camera_like_starpilot():
  sys.path.insert(0, str(CLUSTER))
  from cluster_models import NaviItemMeta, NaviSpeedInfo
  from cluster_navi import camera_ring_level, speed_camera_ahead
  meta = NaviItemMeta(sequence=1, source_timestamp_ms=0, received_mono_s=0.0)

  def speed(**kw):
    return NaviSpeedInfo(meta=meta, current_kph=0.0, **kw)

  assert speed_camera_ahead(None) is None
  assert speed_camera_ahead(speed()) is None
  assert speed_camera_ahead(speed(sdi_type=1, sdi_distance_m=300, sdi_speed_limit_kph=50)) == (50, 300, False)
  assert speed_camera_ahead(speed(sdi_type=1, sdi_distance_m=1200, sdi_speed_limit_kph=50)) is None  # beyond 1 km
  # a speed bump (22) or a camera without a limit is skipped; the secondary camera then decides
  assert speed_camera_ahead(speed(sdi_type=22, sdi_distance_m=80, sdi_speed_limit_kph=30, secondary_sdi_type=0,
                                  secondary_sdi_distance_m=400, secondary_sdi_speed_limit_kph=60)) == (60, 400, False)
  assert speed_camera_ahead(speed(sdi_type=17, sdi_distance_m=123)) is None  # today's live item: no limit, no sign
  assert speed_camera_ahead(speed(sdi_type=2, sdi_distance_m=3000, sdi_speed_limit_kph=100)) == (100, 3000, True)
  assert speed_camera_ahead(speed(sdi_type=1, sdi_distance_m=200, sdi_speed_limit_kph=50, section_active=True,
                                  section_speed_limit_kph=80, section_remaining_distance_m=4200.0)) == (80, 4200, True)
  assert [camera_ring_level(v, 50) for v in (40, 43, 51)] == ["normal", "warn", "over"]
