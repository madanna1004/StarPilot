"""The external HUD's own test files, in a program of their own.

They are written for pytest, and nothing in CI ran them: StarPilot's unit test job only loaded them, which mixed the HUD
(its raylib, its additions to Params and to the camera names) into the program of some 7,000 other tests.
"""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from openpilot.common.prefix import OpenpilotPrefix

ROOT = Path(__file__).resolve().parents[3]
HUD_TESTS = ROOT / "openpilot/selfdrive/carrot/cluster/tests"
TEST_COUNT = 88  # with every parameter; fewer means a file or a test was lost


class TestHudFiles(unittest.TestCase):
  @unittest.skipIf(importlib.util.find_spec("pytest") is None, "the comma has no pytest")
  def test_every_hud_test_runs_and_passes(self):
    with OpenpilotPrefix():
      run = subprocess.run([sys.executable, "-m", "pytest", "-q", "--import-mode=importlib", str(HUD_TESTS)],
                           cwd=ROOT, env=dict(os.environ), capture_output=True, text=True, timeout=600, check=False)
    output = f"{run.stdout[-8000:]}\n{run.stderr[-2000:]}"
    self.assertEqual(run.returncode, 0, output)
    passed = re.search(r"(\d+) passed", run.stdout)
    self.assertIsNotNone(passed, output)
    self.assertGreaterEqual(int(passed[1]) if passed else 0, TEST_COUNT, output)

  def test_the_unit_test_runner_leaves_them_alone(self):
    # in a clean program: here "tools" can be another package (openpilot/tools)
    code = "import runpy; print(*runpy.run_path('tools/test_runner.py')['IGNORED'], sep='\\n')"
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                         capture_output=True, text=True, timeout=60, check=False)
    self.assertIn(str(HUD_TESTS), run.stdout.splitlines(), run.stderr[-2000:])


if __name__ == "__main__":
  unittest.main()
