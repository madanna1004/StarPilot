"""Is the comma's own screen lit? The external HUD follows it while parked: dark with it, back with it (2026-12-24).

The UI decides when its screen sleeps, and notes it here. The panel itself cannot be asked: opening a graphics window,
as the HUD does, switches the panel on at 65 % whatever the UI wanted (raylib's comma backend), and the UI, which only
writes changes, leaves it so. keep_panel() puts the panel back around such a window.
"""
from __future__ import annotations

import os
from contextlib import contextmanager

NOTE_PATH = "/dev/shm/comma_screen_lit"  # "1" or "0"; in memory, so gone after a reboot
PANEL = "/sys/class/backlight/panel0-backlight"
POWER, BRIGHTNESS = "bl_power", "brightness"
POWER_OFF = "4"


def _read(path: str) -> str | None:
  try:
    with open(path) as f:
      return f.read().strip()
  except OSError:
    return None


def _write(path: str, value: str) -> None:
  try:
    with open(path, "w") as f:
      f.write(value)
  except OSError:
    pass


def note(lit: bool) -> None:
  """The UI's screen went on or off. Written beside and moved into place: a reader never sees half a note."""
  temporary = f"{NOTE_PATH}.{os.getpid()}"
  try:
    with open(temporary, "w") as f:
      f.write("1" if lit else "0")
    os.replace(temporary, NOTE_PATH)
  except OSError:
    pass


def lit() -> bool:
  """On unless the UI says it is off: without a note (UI not up yet) the HUD stays as it is."""
  return _read(NOTE_PATH) != "0"


@contextmanager
def keep_panel():
  """Whatever happens to the comma's panel inside, afterwards it is as before, or dark if the UI sleeps by then."""
  before = {name: _read(f"{PANEL}/{name}") for name in (BRIGHTNESS, POWER)}
  try:
    yield
  finally:
    after = before if lit() else {BRIGHTNESS: "0", POWER: POWER_OFF}
    for name, value in after.items():
      if before[name] is not None and value is not None:  # None: no such panel here (a PC, CI)
        _write(f"{PANEL}/{name}", value)
