"""StarPilot's TMAP receiver with the HUD relay, end to end on local ports (needs aiohttp; skipped without it).

A fake navigation app talks to StarPilot's carrot_navi_ws; the HUD's side is carrotpilot's own CarrotNaviReceiver.
Checks that StarPilot keeps its own outputs either way, and that the HUD gets the session and a copy when it is up.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(REPO))

try:
  import aiohttp
  from aiohttp import web
except ImportError:
  aiohttp = None

APP_PORT, HUD_PORT = 17714, 17715


def _modules():
  from openpilot.selfdrive.carrot import carrot_navi
  from openpilot.selfdrive.carrot import navi_hud_relay
  from openpilot.starpilot.navigation import carrot_navi_ws
  return carrot_navi, navi_hud_relay, carrot_navi_ws


def _query(carrot_navi, catalog=None):
  catalog = carrot_navi.CATALOG if catalog is None else catalog
  return {"type": "requirements_query", "protocol_version": 2, "catalog_revision": carrot_navi.CATALOG_REVISION,
          "streams": [{"kind": kind, "name": name, "schema_version": 1} for kind, name in catalog]}


def _stream(manifest, key):
  return next(s for s in manifest["streams"] if f"{s['kind']}:{s['name']}" == key)


async def _until(check, timeout=3.0):
  end = time.monotonic() + timeout
  while time.monotonic() < end:
    if check():
      return True
    await asyncio.sleep(0.05)
  return check()


class Rig:
  def __init__(self, hud_on=True, hud_up=True):
    self.carrot_navi, self.relay_mod, self.ws_mod = _modules()
    self.tmp = tempfile.mkdtemp()
    self.ws_mod.SIGNAL_FILE = os.path.join(self.tmp, "signal.json")  # never the live /dev/shm file
    self.state_file = os.path.join(self.tmp, "state.json")
    self.hud_on, self.hud_up = hud_on, hud_up
    self.receiver = None
    self.hud_runner = None

  async def start_hud(self):
    self.receiver = self.carrot_navi.CarrotNaviReceiver(port=HUD_PORT)
    self.hud_runner = web.AppRunner(self.carrot_navi.create_app(self.receiver), access_log=None)
    await self.hud_runner.setup()
    await web.TCPSite(self.hud_runner, "127.0.0.1", HUD_PORT).start()

  async def __aenter__(self):
    if self.hud_up:
      await self.start_hud()
    self.relay = self.relay_mod.HudNaviRelay(port=HUD_PORT, enabled=lambda: self.hud_on)
    self.server = self.ws_mod.CarrotNaviServer(port=APP_PORT, state_file=self.state_file, discovery=False,
                                               relay=self.relay)
    await self.server.start()
    self.client = aiohttp.ClientSession()
    return self

  async def __aexit__(self, *exc):
    await self.client.close()
    await self.server.stop()
    if self.hud_runner is not None:
      await self.hud_runner.cleanup()

  async def negotiate(self, catalog=None):
    control = await self.client.ws_connect(f"http://127.0.0.1:{APP_PORT}/api/navi/ws/v2/control/test", compress=0)
    await control.send_str(json.dumps(_query(self.carrot_navi, catalog)))
    msg = await asyncio.wait_for(control.receive(), timeout=5.0)
    manifest = json.loads(msg.data)
    await control.send_str(json.dumps({"type": "manifest_applied", "protocol_version": 2,
                                       "session_id": manifest["session_id"], "revision": manifest["revision"]}))
    return control, manifest

  async def send_json(self, manifest, name, sequence=1):
    stream = _stream(manifest, f"json:{name}")
    ws = await self.client.ws_connect(
      f"http://127.0.0.1:{APP_PORT}/api/navi/ws/v2/json/{manifest['session_id']}/{name}", compress=0)
    await ws.send_str(json.dumps({
      "type": "item_update", "protocol_version": 2, "session_id": manifest["session_id"], "kind": "json",
      "name": name, "schema_version": 1, "stream_handle": stream["stream_handle"],
      "manifest_revision": manifest["revision"], "sequence": sequence, "source_timestamp_ms": 1,
      "sent_at_ms": 1, "present": False, "value": None, "reason": "source_absent"}))
    return ws

  async def send_map_frame(self, manifest, sequence=1):
    stream = _stream(manifest, "render:map_main")
    payload = b"\x00\x00\x00\x01\x67\x42\x00\x1f"
    packet = self.carrot_navi.BINARY_HEADER.pack(
      b"CNV2", 2, 2, 3, 0, stream["stream_handle"], manifest["revision"], sequence, 1, len(payload), 960, 540) + payload
    ws = await self.client.ws_connect(
      f"http://127.0.0.1:{APP_PORT}/api/navi/ws/v2/render/{manifest['session_id']}/map_main", compress=0)
    await ws.send_bytes(packet)
    return ws


async def _open_every_stream(rig, manifest):
  """What the app does after a manifest: one socket per enabled item. Raises if the server refuses any."""
  sockets = []
  for s in manifest["streams"]:
    if s["enabled"]:
      sockets.append(await rig.client.ws_connect(
        f"http://127.0.0.1:{APP_PORT}/api/navi/ws/v2/{s['kind']}/{manifest['session_id']}/{s['name']}", compress=0))
  return sockets


def _run(coro):
  if aiohttp is None:
    print("skipped: no aiohttp")
    return
  asyncio.run(coro())


def test_hud_up_gets_the_session_and_a_copy():
  async def body():
    async with Rig() as rig:
      control, manifest = await rig.negotiate()
      assert _stream(manifest, "render:map_main")["enabled"]  # the HUD receiver's manifest, map video on
      assert all(s["enabled"] for s in manifest["streams"] if s["kind"] == "json")  # StarPilot's inputs stay on
      assert rig.relay.backed_session == manifest["session_id"] == rig.server.session_id
      sockets = [await rig.send_json(manifest, "guidance_current"), await rig.send_map_frame(manifest)]
      assert await _until(lambda: "render:map_main" in rig.receiver.dashboard_snapshot()["records"])
      assert await _until(lambda: "json:guidance_current" in rig.receiver.dashboard_snapshot()["records"])
      assert await _until(lambda: os.path.exists(rig.state_file))  # StarPilot's own card file, as before
      for ws in (*sockets, control):
        await ws.close()
  _run(body)


def test_every_stream_of_the_hud_manifest_is_accepted():
  async def body():
    async with Rig() as rig:
      control, manifest = await rig.negotiate()
      enabled = sum(1 for s in manifest["streams"] if s["enabled"])
      assert enabled >= 27  # 13 JSON, 13 images, the map
      sockets = await _open_every_stream(rig, manifest)  # the phone stopped at the 16th socket before
      assert len(sockets) == enabled
      assert rig.server.sockets == enabled + 1
      render = next(ws for s, ws in zip([s for s in manifest["streams"] if s["enabled"]], sockets)
                    if s["kind"] == "render")
      stream = _stream(manifest, "render:map_main")
      payload = b"\x00\x00\x00\x01\x67\x42\x00\x1f"
      await render.send_bytes(rig.carrot_navi.BINARY_HEADER.pack(
        b"CNV2", 2, 2, 3, 0, stream["stream_handle"], manifest["revision"], 1, 1, len(payload), 960, 540) + payload)
      assert await _until(lambda: "render:map_main" in rig.receiver.dashboard_snapshot()["records"])
      for ws in (*sockets, control):
        await ws.close()
  _run(body)


def test_hud_off_keeps_starpilots_own_manifest():
  async def body():
    async with Rig(hud_on=False) as rig:
      control, manifest = await rig.negotiate()
      assert not _stream(manifest, "render:map_main")["enabled"]
      assert rig.relay.backed_session is None
      assert rig.receiver.health()["session_id"] in (None, "")  # the HUD's receiver was never asked
      ws = await rig.send_json(manifest, "guidance_current")
      assert await _until(lambda: os.path.exists(rig.state_file))
      await ws.close()
      await control.close()
  _run(body)


def test_hud_down_falls_back_quickly():
  async def body():
    async with Rig(hud_up=False) as rig:
      started = time.monotonic()
      control, manifest = await rig.negotiate()
      assert time.monotonic() - started < 1.5
      assert not _stream(manifest, "render:map_main")["enabled"]
      assert rig.relay.backed_session is None
      ws = await rig.send_json(manifest, "guidance_current")
      assert await _until(lambda: os.path.exists(rig.state_file))
      await ws.close()
      await control.close()
  _run(body)


def test_hud_refusing_the_catalog_falls_back_and_stops_asking():
  async def body():
    async with Rig() as rig:
      catalog = [item for item in rig.carrot_navi.CATALOG if item != ("image", "lane_top")]  # not carrot's 28
      control, manifest = await rig.negotiate(catalog)
      assert not any(s["enabled"] for s in manifest["streams"] if s["kind"] != "json")
      assert rig.relay.backed_session is None
      rig.relay_mod.HUD_UP_BEFORE_RENEGOTIATE_S = 0.0
      assert not await rig.relay.wants_renegotiation(rig.server.session_id)
      await control.close()
  _run(body)


def test_hud_started_late_is_brought_into_the_session():
  async def body():
    async with Rig(hud_up=False) as rig:
      control, manifest = await rig.negotiate()
      assert rig.relay.backed_session is None
      await rig.start_hud()
      rig.relay_mod.HUD_UP_BEFORE_RENEGOTIATE_S = 0.0
      await rig.server._relay_check()  # what the refresh loop does every RELAY_CHECK_S
      msg = await asyncio.wait_for(control.receive(), timeout=3.0)
      assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING)
      control, manifest = await rig.negotiate()  # the app reconnects and asks again
      assert _stream(manifest, "render:map_main")["enabled"]
      assert rig.relay.backed_session == manifest["session_id"]
      assert not await rig.relay.wants_renegotiation(rig.server.session_id)  # in the session now: no more asking
      await control.close()
  _run(body)


if __name__ == "__main__":
  failed = 0
  for name, fn in list(globals().items()):
    if name.startswith("test_") and callable(fn):
      try:
        fn()
        print(f"PASS {name}")
      except Exception as exc:
        failed += 1
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
  sys.exit(1 if failed else 0)
