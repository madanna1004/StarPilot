import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cluster_service_names import STARPILOT_SERVICE_ALIASES, RenamedSubMaster, event_field, resolve_services  # noqa: E402

REPO = Path(__file__).resolve().parents[5]


def _live_constant(name: str) -> tuple[str, ...]:
  # read from source: importing cluster_live pulls in raylib and the navi server
  import ast
  tree = ast.parse((Path(__file__).resolve().parents[1] / "cluster_live.py").read_text(encoding="utf-8"))
  for node in tree.body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
      return tuple(ast.literal_eval(node.value))
  raise KeyError(name)


LIVE_SERVICES_BASE = _live_constant("LIVE_SERVICES_BASE")
LIVE_CAN_SERVICES = _live_constant("LIVE_CAN_SERVICES")


def starpilot_services() -> set[str]:
  import re
  text = (REPO / "openpilot" / "cereal" / "services.py").read_text(encoding="utf-8")
  return set(re.findall(r'^\s+"(\w+)":\s*\(', text, re.M))


class FakeSubMaster:
  def __init__(self, services):
    self.services = list(services)
    self.data = {s: SimpleNamespace(name=s) for s in self.services}
    self.alive = {s: s != "carState" for s in self.services}
    self.valid = {s: True for s in self.services}
    self.updated = {s: True for s in self.services}
    self.recv_time = {s: 12.5 for s in self.services}
    self.logMonoTime = {s: 7 for s in self.services}
    self.timeouts = []

  def update(self, timeout):
    self.timeouts.append(timeout)

  def __getitem__(self, s):
    return self.data[s]


def test_every_live_service_resolves_on_starpilot():
  available = starpilot_services()
  kept, wire = resolve_services(LIVE_SERVICES_BASE + LIVE_CAN_SERVICES, available)
  assert all(target in available for target in wire.values())
  dropped = set(LIVE_SERVICES_BASE) - set(kept)
  assert dropped == {"lateralPlan", "navInstructionCarrot", "carrotMan", "carrotNavi"}
  for carrot, starpilot in STARPILOT_SERVICE_ALIASES.items():
    assert wire[carrot] == starpilot


def test_renamed_submaster_reads_with_carrot_names():
  messaging = SimpleNamespace(SubMaster=FakeSubMaster)
  sm = RenamedSubMaster(messaging, ("carState", "liveTracks", "carrotMan", "liveCalibration"),
                        available={"carState", "radarTracks", "extrinsicsCalibration"})
  assert sm.sm.services == ["carState", "radarTracks", "extrinsicsCalibration"]
  assert sm.services == ["carState", "liveTracks", "liveCalibration"]
  assert sm.dropped == ["carrotMan"]
  assert sm["liveTracks"].name == "radarTracks"
  assert sm.alive.get("liveTracks", False) is True
  assert sm.alive.get("carState", True) is False
  assert sm.alive.get("carrotMan", False) is False          # never subscribed: never alive
  assert sm.valid.get("carrotMan", True) is True
  assert sm.updated.get("carrotMan", False) is False
  assert sm.recv_time.get("liveCalibration", 0.0) == 12.5
  assert sm.logMonoTime.get("carrotMan", 0) == 0
  sm.update(20)
  assert sm.sm.timeouts == [20]


def test_unknown_cereal_keeps_every_name():
  kept, wire = resolve_services(("carrotMan", "carState"), None)
  assert kept == ["carrotMan", "carState"] and wire["carrotMan"] == "carrotMan"


def test_event_field_falls_back_to_starpilot_name():
  event = SimpleNamespace(extrinsicsCalibration="cal")
  assert event_field(event, "liveCalibration") == "cal"
  assert event_field(SimpleNamespace(liveCalibration="carrot"), "liveCalibration") == "carrot"
  assert event_field(SimpleNamespace(), "liveDelay") is None
