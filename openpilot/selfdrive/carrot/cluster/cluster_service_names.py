"""Carrot service names on a StarPilot cereal.

StarPilot renames several openpilot services. Each renamed one keeps the Event field number and the struct's field
names (liveTracks and radarTracks are both Event @131 Car.RadarData, liveCalibration and extrinsicsCalibration are both
@19 with the same fields, and so on), so the HUD can read them unchanged once the name is translated. Services that
exist under neither name (carrotMan, carrotNavi, lateralPlan, ...) are left out of the subscription, and every lookup
for them answers as a service that never arrived.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# carrot name -> StarPilot name
STARPILOT_SERVICE_ALIASES: dict[str, str] = {
  "liveTracks": "radarTracks",
  "roadCameraState": "narrowRoadCameraState",
  "liveCalibration": "extrinsicsCalibration",
  "livePose": "deviceMotion",
  "liveParameters": "vehicleParameters",
  "liveDelay": "lateralDelay",
  "liveTorqueParameters": "lateralTorqueParameters",
}


def available_service_names() -> set[str] | None:
  """The services this cereal defines, or None when cereal cannot say (then nothing is filtered)."""
  try:
    from openpilot.cereal.services import SERVICE_LIST
  except Exception:
    try:
      from cereal.services import SERVICE_LIST  # type: ignore
    except Exception:
      return None
  return set(SERVICE_LIST)


def resolve_services(names: Iterable[str], available: set[str] | None) -> tuple[list[str], dict[str, str]]:
  """Keep the carrot names this cereal can serve, in order, and map each to the name to subscribe to."""
  kept: list[str] = []
  wire: dict[str, str] = {}
  for name in names:
    if name in wire:
      continue
    if available is None or name in available:
      target = name
    else:
      target = STARPILOT_SERVICE_ALIASES.get(name, "")
      if not target or target not in available:
        continue
    kept.append(name)
    wire[name] = target
  return kept, wire


def event_field(event: Any, name: str) -> Any | None:
  """event.<name>, or the StarPilot-named field when this schema renamed it."""
  for field in (name, STARPILOT_SERVICE_ALIASES.get(name)):
    if not field:
      continue
    try:
      return getattr(event, field)
    except Exception:
      continue
  return None


class _RenamedView:
  """A SubMaster dict (alive, valid, updated, recv_time, logMonoTime) read with carrot names."""

  def __init__(self, source: Mapping[str, Any], wire: Mapping[str, str]) -> None:
    self._source = source
    self._wire = wire

  def get(self, name: str, default: Any = None) -> Any:
    target = self._wire.get(name)
    if target is None:
      return default
    return self._source.get(target, default)

  def __getitem__(self, name: str) -> Any:
    return self._source[self._wire[name]]

  def __contains__(self, name: object) -> bool:
    return name in self._wire


class RenamedSubMaster:
  """SubMaster over the translated names that answers to carrot names."""

  def __init__(self, messaging: Any, names: Iterable[str], available: set[str] | None = None) -> None:
    requested = list(names)
    if available is None:
      available = available_service_names()
    self.services, self.wire = resolve_services(requested, available)
    self.dropped = [name for name in requested if name not in self.wire]
    self.sm = messaging.SubMaster([self.wire[name] for name in self.services])

  def update(self, timeout: int = 100) -> None:
    self.sm.update(timeout)

  def __getitem__(self, name: str) -> Any:
    return self.sm[self.wire[name]]

  def _view(self, attr: str) -> _RenamedView:
    return _RenamedView(getattr(self.sm, attr), self.wire)

  @property
  def alive(self) -> _RenamedView:
    return self._view("alive")

  @property
  def valid(self) -> _RenamedView:
    return self._view("valid")

  @property
  def updated(self) -> _RenamedView:
    return self._view("updated")

  @property
  def recv_time(self) -> _RenamedView:
    return self._view("recv_time")

  @property
  def logMonoTime(self) -> _RenamedView:
    return self._view("logMonoTime")
