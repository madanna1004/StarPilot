"""The driving picture for a phone app (CommaBev) on the comma's Wi-Fi. Display only.

The app opens ws://<comma>:7000/ws/compact_state?services=... and draws the road, the lanes, the car ahead and the
speed itself. Message format: CarrotPilot's compact state (ajouatom/openpilot, branch carrot-wip, MIT license,
openpilot/selfdrive/carrot/realtime/compact_state.py). Fields that this version does not have are sent as zero.

- One way: whatever the app sends is dropped unread, and nothing here is read by the driving code.
- No position: no coordinates, no road or place names. Everyone on the same Wi-Fi can open this address.
- Nothing is read or converted while no app is connected.
- The message sockets open once, at the start of the drive: a reader's place is never given back, and the reader that
  finds all 64 places taken throws out every other one, the driving code's too. So never open them per connection.
- When the Wi-Fi is slow, old pictures are dropped and the newest one is sent.
- The driving code does not need this process (ANCILLARY_PROCESSES). Off: create /data/starpilot_bev_link/disabled.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import math
import os
import re
import signal
import socket
import struct
import threading
import time

import numpy as np
from aiohttp import web

PORT = 7000
MAX_PHONES = 2
SEND_TIMEOUT_S = 2.0
NAVI_STATE_FILE = "/dev/shm/carrot_navi.json"
NAVI_MAX_AGE_S = 3.0
SERVICE_ID = {"carState": 1, "controlsState": 2, "carrotMan": 5, "selfdriveState": 6, "modelV2": 9, "radarState": 13}
# modelV2 sets the pace (20/s); these change slowly
MIN_INTERVAL_S = {"selfdriveState": 0.2, "carrotMan": 0.2}

GEARS = {name: i for i, name in enumerate(("unknown", "park", "drive", "neutral", "reverse", "sport", "low", "brake", "eco", "manumatic"))}
PERSONALITIES = {name: i for i, name in enumerate(("aggressive", "standard", "relaxed", "moreRelaxed"))}
ALERT_STATUS = {name: i for i, name in enumerate(("normal", "userPrompt", "critical"))}
ALERT_SIZE = {name: i for i, name in enumerate(("none", "small", "mid", "full"))}

CAR_STATE = struct.Struct("<5fB3hf3B2h3B6f2B")
CONTROLS_STATE = struct.Struct("<BfB5f")
LEAD = struct.Struct("<10f2B2fBi2f")
NO_LEAD = LEAD.pack(*[0] * 15, -1, 0, 0)


def _num(value) -> float:
  value = float(value)
  return value if math.isfinite(value) else 0.0


def _text(value: str) -> bytes:
  raw = value.encode("utf-8", errors="replace")[:0xffff]
  return struct.pack("<H", len(raw)) + raw


def _floats(values) -> bytes:
  data = [_num(value) for value in values]
  return struct.pack(f"<H{len(data)}f", len(data), *data)


RANGES = {"<u2": (0.0, 65535.0), "<i2": (-32768.0, 32767.0)}


def _scaled(lists, scale: float, dtype: str) -> list[bytes]:
  """Lists of meters as whole numbers ('<u2', '<i2'), cut at the ends of their range. All lists in one numpy pass."""
  values, ends = [], []
  for reader in lists:
    values += reader
    ends.append(len(values))
  data = np.array(values, dtype=np.float64)
  if not math.isfinite(np.add.reduce(data)):
    data[~np.isfinite(data)] = 0.0
  data *= scale
  np.rint(data, out=data)
  low, high = RANGES[dtype]
  raw = np.minimum(np.maximum(data, low, out=data), high, out=data).astype(dtype).tobytes()
  return [struct.pack("<H", end - start) + raw[2 * start:2 * end] for start, end in zip([0, *ends], ends, strict=False)]


def car_state(cs) -> bytes:
  return CAR_STATE.pack(_num(cs.vEgo), _num(cs.aEgo), _num(cs.vEgoCluster), _num(cs.vCruiseCluster), _num(cs.steeringAngleDeg),
                        cs.brakeHoldActive, 0, 0, 0, 0.0, cs.brakePressed or cs.regenBraking, cs.leftBlindspot, cs.rightBlindspot, 0, 0,
                        GEARS.get(str(cs.gearShifter), 0), cs.leftBlinker, cs.rightBlinker, _num(cs.fuelGauge), 0.0,
                        0.0, 0.0, 0.0, 0.0, False, False)


def controls_state(cs) -> bytes:
  lateral = (0.0, 0.0, 0.0)
  if cs.lateralControlState.which() == "torqueState":
    torque = cs.lateralControlState.torqueState
    lateral = (_num(torque.actualLateralAccel), _num(torque.desiredLateralAccel), _num(torque.output))
  return CONTROLS_STATE.pack(cs.deprecated.enabled, _num(cs.deprecated.vCruiseCluster), False, _num(cs.curvature), _num(cs.desiredCurvature),
                             *lateral)


def selfdrive_state(ss) -> bytes:
  return bytes((ss.enabled, PERSONALITIES.get(str(ss.personality), 1), ALERT_STATUS.get(str(ss.alertStatus), 0),
                ALERT_SIZE.get(str(ss.alertSize), 0))) + _text(ss.alertType) + _text(ss.alertText1) + _text(ss.alertText2)


def model(m) -> bytes:
  lanes, edges, leads = list(m.laneLines), list(m.roadEdges), list(m.leadsV3)
  lines = [m.position, *lanes, *edges]
  x = _scaled([line.x for line in lines] + [lead.x for lead in leads], 100.0, "<u2")
  yz = _scaled([axis for line in lines for axis in (line.y, line.z)], 1000.0, "<i2")
  points = [x[i] + yz[2 * i] + yz[2 * i + 1] for i in range(len(lines))]
  out = [struct.pack("<II", m.frameId, m.frameIdExtra), points[0], *_scaled([m.velocity.x], 100.0, "<i2"),
         bytes((len(lanes),)), *points[1:1 + len(lanes)], _floats(m.laneLineProbs),
         bytes((len(edges),)), *points[1 + len(lanes):], _floats(m.roadEdgeStds), bytes((len(leads),))]
  for lead, lead_x in zip(leads, x[len(lines):], strict=True):
    side, speed = lead.y, lead.v  # only their first values
    out += [struct.pack("<f", _num(lead.prob)), lead_x, _floats([side[0]] if len(side) else ()), _floats([speed[0]] if len(speed) else ())]
  out += [_floats(m.laneLineStds), struct.pack("<iff", min(m.frameAge, 0x7fffffff), _num(m.frameDropPerc),  # codespell:ignore iff
                                             _num(m.modelExecutionTime))]
  return b"".join(out)


def _lead(lead) -> bytes:
  if not lead.present:
    return NO_LEAD
  accel = _num(lead.aLeadK)
  return LEAD.pack(_num(lead.dRel), _num(lead.yRel), _num(lead.vRel), 0.0, _num(lead.vLead), accel, 0.0, 0.0, _num(lead.vLeadK), accel,
                   False, True, _num(lead.aLeadTau), _num(lead.modelProb), lead.radar, lead.radarTrackId, 0.0, 0.0)


def radar_state(rs) -> bytes:
  # The Bolt has no radar: no cars beside us (two empty leads) and six empty lists.
  return _lead(rs.leadOne) + _lead(rs.leadTwo) + NO_LEAD * 2 + bytes(6)


# maneuver from the navigation card's state -> (CarrotPilot's turn number, text); left and right where it matters
TURN_SIDES = {"turn": ((1, "좌회전"), (2, "우회전")), "off ramp": ((3, "왼쪽 출구"), (4, "오른쪽 출구")), "fork": ((3, "왼쪽 방향"), (4, "오른쪽 방향"))}
TURN_PLAIN = {"rotary": (5, "회전교차로"), "tollgate": (6, "요금소"), "arrive": (8, "목적지")}


def turn_of(kind: str, modifier: str) -> tuple[int, str]:
  if modifier == "uturn":
    return 7, "유턴"
  if kind in TURN_SIDES:
    return TURN_SIDES[kind]["right" in modifier]
  return TURN_PLAIN.get(kind, (-1, ""))


def navigation(state: dict | None) -> bytes:
  """The next turn, the limit, the next camera and the way left. Never coordinates, road names or place names.
  Neutral values as CarrotPilot sends them: count-downs 100 s, wished speed 250 km/h (no limit)."""
  state = state or {}

  def number(key):
    value = state.get(key)
    return min(max(int(value), 0), 2_000_000) if isinstance(value, (int, float)) and math.isfinite(value) else 0

  speed = state.get("speed")
  speed = speed if isinstance(speed, dict) else {}
  state = {**state, **{key: value for key, value in speed.items() if key.startswith(("cam_", "road_limit"))}}
  turn, text = turn_of(str(state.get("maneuver") or ""), str(state.get("modifier") or ""))
  camera = number("cam_limit_kph") > 0 and number("cam_distance_m") > 0
  distance = number("distance_m") if turn > 0 else 0
  return b"".join((
    struct.pack("<9i", 2 if camera else 1 if state else 0, number("road_limit_kph"), number("cam_type") if camera else -1,
                number("cam_limit_kph") if camera else 0, number("cam_distance_m") if camera else 0, 100, turn, distance, 100),
    _text(""), _text(""), _text(text), struct.pack("<i4f3i", 250, 0.0, 0.0, 0.0, 0.0, 0, number("goal_distance_m"), number("goal_seconds")),
    _text(""), _text(""), _text(""), struct.pack("<Bi2Bf3Bi", 0, 0, 0, 0, 0.0, 0, 0, 0, 0)))


def read_navigation(path: str = NAVI_STATE_FILE, now: float | None = None) -> dict | None:
  try:
    with open(path, encoding="utf-8") as f:
      state = json.load(f)
    age = (time.monotonic() if now is None else now) - state["mono"]
    return state if 0 <= age <= NAVI_MAX_AGE_S else None
  except (OSError, ValueError, KeyError, TypeError):
    return None


ENCODERS = {"carState": car_state, "controlsState": controls_state, "selfdriveState": selfdrive_state, "modelV2": model, "radarState": radar_state}


def frame(service: str, body: bytes, sequence: int) -> bytes:
  return struct.pack("<4sBBH", b"CVS1", SERVICE_ID[service], 0, sequence & 0xffff) + body


def batch(frames) -> bytes:
  frames = list(frames)
  return b"".join((struct.pack("<4sH", b"CVB1", len(frames)), *(part for f in frames for part in (struct.pack("<I", len(f)), f))))


class CerealSource:
  """The newest message of each service. Waits for the next model picture, so it wakes 20 times a second."""

  def __init__(self):
    from openpilot.cereal import log, messaging
    self.event = log.Event
    self.pace = messaging.sub_sock("modelV2", conflate=True, timeout=100)
    self.others = {name: messaging.sub_sock(name, conflate=True) for name in ENCODERS if name != "modelV2"}

  def read(self, due) -> dict[str, bytes]:
    raw = {"modelV2": self.pace.receive()}
    raw.update({name: sock.receive(non_blocking=True) for name, sock in self.others.items() if due(name)})
    out = {}
    for name, data in raw.items():
      if data is not None:
        with self.event.from_bytes(data, traversal_limit_in_words=2 ** 62) as event:
          out[name] = ENCODERS[name](getattr(event, name))
    if due("carrotMan"):
      out["carrotMan"] = navigation(read_navigation())
    return out


class Phone:
  def __init__(self, ws, transport, address: str, services: frozenset):
    self.ws, self.transport, self.address, self.services = ws, transport, address, services
    self.waiting: dict[str, bytes] = {}  # the newest frame of each service
    self.wake = asyncio.Event()
    self.sent = 0

  def drop(self) -> None:
    if self.transport is not None:
      self.transport.abort()  # not a polite close: that would wait for a phone that is gone


def wifi_address(interface: str = "wlan0") -> str | None:
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
      return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", interface.encode()))[20:24])  # SIOCGIFADDR
  except OSError:
    return None


class BevLink:
  def __init__(self, port: int = PORT, source=CerealSource, own_address=wifi_address, log=None):
    self.port, self.source, self.own_address = port, source, own_address
    self.log = log or (lambda level, text: None)
    self.phones: dict[web.WebSocketResponse, Phone] = {}
    self.wanted = threading.Event()  # set while an app is connected
    self.quit = threading.Event()
    self.reader: threading.Thread | None = None
    self.failed: set[str] = set()
    self.runner: web.AppRunner | None = None

  # --- reading and converting, in one thread that lives as long as the process ---
  def _report(self, e: Exception) -> None:
    kind = f"{type(e).__name__}: {e}"[:200]
    if kind not in self.failed and len(self.failed) < 20:
      self.failed.add(kind)
      self.log("error", f"bev_link: {kind}")

  def _read_loop(self, loop) -> None:
    sequence, last = dict.fromkeys(SERVICE_ID, 0), {}

    def due(name: str) -> bool:
      return time.monotonic() - last.get(name, -1e9) >= MIN_INTERVAL_S.get(name, 0.0)

    try:
      source = self.source()
    except Exception as e:  # not tried again, see the note on places at the top
      self._report(e)
      return
    while True:
      self.wanted.wait()
      if self.quit.is_set():
        return
      try:
        frames = {}
        for name, body in source.read(due).items():
          sequence[name] += 1
          last[name] = time.monotonic()
          frames[name] = frame(name, body, sequence[name])
        if frames and not self.quit.is_set():
          loop.call_soon_threadsafe(self._offer, frames)
      except Exception as e:
        self._report(e)
        self.quit.wait(1.0)

  def _offer(self, frames: dict[str, bytes]) -> None:
    for phone in self.phones.values():
      phone.waiting.update({name: f for name, f in frames.items() if name in phone.services})
      phone.wake.set()

  def _leave(self, phone: Phone) -> None:
    if self.phones.get(phone.ws) is phone:
      del self.phones[phone.ws]
    if not self.phones and not self.quit.is_set():
      self.wanted.clear()

  # --- the app's connection ---
  async def _send_loop(self, phone: Phone) -> None:
    try:
      while True:
        await phone.wake.wait()
        phone.wake.clear()
        frames, phone.waiting = phone.waiting, {}
        if frames:
          await asyncio.wait_for(phone.ws.send_bytes(batch(frames.values())), SEND_TIMEOUT_S)
          phone.sent += 1
    except (TimeoutError, OSError, RuntimeError):
      phone.drop()  # a dead Wi-Fi link: the app opens a new connection by itself

  async def compact_state(self, request: web.Request) -> web.StreamResponse:
    transport = request.transport
    local = transport.get_extra_info("sockname") if transport is not None else None
    if "Origin" in request.headers or not local or local[0] != self.own_address():  # web pages, and any way in but the Wi-Fi
      raise web.HTTPForbidden()
    names = [name for name in request.query.get("services", "").split(",")[:40] if re.fullmatch(r"[A-Za-z0-9]{1,40}", name)]
    asked = list(dict.fromkeys(names))
    services = frozenset(asked) & SERVICE_ID.keys()
    if not services:
      raise web.HTTPBadRequest()
    address = request.remote or ""
    for old in [phone for phone in self.phones.values() if phone.address == address]:
      old.drop()  # the same phone again: its old link is dead
      self._leave(old)
    if len(self.phones) >= MAX_PHONES:
      raise web.HTTPServiceUnavailable()
    # a slow link must not collect seconds of old pictures on the way out
    transport.set_write_buffer_limits(high=0)
    sock = transport.get_extra_info("socket")
    if sock is not None:
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
    ws = web.WebSocketResponse(heartbeat=20, compress=False, max_msg_size=4096, writer_limit=1024)
    phone = Phone(ws, transport, address, services)
    self.phones[ws] = phone
    sender = None
    try:
      await ws.prepare(request)
      await ws.send_str(json.dumps({"mode": "carrot-state-v1", "services": asked}, separators=(",", ":")))
      self.log("info", f"bev_link: app connected, {len(services)} of {len(asked)} items")
      since, cpu = time.monotonic(), time.process_time()
      self.wanted.set()
      sender = asyncio.create_task(self._send_loop(phone))
      async for _ in ws:
        pass  # nothing the app says is used
      seconds = max(time.monotonic() - since, 0.001)
      self.log("info", f"bev_link: app left after {seconds:.0f} s, {phone.sent / seconds:.1f} pictures/s, " +
                       f"{(time.process_time() - cpu) / seconds:.1%} of a core")
    finally:
      if sender is not None:
        sender.cancel()
      self._leave(phone)
    return ws

  async def start(self) -> None:
    if self.reader is None:
      self.reader = threading.Thread(target=self._read_loop, args=(asyncio.get_running_loop(),), daemon=True)
      self.reader.start()
    app = web.Application(client_max_size=4096)
    app.router.add_get("/ws/compact_state", self.compact_state)
    self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=1.0)
    await self.runner.setup()
    await web.TCPSite(self.runner, "0.0.0.0", self.port, reuse_address=True).start()

  async def close(self) -> None:
    """Give the port back. The reading thread stays, for a new start()."""
    for phone in list(self.phones.values()):
      phone.drop()
    if self.runner is not None:
      await self.runner.cleanup()
      self.runner = None

  async def stop(self) -> None:
    self.quit.set()
    self.wanted.set()  # lets the waiting thread see quit
    await self.close()
    if self.reader is not None:  # Python crashes on its way out while a thread is still inside a message socket
      await asyncio.to_thread(self.reader.join, 2.0)


async def _main() -> None:
  from openpilot.common.swaglog import cloudlog
  stop = asyncio.Event()
  for sig in (signal.SIGTERM, signal.SIGINT):
    asyncio.get_running_loop().add_signal_handler(sig, stop.set)
  link = BevLink(log=lambda level, text: getattr(cloudlog, level)(text))
  while not stop.is_set():
    try:
      await link.start()
      cloudlog.info(f"bev_link: listening on TCP {PORT}")
      await stop.wait()
    except OSError as e:  # the port is taken: try again later instead of ending
      cloudlog.warning(f"bev_link: {e.strerror}")
      await link.close()
      try:
        await asyncio.wait_for(stop.wait(), 10)
      except TimeoutError:
        pass
  await link.stop()


def main() -> None:
  try:
    os.nice(10)
    os.sched_setaffinity(0, {0, 1, 2})  # the small cores without driving work
  except OSError:
    pass
  asyncio.run(_main())


if __name__ == "__main__":
  main()
