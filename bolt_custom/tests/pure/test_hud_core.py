"""The external HUD's place while driving (2026-12-22): core 7 at nice 19, never beside card on core 4."""
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from openpilot.common import display_scheduling as ds

CARROT = Path(ds.__file__).resolve().parents[1] / "selfdrive/carrot"


def place(onroad, online=lambda core: True, policy=None):
  """What DisplayScheduler asks the kernel for, in order, for one thread that starts on the little cores."""
  calls = []
  state = {"cores": {0, 1}, "nice": 0, "policy": os.SCHED_OTHER if policy is None else policy}

  def affinity(tid, cores):
    calls.append(("cores", set(cores))); state["cores"] = set(cores)

  def nice(which, tid, value):
    calls.append(("nice", value)); state["nice"] = value

  def scheduler(tid, value, param):
    calls.append(("policy", value)); state["policy"] = value

  with mock.patch.object(ds, "core_online", online), mock.patch.object(ds, "thread_ids", lambda pid="self": [1]), \
       mock.patch.object(ds.os, "sched_getscheduler", lambda tid: state["policy"]), \
       mock.patch.object(ds.os, "sched_setscheduler", scheduler), \
       mock.patch.object(ds.os, "getpriority", lambda which, tid: state["nice"]), \
       mock.patch.object(ds.os, "setpriority", nice), \
       mock.patch.object(ds.os, "sched_getaffinity", lambda tid: state["cores"]), \
       mock.patch.object(ds.os, "sched_setaffinity", affinity):
    s = ds.DisplayScheduler(ds.CLUSTER_HUD_CORE, enabled=True)
    s.enabled = True
    s.update(onroad, force=True)
  return calls, state


class TestHudCore(unittest.TestCase):
  def test_driving_is_core_7_alone(self):
    _, state = place(True)
    self.assertEqual(state["cores"], {7})

  def test_priority_drops_before_the_move_to_the_model_core(self):
    calls, state = place(True, policy=os.SCHED_FIFO)
    self.assertEqual(calls, [("policy", os.SCHED_OTHER), ("nice", 19), ("cores", {7})])
    self.assertEqual(state["policy"], os.SCHED_OTHER)

  def test_parked_or_core_off_uses_the_little_cores(self):
    self.assertEqual(place(False)[1]["cores"], ds.LITTLE_CORES)
    self.assertEqual(place(True, online=lambda core: core < 4)[1]["cores"], ds.LITTLE_CORES)

  def test_every_hud_start_path_uses_the_one_constant(self):
    for name in ("cluster_autorun.py", "cluster_run.py", "cluster/main.py"):
      found = re.findall(r"DisplayScheduler\(([^,)]+)", (CARROT / name).read_text(encoding="utf-8"))
      self.assertEqual(found, ["CLUSTER_HUD_CORE"], name)


if __name__ == "__main__":
  unittest.main()
