"""Client for the Filament 3D view helper (carrot cluster HUD, 2026-12-21).

Off unless the file /data/filament/enabled exists. The helper is a separate process; on any problem (not ready,
slow, crashed, or the driving model dropping frames) render() returns False and the HUD draws its raylib scene.
"""
from __future__ import annotations

import mmap
import os
import select
import struct
import subprocess
import time
from pathlib import Path

ROOT = Path("/data/filament")
FLAG = ROOT / "enabled"
HELPER = ROOT / "hud" / "filament_hud"
LOG = ROOT / "hud.log"
MAGIC = 0x46485544
READY = 0x52454459
FRAME_TIMEOUT_S = 0.08
START_TIMEOUT_S = 15.0
MAX_TIMEOUTS = 3
MODEL_DROP_START_MAX = 1.0   # percent; do not start while the driving model already drops frames
MODEL_DROP_STOP = 2.0        # percent; stop for good once reached (openpilot itself alerts at 20)
MODEL_STALE_S = 1.0

_model = {"t": 0.0, "drop": 0.0, "exec_ms": 0.0}


def note_model(frame_drop_perc: float, execution_time_s: float) -> None:
    """Called by the live source on every modelV2 message."""
    _model["t"] = time.monotonic()
    _model["drop"] = float(frame_drop_perc)
    _model["exec_ms"] = float(execution_time_s) * 1000.0
    _exec_samples.append(_model["exec_ms"])
    del _exec_samples[:-400]


_exec_samples: list[float] = []


def _log(text: str) -> None:
    try:
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            LOG.unlink()
        with LOG.open("a") as f:
            f.write(f"{time.strftime('%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


class FilamentView:
    def __init__(self, width: int, height: int, model_path: Path) -> None:
        self.width, self.height = width, height
        self.model_path = model_path
        self.proc: subprocess.Popen | None = None
        self.buffer: mmap.mmap | None = None
        self.shm_path = Path(f"/dev/shm/carrot_filament_{os.getpid()}_{id(self)}")
        self.failed = ""
        self._ready = False
        self._pending = False
        self._warm = False
        self._timeouts = 0
        self._started_t = 0.0
        self._flag_t = -10.0
        self._flag = False
        self._ms: list[float] = []
        self._stats_t = time.monotonic()

    # -- switches ---------------------------------------------------------------------------------------------
    def wanted(self) -> bool:
        now = time.monotonic()
        if now - self._flag_t > 2.0:
            self._flag_t = now
            flag = FLAG.exists() and HELPER.exists()
            if flag != self._flag:
                self._flag = flag
                self.failed = ""       # switching off and on again allows a new try
                self._timeouts = 0
                if not flag:
                    self.close()
            self._write_stats(now)
        if not self._flag or self.failed:
            return False
        if now - _model["t"] < MODEL_STALE_S:
            if self.proc is None:
                return _model["drop"] <= MODEL_DROP_START_MAX
            if _model["drop"] >= MODEL_DROP_STOP:
                self._fail(f"driving model drops {_model['drop']:.1f}% of frames")
                return False
        return True

    @property
    def drawing(self) -> bool:
        return self._ready and self._warm and not self._pending and not self.failed

    def _write_stats(self, now: float) -> None:
        if now - self._stats_t < 10.0:
            return
        self._stats_t = now
        if now - _model["t"] < MODEL_STALE_S and _exec_samples:
            ex = sorted(_exec_samples)
            ms = sorted(self._ms) or [0.0]
            _log(f"filament={'on' if self.drawing else 'off'} render_ms={ms[len(ms) // 2]:.1f}/{ms[-1]:.1f} "
                 f"model_ms={ex[len(ex) // 2]:.1f}/{ex[int(len(ex) * 0.99)]:.1f} model_drop={_model['drop']:.2f}%")
        self._ms.clear()
        _exec_samples.clear()

    # -- process ----------------------------------------------------------------------------------------------
    def _start(self) -> None:
        size = self.width * self.height * 4
        fd = os.open(self.shm_path, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
        try:
            os.ftruncate(fd, size)
            self.buffer = mmap.mmap(fd, size)
        finally:
            os.close(fd)
        with (ROOT / "helper.log").open("wb") as err:
            self.proc = subprocess.Popen(
                [str(HELPER), str(self.shm_path), str(self.width), str(self.height), str(HELPER.parent), str(self.model_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, bufsize=0)
        os.set_blocking(self.proc.stdin.fileno(), False)
        self._started_t = time.monotonic()
        self._ready = self._pending = self._warm = False

    def _fail(self, reason: str) -> None:
        self.failed = reason
        _log(f"stopped, using the raylib view: {reason}")
        self.close()

    def close(self) -> None:
        proc, self.proc = self.proc, None
        self._ready = self._pending = False
        if proc is not None:
            proc.kill()
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
        # The mapping is left to the garbage collector: a texture upload may still hold a view of it.
        self.buffer = None
        self.shm_path.unlink(missing_ok=True)

    def _read_reply(self, timeout: float) -> tuple[int, float] | None:
        fd = self.proc.stdout.fileno()
        if not select.select([fd], [], [], max(0.0, timeout))[0]:
            return None
        data = os.read(fd, 8)          # replies are 8 bytes, written at once
        if len(data) != 8:
            raise BrokenPipeError("helper exited")
        return struct.unpack("<If", data)

    # -- frame ------------------------------------------------------------------------------------------------
    def render(self, payload: bytes) -> bool:
        """Render one scene; True when self.buffer holds this frame (RGBA, premultiplied, top row first)."""
        try:
            if self.proc is None:
                self._start()
                _log("helper started")
                return False
            if not self._ready:
                reply = self._read_reply(0.0)
                if reply is None:
                    if time.monotonic() - self._started_t > START_TIMEOUT_S:
                        self._fail("helper did not start in time")
                    return False
                if reply[0] != READY:
                    raise BrokenPipeError("bad hello")
                self._ready = True
                self.shm_path.unlink(missing_ok=True)   # both sides have it mapped; nothing is left after a crash
                _log(f"helper ready after {time.monotonic() - self._started_t:.1f} s")
            if self._pending:          # an earlier frame timed out; take its late reply before sending again
                if self._read_reply(0.0) is None:
                    if time.monotonic() - self._sent_t > (1.0 if self._warm else START_TIMEOUT_S):
                        self._fail("helper hangs")
                    return False
                self._pending = False
                self._warm = True
            deadline = time.monotonic() + FRAME_TIMEOUT_S
            self._sent_t = time.monotonic()
            data = memoryview(struct.pack("<II", MAGIC, len(payload)) + payload)
            fd = self.proc.stdin.fileno()
            while data:
                if not select.select([], [fd], [], max(0.0, deadline - time.monotonic()))[1]:
                    self._fail("helper does not accept data")   # half-sent message: cannot resume
                    return False
                data = data[os.write(fd, data):]
            reply = self._read_reply(deadline - time.monotonic())
            if reply is None:
                self._pending = True
                if not self._warm:     # the first frame compiles shaders
                    return False
                self._timeouts += 1
                if self._timeouts >= MAX_TIMEOUTS:
                    self._fail(f"{MAX_TIMEOUTS} frames slower than {FRAME_TIMEOUT_S * 1000:.0f} ms")
                return False
            status, ms = reply
            if status == 1:
                self._fail("scene rejected")
                return False
            self._warm = True
            self._ms.append(ms)
            return status == 0
        except (OSError, ValueError, struct.error) as exc:
            self._fail(f"{type(exc).__name__}: {exc}")
            return False
