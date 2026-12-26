"""Draws our own large-screen overlays (local). One failing overlay must not take down the driving screen."""
import time

from openpilot.common.swaglog import cloudlog

REPORT_S = 60.0


class OverlayRunner:
  def __init__(self):
    self.cpu: dict[str, float] = {}      # processor seconds of each overlay since the last report
    self.failed_at: dict[str, float] = {}
    self.frames, self.since = 0, time.monotonic()

  def report(self) -> None:
    """Average processor time per frame of each overlay, one log line a minute."""
    self.frames += 1
    now = time.monotonic()
    if now - self.since < REPORT_S:
      return
    parts = ", ".join(f"{name} {1000.0 * spent / self.frames:.2f}" for name, spent in sorted(self.cpu.items(), key=lambda item: -item[1]))
    frames = self.frames
    self.cpu.clear()
    self.frames, self.since = 0, now
    try:
      cloudlog.warning(f"overlay cpu ms/frame over {frames} frames: {parts}")
    except Exception:
      pass  # a report is never worth a frame

  def add(self, name: str, started: float) -> None:
    self.cpu[name] = self.cpu.get(name, 0.0) + (time.process_time() - started)

  def run(self, name: str, draw, *args) -> None:
    """At most one log entry a minute for an overlay that fails."""
    started = time.process_time()
    try:
      draw(*args)
    except Exception:
      now = time.monotonic()
      if now - self.failed_at.get(name, -1e9) >= REPORT_S:
        self.failed_at[name] = now
        cloudlog.exception(f"{name} overlay failed")
    finally:
      self.add(name, started)
