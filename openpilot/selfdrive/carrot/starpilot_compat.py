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
from typing import Any

# carrotpilot: openpilot.system.hardware.TICI. StarPilot moved hardware to openpilot.common.hardware and has no TICI
# flag; both AGNOS images still create /TICI on a comma three, which is what carrotpilot's flag checks.
TICI = os.path.isfile('/TICI')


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


for _install in (install_params_compat, install_camera_compat):
  try:
    _install()
  except Exception:
    pass
