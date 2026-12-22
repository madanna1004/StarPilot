"""What the cluster HUD needs from params on a StarPilot base.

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
