"""What the cluster HUD needs from params on a StarPilot base.

carrotpilot's Params has get_int and get_float; StarPilot's returns typed values from get (an INT key reads as int)
and has neither, nor put_bool_nonblocking or put_nonblocking. install_params_compat adds them to StarPilot's Params class, in the HUD process only; this module
installs it on import, and cluster_autorun imports it before anything reads params.

carrotpilot's manager writes IsOnroad; StarPilot's writes only IsOffroad (True at manager start, then not started).
StarPilot's Params raises on a key it does not define, so IsOnroad is not registered there: reading it fails and
the HUD falls back to IsOffroad.
"""
from __future__ import annotations

import os
import sys
from typing import Any

# carrotpilot: openpilot.system.hardware.TICI. StarPilot moved hardware to openpilot.common.hardware and has no TICI
# flag; both AGNOS images still create /TICI on a comma three, which is what carrotpilot's flag checks.
TICI = os.path.isfile('/TICI')

# StarPilot's AGNOS 20.8.3 ships comma-deps-raylib 6.0.0.1.post116, whose pyray backends all draw on the CPU (raylib's
# rlsw, no EGL or GLES). The HUD reads its frames back through GLES, so on that raylib the TURZX gets no picture.
# StarPilot's own UI loads a separate GPU build, but that is the nanobind API (raylib_nb), not the pyray the HUD is
# written for. HUD_RAYLIB_DIR holds the pyray and raylib packages of carrotpilot's AGNOS 19.8 (post98, GPU, a binary
# cluster_graphics_cleanup verifies), copied from the comma's other AGNOS slot; when present the HUD imports them.
HUD_RAYLIB_DIR = "/data/carrot_hud_raylib"
HUD_RAYLIB_BINARY = os.path.join("raylib", "_raylib_cffi_comma.abi3.so")


def prefer_hud_raylib(path: str = HUD_RAYLIB_DIR) -> bool:
  if not os.path.isfile(os.path.join(path, HUD_RAYLIB_BINARY)):
    return False
  if "raylib" in sys.modules or "pyray" in sys.modules:
    return False  # too late for this process; cluster_autorun imports this module before any graphics
  if path not in sys.path:
    sys.path.insert(0, path)
  python_path = os.environ.get("PYTHONPATH", "")
  if path not in python_path.split(os.pathsep):
    # the HUD's clean re-exec and its spawned replay workers start new interpreters
    os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (path, python_path) if p)
  return True


def params_is_onroad(params: Any) -> bool:
  try:
    return bool(params.get_bool("IsOnroad"))
  except Exception:
    pass
  # manager.py puts IsOffroad=True before it starts any process, so an unset value is not seen in practice
  return not bool(params.get_bool("IsOffroad"))


def _get_int(self, key: str, block: bool = False, default: int = 0) -> int:
  value = self.get(key, block=block, return_default=True)
  try:
    return int(value)
  except (TypeError, ValueError):
    return default


def _get_float(self, key: str, block: bool = False, default: float = 0.0) -> float:
  value = self.get(key, block=block, return_default=True)
  try:
    return float(value)
  except (TypeError, ValueError):
    return default


def _put_bool_nonblocking(self, key: str, value: bool) -> None:
  self.put_bool(key, value, block=False)  # StarPilot's put_bool already writes in the background unless block=True


def _put_nonblocking(self, key: str, value: Any) -> None:
  self.put(key, value, block=False)


_ADDED_METHODS = {
  "get_int": _get_int,
  "get_float": _get_float,
  "put_bool_nonblocking": _put_bool_nonblocking,
  "put_nonblocking": _put_nonblocking,
}


def install_params_compat(params_class: Any = None) -> None:
  if params_class is None:
    from openpilot.common.params import Params as params_class
  for name, method in _ADDED_METHODS.items():
    if not hasattr(params_class, name):
      setattr(params_class, name, method)


# carrotpilot's DeviceCameraConfig names its cameras fcam, ecam and dcam; StarPilot's says narrow_road, wide_road
# and cabin (same CameraConfig objects).
_CAMERA_ALIASES = {"fcam": "narrow_road", "ecam": "wide_road", "dcam": "cabin"}


def install_camera_compat(config_class: Any = None) -> None:
  if config_class is None:
    from openpilot.common.transformations.camera import DeviceCameraConfig as config_class
  for old, new in _CAMERA_ALIASES.items():
    if not hasattr(config_class, old) and new in getattr(config_class, "__annotations__", {}):
      setattr(config_class, old, property(lambda self, _new=new: getattr(self, _new)))


prefer_hud_raylib()
for _install in (install_params_compat, install_camera_compat):
  try:
    _install()
  except Exception:
    pass
