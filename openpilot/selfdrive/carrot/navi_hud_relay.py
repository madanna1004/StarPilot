"""Copy the navigation app's traffic to the external cluster HUD's own receiver (StarPilot only).

On StarPilot, carrot_navi_ws owns the app connection on TCP 7714 and keeps doing all it does (the onroad card, the
camera slowdown, the launch signal). It refuses the map video, and StarPilot's cereal has no carrotNavi, so the HUD
cannot get the map the carrotpilot way. When the HUD is on, the HUD runs carrotpilot's own receiver
(CarrotNaviReceiver) on HUD_NAVI_HOST:HUD_NAVI_PORT, and this relay lets carrot_navi_ws:

- send the app's requirements_query to that receiver and answer the app with the receiver's manifest, which also
  enables the images and the map video (every JSON item stays enabled, so carrot_navi_ws keeps its own inputs), and
- copy every message the app sends on that session to the same path on the receiver.

The app hears nothing from the HUD but that manifest. A HUD that is off, slow or failing only loses its copy:
negotiation falls back to carrot_navi_ws's own manifest, and copies go through bounded queues that drop rather than
make carrot_navi_ws wait. Nothing here is awaited on carrot_navi_ws's item path.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

HUD_NAVI_HOST = "127.0.0.1"
HUD_NAVI_PORT = 7715
CONNECT_TIMEOUT_S = 1.0
NEGOTIATE_TIMEOUT_S = 1.5
STREAM_QUEUE = {"json": 64, "image": 16, "render": 32}  # messages; a full queue drops the newest
RENEGOTIATE_EVERY_S = 30.0  # at most this often, ask the app for a new manifest so the HUD gets the session
HUD_UP_BEFORE_RENEGOTIATE_S = 5.0  # ...once the HUD's receiver has answered /health this long


# Binary packets start with CNV2, version, message type, format, flags (carrot_navi.BINARY_HEADER, 40 bytes).
HEADER_BYTES, VIDEO_FRAME, KEYFRAME = 40, 3, 1


def has_idr(payload: bytes) -> bool:
  """An H.264 access unit (Annex B) with an IDR slice: it decodes without any earlier frame."""
  at = payload.find(b"\x00\x00\x01")
  while 0 <= at < len(payload) - 3:
    if payload[at + 3] & 0x1F == 5:
      return True
    at = payload.find(b"\x00\x00\x01", at + 3)
  return False


def video_frame(data: Any) -> bool:
  return isinstance(data, bytes) and len(data) >= HEADER_BYTES and data[5] == VIDEO_FRAME


def key_frame(data: bytes) -> bool:
  """Only asked after a drop, so the scan costs nothing in normal running."""
  return bool(data[7] & KEYFRAME) or has_idr(data[HEADER_BYTES:])


def cluster_hud_enabled() -> bool:
  try:
    from openpilot.common.params import Params
    return Params().get("ClusterHud", return_default=True) == 1
  except Exception:
    return False


def _valid_manifest(value: Any) -> bool:
  return (isinstance(value, dict) and value.get("type") == "subscription_manifest" and value.get("protocol_version") == 2
          and isinstance(value.get("session_id"), str) and bool(value["session_id"])
          and isinstance(value.get("revision"), int) and isinstance(value.get("streams"), list))


class RelayStream:
  """One app item socket's copy to the HUD: connects in the background, sends through a bounded queue."""

  def __init__(self, relay: HudNaviRelay, kind: str, session: str, name: str) -> None:
    self.relay, self.kind, self.path = relay, kind, f"/api/navi/ws/v2/{kind}/{session}/{name}"
    self.queue: asyncio.Queue = asyncio.Queue(maxsize=STREAM_QUEUE.get(kind, 16))
    self.dropped = 0
    self._broken = False  # a video frame was dropped: the ones after it cannot be decoded until a key frame
    self.dead = False
    self._task = asyncio.create_task(self._pump())

  def offer(self, data: str | bytes) -> None:
    if self.dead:
      return
    frame = video_frame(data)
    if frame and self._broken and not key_frame(data):
      self.dropped += 1
      return
    try:
      self.queue.put_nowait(data)
    except asyncio.QueueFull:
      self.dropped += 1
      self._broken = self._broken or self.kind == "render"
    else:
      if frame:
        self._broken = False

  async def _read(self, ws) -> None:
    """Read the receiver's side: aiohttp answers its heartbeat pings only while something reads the socket."""
    try:
      async for _ in ws:
        pass
    except Exception:
      pass
    finally:
      self.dead = True
      try:
        self.queue.put_nowait(None)  # wake the sender so it ends too
      except asyncio.QueueFull:
        pass

  async def _pump(self) -> None:
    ws = None
    reader = None
    try:
      ws = await self.relay._connect(self.path)
      if ws is None:
        return
      reader = asyncio.create_task(self._read(ws))
      while True:
        data = await self.queue.get()
        if data is None:
          return
        if ws.closed:
          return
        if isinstance(data, bytes):
          await ws.send_bytes(data)
        else:
          await ws.send_str(data)
    except asyncio.CancelledError:
      raise
    except Exception as exc:
      self.relay._note(f"{self.kind} copy stopped: {type(exc).__name__}")
    finally:
      self.dead = True
      if ws is not None and not ws.closed:
        try:
          await ws.close()
        except Exception:
          pass
      if reader is not None:
        reader.cancel()

  async def close(self) -> None:
    self.dead = True
    if self.dropped:
      self.relay.log("info", f"carrot_navi: HUD relay dropped {self.dropped} {self.kind} messages of this stream")
    try:
      self.queue.put_nowait(None)
    except asyncio.QueueFull:
      self._task.cancel()
    try:
      await asyncio.wait_for(asyncio.shield(self._task), timeout=1.0)
    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
      self._task.cancel()


