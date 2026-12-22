"""What the cluster HUD needs from params on a StarPilot base.

carrotpilot's Params has get_int and get_float; StarPilot's returns typed values from get (an INT key reads as int)
and has neither. install_params_compat adds the two to StarPilot's Params class, in the HUD process only; this module
installs it on import, and cluster_autorun imports it before anything reads params.

carrotpilot's manager writes IsOnroad; StarPilot's writes only IsOffroad (True at manager start, then not started).
StarPilot's Params raises on a key it does not define, so IsOnroad is not registered there: reading it fails and
the HUD falls back to IsOffroad.
"""
from __future__ import annotations

from typing import Any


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


def install_params_compat(params_class: Any = None) -> None:
  if params_class is None:
    from openpilot.common.params import Params as params_class
  if not hasattr(params_class, "get_int"):
    params_class.get_int = _get_int
  if not hasattr(params_class, "get_float"):
    params_class.get_float = _get_float


try:
  install_params_compat()
except Exception:
  pass
