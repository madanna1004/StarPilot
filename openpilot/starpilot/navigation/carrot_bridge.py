"""Turn-by-turn guidance from the CarrotPilot phone app (CarrotMan protocol), for display only.

Protocol, as implemented by ajouatom/openpilot (branch carrot-wip, MIT license) in
selfdrive/carrot/carrot_man.py and carrot_serv.py:
- the device announces itself with a JSON broadcast on UDP 7705 ({"Carrot2": version, "ip": ..., "port": 7706, ...});
- the app sends JSON packets to UDP 7706. Guidance rides in the packets that carry nRoadLimitSpeed:
  nTBTTurnType, nTBTDist, szTBTMainText, szNearDirName, szFarDirName, nTBTTurnTypeNext, nTBTDistNext,
  nGoPosDist, nGoPosTime, szPosRoadName.

Display only: nothing here changes how the car drives. Commands (carrotCmd), time sync (epochTime) and
every other field are ignored; nothing received is ever executed.
Output: STATE_FILE, replaced atomically, with a CLOCK_MONOTONIC timestamp. The UI ignores it after 3 s.
"""
import json
import math
import os
import select
import signal
import socket
import time

BROADCAST_PORT = 7705
RECEIVE_PORT = 7706
NAVI_HTTP_PORT = 7713  # announced like CarrotPilot does; no server runs on it here
STATE_FILE = "/dev/shm/carrot_navi.json"
BROADCAST_INTERVAL_S = 1.0
REMOTE_TIMEOUT_S = 10.0
MAX_PACKET = 4096
MAX_TEXT = 60
MAX_DISTANCE_M = 2_000_000
MAX_SECONDS = 7 * 24 * 3600

# CarrotMan nTBTTurnType -> (StarPilot maneuver type, modifier). Codes and meanings from CarrotPilot's
# turn_type_mapping (carrot_serv.py, _update_tbt); names follow StarPilot's navigation artwork.
TURN_TYPES = {
  12: ("turn", "left"), 16: ("turn", "sharp left"), 13: ("turn", "right"), 19: ("turn", "sharp right"),
  102: ("off ramp", "slight left"), 105: ("off ramp", "slight left"), 112: ("off ramp", "slight left"),
  115: ("off ramp", "slight left"),
  101: ("off ramp", "slight right"), 104: ("off ramp", "slight right"), 111: ("off ramp", "slight right"),
  114: ("off ramp", "slight right"),
  7: ("fork", "left"), 44: ("fork", "left"), 17: ("fork", "left"), 75: ("fork", "left"), 76: ("fork", "left"),
  118: ("fork", "left"),
  6: ("fork", "right"), 43: ("fork", "right"), 73: ("fork", "right"), 74: ("fork", "right"), 123: ("fork", "right"),
  124: ("fork", "right"), 117: ("fork", "right"),
  131: ("rotary", "slight right"), 132: ("rotary", "slight right"), 140: ("rotary", "slight left"),
  141: ("rotary", "slight left"), 133: ("rotary", "right"), 134: ("rotary", "sharp right"),
  135: ("rotary", "sharp right"), 136: ("rotary", "sharp left"), 137: ("rotary", "sharp left"),
  138: ("rotary", "sharp left"), 139: ("rotary", "left"), 142: ("rotary", "straight"),
  14: ("turn", "uturn"),
  201: ("arrive", "straight"),
  51: ("notification", "straight"), 52: ("notification", "straight"), 53: ("notification", "straight"),
  54: ("notification", "straight"), 55: ("notification", "straight"),
  153: ("tollgate", "straight"), 154: ("tollgate", "straight"), 249: ("tollgate", "straight"),
}


def _int(value, default: int, low: int, high: int) -> int:
  try:
    number = float(value)
  except (TypeError, ValueError):
    return default
  if not math.isfinite(number):
    return default
  return int(min(max(number, low), high))


def _text(value) -> str:
  if value is None:
    return ""
  text = " ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())
  return "" if text.lower() == "null" else text[:MAX_TEXT]


def parse_guidance(packet) -> dict | None:
  """The guidance carried by one app packet, or None when the packet carries none.

  Returns a dict even when no maneuver is active (turn_type -1), so a finished or cancelled route clears
  the display. Values are clamped; nothing else in the packet is read.
  """
  if not isinstance(packet, dict) or "nRoadLimitSpeed" not in packet:
    return None
  turn = _int(packet.get("nTBTTurnType"), -1, -1, 10_000)
  dist = _int(packet.get("nTBTDist"), 0, 0, MAX_DISTANCE_M)
  next_turn = _int(packet.get("nTBTTurnTypeNext"), -1, -1, 10_000)
  next_dist = _int(packet.get("nTBTDistNext"), 0, 0, MAX_DISTANCE_M)
  kind, modifier = TURN_TYPES.get(turn, ("", ""))
  next_kind, next_modifier = TURN_TYPES.get(next_turn, ("", ""))
  return {
    "turn_type": turn if kind else -1,
    "maneuver": kind, "modifier": modifier, "distance_m": dist,
    "text": _text(packet.get("szTBTMainText")),
    "near": _text(packet.get("szNearDirName")), "far": _text(packet.get("szFarDirName")),
    "next_maneuver": next_kind, "next_modifier": next_modifier,
    # CarrotPilot counts the next maneuver from the current one; store it from the car.
    "next_distance_m": dist + next_dist if next_kind and next_dist > 0 else 0,
    "goal_distance_m": _int(packet.get("nGoPosDist"), 0, 0, MAX_DISTANCE_M),
    "goal_seconds": _int(packet.get("nGoPosTime"), 0, 0, MAX_SECONDS),
    "road": _text(packet.get("szPosRoadName")),
  }