class HudNaviRelay:
  def __init__(self, host: str = HUD_NAVI_HOST, port: int = HUD_NAVI_PORT,
               enabled: Callable[[], bool] = cluster_hud_enabled, log: Callable[[str, str], None] | None = None) -> None:
    self.base = f"http://{host}:{port}"
    self.enabled = enabled
    self.log = log or (lambda level, msg: None)
    self.backed_session: str | None = None  # the session the HUD's receiver negotiated and still holds
    self._session = None
    self._control = None
    self._control_task: asyncio.Task | None = None
    self._hud_up_since: float | None = None
    self._last_renegotiate = -1e9
    self._declined = False  # the HUD's receiver refused the app's catalog: don't keep asking the app to renegotiate
    self._notes: set[str] = set()

  def _note(self, msg: str) -> None:
    if msg not in self._notes and len(self._notes) < 64:
      self._notes.add(msg)
      self.log("info", f"carrot_navi: HUD relay {msg}")

  async def _client(self):
    if self._session is None or self._session.closed:
      import aiohttp
      self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=CONNECT_TIMEOUT_S))
    return self._session

  async def _connect(self, path: str):
    try:
      session = await self._client()
      # compress=0 like the app's own client: the receiver refuses compressed frames
      return await asyncio.wait_for(session.ws_connect(self.base + path, compress=0, max_msg_size=8 * 1024 * 1024,
                                                       autoping=True, heartbeat=None), timeout=CONNECT_TIMEOUT_S)
    except Exception as exc:
      self._note(f"cannot reach the HUD receiver ({type(exc).__name__})")
      return None

  # --- control ----------------------------------------------------------------------------------------------
  async def negotiate(self, raw_query: str, app_version: str) -> dict | None:
    """The HUD receiver's manifest for the app's requirements_query, or None (then carrot_navi_ws uses its own)."""
    await self.close_control()
    if not self.enabled():
      return None
    ws = await self._connect(f"/api/navi/ws/v2/control/{app_version or 'unknown'}")
    if ws is None:
      return None
    try:
      await ws.send_str(raw_query)
      msg = await asyncio.wait_for(ws.receive(), timeout=NEGOTIATE_TIMEOUT_S)
      manifest = json.loads(msg.data) if isinstance(msg.data, str) else None
    except Exception as exc:
      self._note(f"negotiation failed ({type(exc).__name__})")
      manifest = None
    if not _valid_manifest(manifest):
      if isinstance(manifest, dict):
        # "busy" passes by itself (the HUD still held the last connection); a refused catalog does not
        self._declined = manifest.get("code") != "receiver_busy"
        self._note(f"HUD receiver declined: {str(manifest.get('message') or manifest.get('code'))[:120]}")
      try:
        await ws.close()
      except Exception:
        pass
      return None
    self._control = ws
    self._declined = False
    self.backed_session = manifest["session_id"]
    self._control_task = asyncio.create_task(self._hold_control(ws))
    self._note("HUD receiver negotiated a session")
    return manifest

  async def _hold_control(self, ws) -> None:
    """Read the HUD's side of the control socket (answers its pings); when it closes, the HUD lost the session."""
    try:
      async for _ in ws:
        pass
    except Exception:
      pass
    finally:
      if self._control is ws:
        self._control = None
        self.backed_session = None

  def forward_control(self, raw: str) -> None:
    ws = self._control
    if ws is None or ws.closed:
      return

    async def send() -> None:
      try:
        await ws.send_str(raw)
      except Exception:
        pass
    asyncio.create_task(send())

  async def close_control(self) -> None:
    ws, task = self._control, self._control_task
    self._control, self._control_task, self.backed_session = None, None, None
    if ws is not None and not ws.closed:
      try:
        await ws.close()
      except Exception:
        pass
    if task is not None:
      task.cancel()

  # --- item sockets -----------------------------------------------------------------------------------------
  def open_stream(self, kind: str, session: str, name: str) -> RelayStream | None:
    if session != self.backed_session:
      return None
    return RelayStream(self, kind, session, name)

  # --- keeping the HUD in the session -----------------------------------------------------------------------
  async def _hud_answers(self) -> bool:
    try:
      session = await self._client()
      async with session.get(self.base + "/health", timeout=CONNECT_TIMEOUT_S) as response:
        return response.status == 200
    except Exception:
      return False

  async def wants_renegotiation(self, current_session: str | None) -> bool:
    """True when the app should be asked for a new manifest: the HUD is on and up, but not in the live session."""
    now = time.monotonic()
    if self._declined or not self.enabled() or current_session is None or current_session == self.backed_session:
      self._hud_up_since = None
      return False
    if not await self._hud_answers():
      self._hud_up_since = None
      return False
    if self._hud_up_since is None:
      self._hud_up_since = now
    if now - self._hud_up_since < HUD_UP_BEFORE_RENEGOTIATE_S or now - self._last_renegotiate < RENEGOTIATE_EVERY_S:
      return False
    self._last_renegotiate = now
    return True

  async def close(self) -> None:
    await self.close_control()
    if self._session is not None and not self._session.closed:
      await self._session.close()