def write_state(guidance: dict, now: float, path: str = STATE_FILE) -> None:
  tmp = f"{path}.{os.getpid()}.tmp"
  with open(tmp, "w", encoding="utf-8") as f:
    json.dump({**guidance, "mono": now}, f, ensure_ascii=False)
  os.replace(tmp, path)


def local_addresses() -> tuple[str | None, str]:
  """(device IP, broadcast address) of the interface that routes to the LAN, best effort."""
  ip = None
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
      s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it only picks the route
      ip = s.getsockname()[0]
  except OSError:
    pass
  broadcast = "255.255.255.255"
  if ip:
    try:
      import psutil
      for addrs in psutil.net_if_addrs().values():
        for a in addrs:
          if a.family == socket.AF_INET and a.address == ip and a.broadcast:
            broadcast = a.broadcast
    except Exception:
      pass
  return ip, broadcast


def announcement(ip: str | None, onroad: bool, v_ego_kph: int, tbt_dist: int, version: str) -> bytes:
  """The device announcement CarrotPilot broadcasts, with neutral values for what this bridge does not do."""
  return json.dumps({
    "Carrot2": version, "IsOnroad": onroad, "CarrotRouteActive": False, "ip": ip or "", "port": RECEIVE_PORT,
    "navi_debug": 0, "navi_http_port": NAVI_HTTP_PORT, "log_carrot": "", "v_cruise_kph": 0, "carcruiseSpeed": 0,
    "v_ego_kph": v_ego_kph, "tbt_dist": tbt_dist, "sdi_dist": 0, "active": False, "xState": 0, "trafficState": 0,
  }).encode()


class Bridge:
  def __init__(self, receive_port=RECEIVE_PORT, broadcast_port=BROADCAST_PORT, state_file=STATE_FILE, sm=None,
               version="StarPilot"):
    self.state_file = state_file
    self.broadcast_port = broadcast_port
    self.sm = sm
    self.version = version
    self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self.rx.bind(("0.0.0.0", receive_port))
    self.tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    self.remote = None
    self.last_rx = 0.0
    self.next_announce = 0.0
    self.tbt_dist = 0
    self.packets = 0

  def poll(self, timeout: float = 0.2) -> bool:
    """Handle at most one packet. True when guidance was written."""
    ready = select.select([self.rx], [], [], timeout)[0]
    if not ready:
      return False
    data, addr = self.rx.recvfrom(MAX_PACKET)
    now = time.monotonic()
    self.remote, self.last_rx = addr[0], now
    self.packets += 1
    try:
      packet = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
      return False
    guidance = parse_guidance(packet)
    if guidance is None:
      return False
    self.tbt_dist = guidance["distance_m"] if guidance["turn_type"] >= 0 else 0
    write_state(guidance, now, self.state_file)
    return True

  def announce(self) -> None:
    now = time.monotonic()
    if now < self.next_announce:
      return
    self.next_announce = now + BROADCAST_INTERVAL_S
    if self.remote is not None and now - self.last_rx > REMOTE_TIMEOUT_S:
      self.remote = None
    v_ego, onroad = 0, False
    if self.sm is not None:
      try:
        self.sm.update(0)
        onroad = bool(self.sm.alive["carState"])
        v_ego = int(max(float(self.sm["carState"].vEgo), 0.0) * 3.6 + 0.5)
      except Exception:
        pass
    ip, broadcast = local_addresses()
    target = self.remote or broadcast
    try:
      self.tx.sendto(announcement(ip, onroad, v_ego, self.tbt_dist, self.version), (target, self.broadcast_port))
    except OSError:
      pass

  def close(self) -> None:
    for s in (self.rx, self.tx):
      try:
        s.close()
      except OSError:
        pass
    try:
      os.remove(self.state_file)
    except OSError:
      pass


def main() -> None:
  from openpilot.common.swaglog import cloudlog
  try:
    from openpilot.cereal import messaging
    sm = messaging.SubMaster(["carState"])
  except Exception:
    sm = None
  version = "StarPilot"
  try:
    from openpilot.common.params import Params
    raw = Params().get("Version")
    if raw:
      version = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
  except Exception:
    pass
  stop = []
  signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
  bridge = Bridge(sm=sm, version=version)
  cloudlog.info(f"carrot_bridge: listening on UDP {RECEIVE_PORT}, announcing on {BROADCAST_PORT}")
  seen = False
  try:
    while not stop:
      try:
        bridge.announce()
        bridge.poll(0.2)
        if bridge.packets and not seen:
          seen = True
          cloudlog.info(f"carrot_bridge: first packet from {bridge.remote}")
      except Exception:
        cloudlog.exception("carrot_bridge: loop error")
        time.sleep(1.0)
  finally:
    bridge.close()


if __name__ == "__main__":
  main()
