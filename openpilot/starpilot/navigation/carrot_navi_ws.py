"""Turn-by-turn guidance from Carrot's patched navigation apps (WebSocket v2, e.g. "CarrotNM" Naver Map), display only.

Protocol: ajouatom/openpilot (carrot-wip, MIT) selfdrive/carrot/carrot_navi_api.md and carrot_navi.py.
- Discovery: this device broadcasts {"ip": <device ip>, "navi_debug": 0} on UDP 7705 every second.
- The app connects to ws://<ip>:7714/api/navi/ws/v2/control/<app_version>, sends requirements_query listing its catalog;
  we answer with a subscription_manifest that echoes that catalog and enables only a few JSON items.
- The app then opens ws://<ip>:7714/api/navi/ws/v2/json/<session>/<name> per enabled item and sends item_update frames.

Display only: nothing here changes how the car drives. Only JSON items are enabled (the app requires all of them;
only guidance/route/status/vehicle/speed are kept); image and map-video streams stay disabled and their paths refused;
no command, time-sync or keyframe request is ever sent to the app, and
nothing received is executed. Output: the same STATE_FILE the onroad card reads (onroad_carrot_navi.py).

External cluster HUD (relay, optional): when ClusterHud is 1, openpilot.selfdrive.carrot.navi_hud_relay lets the HUD's
own receiver choose the manifest (it also enables the images and the map video) and gets a copy of every app message.
Everything above still happens the same way; the HUD sends nothing to the app but that manifest, and when the HUD is
off or failing this server falls back to its own manifest. See navi_hud_relay.py.
"""
import asyncio
import json
import math
import os
import re
import secrets
import signal
import socket
import time

from aiohttp import WSMsgType, web

from openpilot.starpilot.navigation.carrot_bridge import (MAX_DISTANCE_M, MAX_SECONDS, STATE_FILE, TURN_TYPES, _int, _text,
                                                          local_addresses, write_state)

PORT = 7714
DISCOVERY_PORT = 7705
PROTOCOL_VERSION = 2
SIGNAL_FILE = "/dev/shm/carrot_signal.json"  # selfdrive/navi_signal.SIGNAL_FILE
USED_JSON = ("guidance_current", "guidance_next", "route", "navigation_status", "vehicle", "speed", "lane_current")  # what the cards read
# TMAP SDI types that are speed enforcement (CarrotPilot carrot_serv.py: signal/fixed/section/mobile/box/rear cameras).
# Others (speed bumps 22, school zones, CCTV, ...) are not shown as a camera limit.
CAMERA_SDI_TYPES = frozenset((0, 1, 2, 3, 4, 7, 8, 75, 76))
SECTION_SDI_TYPES = frozenset((2, 3, 4))
MAX_CATALOG = 64
MAX_CONTROL_BYTES = 256 * 1024
MAX_JSON_BYTES = 256 * 1024
# The app opens one socket per enabled item plus control: 14 with this server's own manifest, 28 when the HUD's
# receiver also enables the images and the map (navi_hud_relay.py). Room for a renegotiation's overlap too.
MAX_SOCKETS = 64
REFRESH_S = 1.0      # rewrite the state file this often so the card stays up while values don't change
RELAY_CHECK_S = 10.0  # how often to check that the HUD relay (if any) is in the live session
ITEM_TIMEOUT_S = 10.0  # ...but only while an item arrived this recently
# 2026-12-23: on a drive the app reconnected, sent two values and then nothing for 37 minutes while its control
# connection stayed open, so neither the card nor the HUD had any navigation. A link that is up but silent is asked
# to start over, as the HUD relay already does; the wait doubles each time it does not help (a parked, idle app is
# silent too) and starts again from the first value once data has flowed for STALL_HEALTHY_S.
STALL_FIRST_S = 20.0
STALL_MAX_S = 300.0
STALL_HEALTHY_S = 30.0
UNMAPPED = ("notification", "straight")  # unknown turn codes still show their text, with a straight arrow


def _params(kind: str, name: str, offered: dict) -> dict:
  """Manifest parameters; the values Carrot's own receiver uses, so the app's sanitizer accepts them."""
  if kind == "json":
    modes = ((offered.get("supported_params") or {}).get("delivery_mode") or []) if isinstance(offered, dict) else []
    mode = "on_change_with_heartbeat" if "on_change_with_heartbeat" in modes else "on_change"
    return {"delivery_mode": mode, "interval_ms": 1000, "stale_timeout_ms": 10000}
  if kind == "image":
    params = {"format": "png", "max_fps": 5, "stale_timeout_ms": 15000}
    if name.startswith("crossroad_"):
      params["theme"] = "auto"
    return params
  return {"composition": "map_route_vehicle", "width": 960, "height": 540, "dpi": 360, "fps": 5, "jpeg_quality": 75,
          "codec": "jpeg", "h264_bitrate_kbps": 1000, "h264_keyframe_interval_sec": 2, "camera_mode": "app_sync",
          "map_theme": "auto", "map_type": "normal", "zoom": 11.0, "tilt": 50.0, "bearing": 0.0,
          "follow_vehicle_bearing": True, "fov": 40.0, "screen_center_y_ratio": 0.8, "follow_vehicle": True,
          "center_latitude": None, "center_longitude": None, "stale_timeout_ms": 5000}


def _wanted(kind: str, name: str) -> bool:
  # The patched Naver app drops the control connection ("missing required streams") unless every JSON item is
  # enabled (verified live 2026-12-04). JSON is small; images and the map video stay off.
  return kind == "json"


def build_manifest(requirements: dict, session_id: str, revision: int) -> dict:
  """Echo the app's own catalog (every entry once, as the protocol requires) with only the JSON items enabled."""
  if not isinstance(requirements, dict) or requirements.get("type") != "requirements_query" or \
     requirements.get("protocol_version") != PROTOCOL_VERSION:
    raise ValueError("not a v2 requirements_query")
  offered = requirements.get("streams")
  if not isinstance(offered, list) or not 1 <= len(offered) <= MAX_CATALOG:
    raise ValueError("bad catalog")
  streams, seen = [], set()
  for handle, entry in enumerate(offered, start=1):
    if not isinstance(entry, dict) or not isinstance(entry.get("kind"), str) or not isinstance(entry.get("name"), str):
      raise ValueError("bad catalog entry")
    key = (entry["kind"], entry["name"])
    if key in seen:
      raise ValueError("duplicate catalog entry")
    seen.add(key)
    schema = entry.get("schema_version", 1)
    streams.append({"kind": key[0], "name": key[1], "schema_version": schema if isinstance(schema, int) else 1,
                    "stream_handle": handle, "enabled": _wanted(*key),
                    "params": _params(key[0], key[1], entry)})
  return {"type": "subscription_manifest", "protocol_version": PROTOCOL_VERSION, "session_id": session_id,
          "revision": revision, "metrics_enabled": False, "limit_adjustments": [], "streams": streams}


def _guide(value) -> dict | None:
  return value if isinstance(value, dict) else None


def speed_info(value) -> dict:
  """Road limit and the nearest speed enforcement from the app's 'speed' item, display only (never used to drive).

  {"road_limit_kph", "cam_type", "cam_limit_kph", "cam_distance_m", "cam_section"}; absent keys mean none.
  A running section wins (its limit and remaining distance), then sdi, then sdi_secondary, as CarrotPilot does."""
  if not isinstance(value, dict):
    return {}
  out = {}
  road = _int(value.get("road_limit_kph"), 0, 0, 200)
  if 10 <= road <= 200:
    out["road_limit_kph"] = road
  section = value.get("section")
  if isinstance(section, dict) and section.get("active") is True and not section.get("suspended") and \
     not section.get("off_route"):
    limit = _int(section.get("speed_limit_kph"), 0, 0, 200)
    if limit > 0:
      out.update(cam_type=4, cam_limit_kph=limit, cam_section=True,
                 cam_distance_m=_int(section.get("remaining_distance_m"), 0, 0, MAX_DISTANCE_M))
      return out
  for key in ("sdi", "sdi_secondary"):
    sdi = value.get(key)
    if not isinstance(sdi, dict):
      continue
    kind = _int(sdi.get("type"), -1, -1, 1000)
    limit = _int(sdi.get("speed_limit_kph"), 0, 0, 200)
    if kind not in CAMERA_SDI_TYPES or limit <= 0:
      continue
    block = _int(sdi.get("block_type"), -1, -1, 100)
    block_dist = _int(sdi.get("block_distance_m"), 0, 0, MAX_DISTANCE_M)
    in_block = block in (2, 3) and block_dist > 0
    out.update(cam_type=kind, cam_limit_kph=limit, cam_section=kind in SECTION_SDI_TYPES or in_block,
               cam_distance_m=block_dist if in_block else _int(sdi.get("distance_m"), 0, 0, MAX_DISTANCE_M))
    break
  return out


# Lane arrow bits, learned from 426 lane messages on 2026-12-11: painted arrows in turn_info, the usable part in available.
LANE_BITS = ((8, "straight"), (2, "left"), (32, "right"), (4, "slight left"), (16, "slight right"), (1, "uturn"))


def lane_info(value) -> list:
  """[[usable, direction], ...] left to right for the junction ahead, display only; [] when hidden or not understood."""
  if isinstance(value, list):
    value = value[0] if value else None
  if not isinstance(value, dict) or value.get("visible") is not True:
    return []
  painted, usable = value.get("turn_info"), value.get("available")
  if not isinstance(painted, list) or not isinstance(usable, list) or len(painted) != len(usable) or not 2 <= len(painted) <= 10:
    return []
  out = []
  for paint, use in zip(painted, usable, strict=True):
    if not isinstance(paint, int) or not isinstance(use, int) or isinstance(paint, bool) or isinstance(use, bool):
      return []
    direction = next((name for bit, name in LANE_BITS if (use or paint) & bit), None)
    if direction is None or use < 0 or paint < 0:
      return []
    out.append([use > 0, direction])
  return out if any(lane[0] for lane in out) else []


def _dict(value) -> dict:
  return value if isinstance(value, dict) else {}


def compose(items: dict) -> dict:
  """The card's state from the latest item values (same keys as carrot_bridge.parse_guidance, plus raw values)."""
  status = _dict(items.get("navigation_status"))
  cur, nxt = _guide(items.get("guidance_current")), _guide(items.get("guidance_next"))
  route = _dict(items.get("route"))
  vehicle = _dict(items.get("vehicle"))
  if status.get("guidance_active") is False or status.get("off_route") is True or status.get("mode") in ("idle", "off_route"):
    cur = nxt = None
  code = _int(cur.get("turn_type"), -1, -1, 100_000) if cur else -1
  kind, modifier = TURN_TYPES.get(code, UNMAPPED) if cur else ("", "")
  dist = _int(cur.get("distance_m"), 0, 0, MAX_DISTANCE_M) if cur else 0
  next_code = _int(nxt.get("turn_type"), -1, -1, 100_000) if nxt else -1
  next_kind, next_modifier = TURN_TYPES.get(next_code, UNMAPPED) if nxt and next_code >= 0 else ("", "")
  next_raw = _int(nxt.get("distance_m"), 0, 0, MAX_DISTANCE_M) if nxt else 0
  # Carrot does not document whether the next point's distance counts from the car or from the current point:
  # a value beyond the current point is taken as from the car, anything else as following the current point.
  next_dist = (next_raw if next_raw > dist else dist + next_raw) if next_kind and next_raw > 0 else 0
  return {
    "turn_type": code if cur else -1, "maneuver": kind, "modifier": modifier, "distance_m": dist,
    "text": _text(cur.get("main_text")) if cur else "",
    "near": _text(cur.get("near_direction")) if cur else "",
    "far": _text(cur.get("far_direction") or cur.get("mid_direction")) if cur else "",
    "next_maneuver": next_kind, "next_modifier": next_modifier, "next_distance_m": next_dist,
    "goal_distance_m": _int(route.get("remain_distance_m"), 0, 0, MAX_DISTANCE_M),
    "goal_seconds": _int(route.get("remain_time_sec"), 0, 0, MAX_SECONDS),
    "road": _text((cur or {}).get("road_name") or vehicle.get("road_name")),
    "raw_next_turn_type": next_code, "raw_next_distance_m": next_raw, "source": "carrot_navi_v2",
    "speed": speed_info(items.get("speed")),
    "lanes": lane_info(items.get("lane_current")) if cur else [],
  }


class CarrotNaviServer:
  def __init__(self, port=PORT, state_file=STATE_FILE, discovery=True, log=None, relay=None, refuse_direct=None):
    self.port, self.state_file, self.discovery = port, state_file, discovery
    self.relay = relay  # navi_hud_relay.HudNaviRelay, or None
    self.refuse_direct = refuse_direct  # wifi_direct.refuse, or None
    self.direct_refused = None  # what it said last
    self._app_control = None
    self._running = set()  # work started without waiting for it
    self.log = log or (lambda level, msg: None)
    self.session_id = None
    self.revision = 0
    self.enabled = set()
    self.offered = {}  # session id -> enabled item names, for the last few manifests sent
    self.items = {}
    self.last_item = 0.0
    self.sockets = 0
    self.streams = 0  # open item, image and map sockets of the app
    self.stream_messages = 0  # received in the live session
    self.session_at = 0.0  # when the live session was offered or applied
    self.last_stream = 0.0  # when any item, image or map message last arrived
    self.stall_wait = STALL_FIRST_S
    self.unknown_codes = set()
    self.logged = set()
    self.control_opens = 0
    self.app_version = ""
    self._runner = None
    self._tasks = []

  # --- state -----------------------------------------------------------------------------------------------
  def _log_once(self, key: str, level: str, msg: str) -> None:
    if key not in self.logged and len(self.logged) < 256:
      self.logged.add(key)
      self.log(level, msg)

  def _activate(self, session: str) -> None:
    self.session_id, self.enabled, self.items = session, self.offered[session], {}
    self.session_at, self.stream_messages = time.monotonic(), 0

  def _heard(self) -> None:
    """A message arrived on one of the app's item, image or map sockets."""
    self.last_stream = time.monotonic()
    self.stream_messages += 1
    if self.last_stream - self.session_at >= STALL_HEALTHY_S:
      self.stall_wait = STALL_FIRST_S

  def _stalled(self, now: float) -> bool:
    ws = self._app_control
    return (ws is not None and not ws.closed and self.session_id is not None and
            now - max(self.last_stream, self.session_at) >= self.stall_wait)

  def _restart_link(self, now: float) -> None:
    """Close the app's control socket with "renegotiate": the app opens a new one and a new set of item sockets."""
    ws, quiet = self._app_control, now - max(self.last_stream, self.session_at)
    self.log("warning", f"carrot_navi: connected but no data for {quiet:.0f} s ({self.streams} item sockets, " +
             f"{self.stream_messages} messages this session); asking the app to start over")
    self.session_at = now  # the next wait counts from here, whether or not the app comes back
    self.stall_wait = min(self.stall_wait * 2, STALL_MAX_S)
    self._background(self._close_quietly(ws))  # not awaited: a dead peer takes seconds to close

  def _background(self, work) -> None:
    """Run it without waiting. asyncio itself keeps no reference: an unreferenced task can vanish before it is done."""
    task = asyncio.create_task(work)
    self._running.add(task)
    task.add_done_callback(self._running.discard)

  @staticmethod
  async def _close_quietly(ws) -> None:
    try:
      await ws.close(code=1012, message=b"renegotiate")
    except Exception:
      pass

  def _write(self) -> None:
    state = compose(self.items)
    for code in (state["turn_type"], state["raw_next_turn_type"]):
      if code >= 0 and code not in TURN_TYPES and code not in self.unknown_codes and len(self.unknown_codes) < 64:
        self.unknown_codes.add(code)
        self.log("warning", f"carrot_navi: unmapped turn_type {code} (shown as straight)")
    write_state(state, time.monotonic(), self.state_file)

  # --- DIST_DIAG (2026-12-09, logging only): app guidance distance vs the car's own odometry/GPS ---------------
  # One "carrot_navi_dist {json}" swaglog line per 0.5 s (and at every new maneuver) with time.monotonic(),
  # which is the same clock as logMonoTime. Only numbers are kept; anything that looks like a position is dropped.
  _DIST_PRIVATE = re.compile(r"lat|lon|lng|coord|pos|addr|^x$|^y$|_x$|_y$", re.IGNORECASE)

  def _numbers(self, value, prefix: str, out: dict) -> None:
    if not isinstance(value, dict):
      return
    for key, v in value.items():
      if len(out) >= 24 or self._DIST_PRIVATE.search(str(key)):
        continue
      if isinstance(v, bool) or isinstance(v, (int, float)) and math.isfinite(v):
        out[prefix + str(key)] = v
      elif isinstance(v, dict) and not prefix:
        self._numbers(v, f"{key}.", out)

  def _dist_log(self, name: str) -> None:
    try:
      if name not in ("guidance_current", "vehicle"):
        return
      now = time.monotonic()
      if name == "vehicle" and not getattr(self, "_dist_keys_logged", False) and isinstance(self.items.get("vehicle"), dict):
        self._dist_keys_logged = True
        keys = sorted(str(k) for k in self.items["vehicle"])
        self.log("info", "carrot_navi_dist_keys " + json.dumps(keys[:60], ensure_ascii=False))
      cur = _guide(self.items.get("guidance_current"))
      sig = (_int(cur.get("turn_type"), -1, -1, 100_000), _text(cur.get("main_text"))) if cur else None
      new_point = sig != getattr(self, "_dist_sig", None)
      if not new_point and now - getattr(self, "_dist_last", 0.0) < 0.5:
        return
      self._dist_sig, self._dist_last = sig, now
      route = _dict(self.items.get("route"))
      fields = {"mono": round(now, 3), "src": name, "new": new_point,
                "dist": _int(cur.get("distance_m"), -1, -1, MAX_DISTANCE_M) if cur else -1,
                "turn": sig[0] if sig else -1,
                "goal": _int(route.get("remain_distance_m"), -1, -1, MAX_DISTANCE_M)}
      guide = {}
      self._numbers(self.items.get("guidance_current"), "", guide)
      fields["g"] = {k: v for k, v in guide.items() if k not in ("distance_m", "turn_type")}
      vehicle = {}
      self._numbers(self.items.get("vehicle"), "", vehicle)
      fields["v"] = vehicle
      self.log("info", "carrot_navi_dist " + json.dumps(fields, separators=(",", ":")))
    except Exception:
      pass

  # --- LANE_DIAG (2026-12-10, logging only): the app's lane codes are undocumented; learn them from real drives -----
  # One "carrot_navi_lane {json}" swaglog line when the lanes change (at most 2 per second), numbers only.
  _LANE_KEYS = ("count", "distance_m", "visible", "lane_play", "current_lane", "turn_code", "turn_info", "etc_info", "available",
                "guide_line_color", "road_category")

  def _lane_values(self, value) -> dict:
    out = {}
    for key in self._LANE_KEYS:
      v = value.get(key) if isinstance(value, dict) else None
      if isinstance(v, (bool, int)):
        out[key] = v
      elif isinstance(v, list):
        out[key] = [x if isinstance(x, (bool, int)) else str(type(x).__name__) for x in v[:16]]
    return out

  # Local 2026-12-17 (SIGNAL_DIAG): the app offers a 'traffic_signal' JSON item that nothing reads yet. Log what it
  # carries on change (at most twice a second, 2000 lines a drive) so a launch check can use it later. Position-like
  # keys are dropped; nothing here drives the car.
  SIGNAL_DROP = ("lat", "lon", "lng", "latitude", "longitude", "x", "y", "position", "location", "coord")

  def _signal_clean(self, value, depth=0):
    if depth > 3:
      return None
    if isinstance(value, dict):
      return {str(k)[:40]: self._signal_clean(v, depth + 1) for k, v in list(value.items())[:40]
              if not any(d == str(k).lower() or str(k).lower().endswith(d) for d in self.SIGNAL_DROP)}
    if isinstance(value, list):
      return [self._signal_clean(v, depth + 1) for v in value[:12]]
    if isinstance(value, str):
      return value[:60]
    return value if isinstance(value, (int, float, bool)) or value is None else str(type(value).__name__)

  def _signal_write(self, name: str, payload: dict) -> None:
    """Local 2026-12-18: the light ahead for selfdrive/navi_signal.py. Only the fields it reads, no positions."""
    try:
      if name != "traffic_signal":
        return
      value = payload.get("value") if payload.get("present") is True else None
      keep = None
      if isinstance(value, dict):
        lights = value.get("lights") if isinstance(value.get("lights"), dict) else {}
        keep = {"distance_m": value.get("distance_m"), "last_update_age_ms": value.get("last_update_age_ms"),
                "lights": {k: {"on": v.get("on"), "remain_sec": v.get("remain_sec")}
                           for k, v in list(lights.items())[:8] if isinstance(v, dict)}}
      path = getattr(self, "signal_file", SIGNAL_FILE)
      tmp = f"{path}.{os.getpid()}.tmp"
      with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"mono": time.monotonic(), "value": keep}, f)
      os.replace(tmp, path)
    except Exception:
      pass

  def _signal_log(self, name: str, payload: dict) -> None:
    try:
      if name != "traffic_signal":
        return
      value = payload.get("value") if payload.get("present") is True else None
      sig = json.dumps(self._signal_clean(value), separators=(",", ":"), sort_keys=True)[:1500]
      now = time.monotonic()
      last_sig, last_at, lines = getattr(self, "_signal_state", (None, 0.0, 0))
      if sig == last_sig or now - last_at < 0.5 or lines >= 2000:
        return
      self._signal_state = (sig, now, lines + 1)
      try:
        shown = json.loads(sig)
      except ValueError:
        shown = sig  # cut at 1500 characters
      self.log("info", "carrot_navi_signal " + json.dumps({"mono": round(now, 3), "value": shown}, separators=(",", ":")))
    except Exception:
      pass

  def _lane_log(self, name: str, payload: dict) -> None:
    try:
      if name not in ("lane_current", "lane_ahead"):
        return
      value = payload.get("value") if payload.get("present") is True else None
      groups = value[:3] if isinstance(value, list) else [value] if isinstance(value, dict) else []
      lanes = [self._lane_values(g) for g in groups]
      now = time.monotonic()
      last_sig, last_at, lines = getattr(self, "_lane_state", {}).get(name, (None, 0.0, 0))
      sig = json.dumps([{k: v for k, v in g.items() if k != "distance_m"} for g in lanes])
      if sig == last_sig or now - last_at < 0.5 or lines >= 3000:
        return
      self._lane_state = {**getattr(self, "_lane_state", {}), name: (sig, now, lines + 1)}
      cur = _guide(self.items.get("guidance_current")) or {}
      self.log("info", "carrot_navi_lane " + json.dumps({"mono": round(now, 3), "src": name, "lanes": lanes,
               "turn": _int(cur.get("turn_type"), -1, -1, 100_000), "dist": _int(cur.get("distance_m"), -1, -1, MAX_DISTANCE_M)},
               separators=(",", ":")))
    except Exception:
      pass

  async def _refuse_direct(self) -> None:
    """No direct Wi-Fi link with the phone. In a thread: the call waits for the Wi-Fi service."""
    if self.refuse_direct is None:
      return
    refused = await asyncio.to_thread(self.refuse_direct)
    if refused != self.direct_refused:
      self.direct_refused = refused
      self.log("info" if refused else "warning", f"carrot_navi: direct Wi-Fi link {'refused' if refused else 'could not be refused'}")

  async def _refresh(self) -> None:
    next_relay_check = time.monotonic() + RELAY_CHECK_S
    while True:
      await asyncio.sleep(REFRESH_S)
      if self.items and time.monotonic() - self.last_item <= ITEM_TIMEOUT_S:
        self._write()
      if self._stalled(time.monotonic()):
        self._restart_link(time.monotonic())
      if self.relay is not None and time.monotonic() >= next_relay_check:
        next_relay_check = time.monotonic() + RELAY_CHECK_S
        await self._relay_check()

  async def _relay_check(self) -> None:
    """The HUD came up (or restarted) after the app's manifest: close the app's control socket once, so the app
    sends a new requirements_query and the HUD's receiver joins the new session. Rate-limited in the relay."""
    try:
      ws = self._app_control
      if ws is not None and not ws.closed and self.relay is not None and await self.relay.wants_renegotiation(self.session_id):
        self.log("info", "carrot_navi: asking the app to renegotiate so the HUD gets the session")
        await ws.close(code=1012, message=b"renegotiate")
    except Exception as e:
      self._log_once(f"relay_check:{type(e).__name__}", "warning", f"carrot_navi: HUD relay check failed: {e}")

  async def _announce(self) -> None:
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    tx.setblocking(False)
    try:
      while True:
        ip, broadcast = local_addresses()
        if ip and not ip.startswith("127."):
          try:
            tx.sendto(json.dumps({"ip": ip, "navi_debug": 0}).encode(), (broadcast, DISCOVERY_PORT))
          except OSError:
            pass
        await asyncio.sleep(1.0)
    finally:
      tx.close()

  # --- websockets --------------------------------------------------------------------------------------------
  async def _open(self, request, max_size):
    if self.sockets >= MAX_SOCKETS:
      raise web.HTTPServiceUnavailable()
    # compress=False as in Carrot's receiver: the app's own WebSocket client does not accept compressed frames
    ws = web.WebSocketResponse(max_msg_size=max_size, heartbeat=10.0, compress=False)
    await ws.prepare(request)
    self.sockets += 1
    return ws

  async def control(self, request):
    ws = await self._open(request, MAX_CONTROL_BYTES)
    opened = time.monotonic()
    self._app_control = ws
    self._background(self._refuse_direct())  # the phone offers the direct link about a second after connecting
    self.app_version = _text(request.match_info.get("app_version", ""))
    self.control_opens += 1
    if self.control_opens <= 3 or self.control_opens % 100 == 0:
      self.log("info", f"carrot_navi: control connection #{self.control_opens} from {request.remote} ({self.app_version})")
    try:
      async for msg in ws:
        if msg.type != WSMsgType.TEXT:
          continue
        try:
          payload = json.loads(msg.data)
        except ValueError:
          continue
        kind = payload.get("type") if isinstance(payload, dict) else None
        if kind != "requirements_query":
          self._log_once(f"raw:{kind}", "info", f"carrot_navi: control {str(msg.data)[:300]}")
        if kind == "requirements_query":
          manifest = None
          if self.relay is not None:
            try:
              manifest = await self.relay.negotiate(msg.data, self.app_version)  # None: the HUD is off or failing
            except Exception:
              manifest = None
          if manifest is None:
            try:
              manifest = build_manifest(payload, secrets.token_hex(8), self.revision + 1)
            except ValueError as e:
              self.log("warning", f"carrot_navi: rejected catalog from {self.app_version}: {e}")
              continue
          session, revision = manifest["session_id"], manifest["revision"]
          self.offered[session] = {f"{s['kind']}:{s['name']}" for s in manifest["streams"] if s.get("enabled")}
          while len(self.offered) > 8:
            self.offered.pop(next(iter(self.offered)))
          self.revision = max(self.revision + 1, revision)
          self._activate(session)
          await ws.send_str(json.dumps(manifest))
        elif kind == "manifest_applied":
          # the app repeats requirements_query until one manifest is applied: the applied one is the live session
          if payload.get("session_id") in self.offered and payload.get("session_id") != self.session_id:
            self._activate(payload["session_id"])
          self.log("info", f"carrot_navi: app {self.app_version} accepted manifest r{payload.get('revision')}")
        elif kind in ("manifest_rejected", "protocol_error"):
          detail = payload.get("error") or payload.get("message") or payload.get("code")
          self._log_once(f"{kind}:{detail}", "warning", f"carrot_navi: app {kind}: {str(detail)[:200]}")
        else:
          self._log_once(f"type:{kind}", "info", f"carrot_navi: app control message {str(kind)[:40]}")
        if kind != "requirements_query" and self.relay is not None:
          self.relay.forward_control(msg.data)  # manifest_applied and the like, to the HUD's receiver
        # nothing is ever sent back except the manifest
    finally:
      self.sockets -= 1
      if self._app_control is ws:  # not replaced by a newer control connection
        self._app_control = None
        if self.relay is not None:
          self._background(self.relay.close_control())
      now = time.monotonic()
      quiet = f"{now - self.last_stream:.0f} s after the last data" if self.last_stream else "without any data"
      self.log("info", f"carrot_navi: control closed, code {ws.close_code}, after {now - opened:.0f} s, {quiet}")
    return ws

  async def _reject(self, request, kind: str, name: str):
    """Refuse an item socket the way Carrot's receiver does: accept it, send a protocol_error, close with 1008.
    A plain HTTP 404 leaves the app retrying a stale session forever instead of sending a new requirements_query."""
    session = request.match_info["session"]
    reason = "stale v2 session" if session != self.session_id else "stream not enabled"
    self._log_once(f"reject:{reason}:{kind}:{name}", "info", f"carrot_navi: refused {kind}:{name} ({reason})")
    ws = await self._open(request, 4096)
    try:
      await ws.send_str(json.dumps({"type": "protocol_error", "protocol_version": PROTOCOL_VERSION,
                                    "code": f"{kind}_stream_error", "recoverable": True, "message": reason,
                                    "kind": kind, "name": name}))
      await ws.close(code=1008, message=b"invalid stream")
    except (ConnectionError, RuntimeError):
      pass
    finally:
      self.sockets -= 1
    return ws

  async def sink(self, request):
    """Image/render streams, only if a manifest enabled them: read and discard."""
    kind, session, name = request.match_info["kind"], request.match_info["session"], request.match_info["name"]
    if session != self.session_id or f"{kind}:{name}" not in self.enabled:
      return await self._reject(request, kind, name)
    ws = await self._open(request, 8 * 1024 * 1024)
    relay = self.relay.open_stream(kind, session, name) if self.relay is not None else None
    self.streams += 1
    try:
      async for msg in ws:
        if session == self.session_id:
          self._heard()
        if relay is not None and msg.type == WSMsgType.BINARY:
          relay.offer(msg.data)  # the HUD's map video and images; never awaited here
    finally:
      self.sockets -= 1
      self.streams -= 1
      if relay is not None:
        self._background(relay.close())
    return ws

  async def index(self, request):
    return web.json_response({"name": "Carrot Navi Receiver", "port": self.port, "protocol_version": PROTOCOL_VERSION,
                              "health": "/health", "ws_control": "/api/navi/ws/v2/control/{version}",
                              "ws_json": "/api/navi/ws/v2/json/{session_id}/{name}"})

  async def health(self, request):
    """What Carrot's receiver reports; the app checks it before keeping a control connection."""
    return web.json_response({
      "ok": True, "service": "carrot_navi_receiver", "port": self.port, "protocol_version": PROTOCOL_VERSION,
      "map_theme": "auto", "map_type": "normal", "map_hz": 5, "map_bitrate_kbps": 1000, "screen_center_y_ratio": 0.8,
      "app_foreground": None, "control_connected": self.sockets > 0, "control_connections": self.sockets,
      "session_id": self.session_id, "app_version": self.app_version, "manifest_revision": self.revision,
      "received_count": 0, "session_received_count": 0, "last_received_at_ms": 0, "peer": "-", "error": None})

  async def other(self, request):
    self._log_once(f"http:{request.method}:{request.path}", "info",
                   f"carrot_navi: unhandled {request.method} {request.path_qs[:200]} from {request.remote}")
    raise web.HTTPNotFound()

  async def item(self, request):
    session, name = request.match_info["session"], request.match_info["name"]
    if session != self.session_id or f"json:{name}" not in self.enabled:
      return await self._reject(request, "json", name)
    ws = await self._open(request, MAX_JSON_BYTES)
    relay = self.relay.open_stream("json", session, name) if self.relay is not None else None
    self.streams += 1
    try:
      async for msg in ws:
        if msg.type != WSMsgType.TEXT:
          continue
        if session == self.session_id:
          self._heard()
        if relay is not None:
          relay.offer(msg.data)  # copy for the HUD's receiver; never awaited here
        try:
          payload = json.loads(msg.data)
        except ValueError:
          continue
        if session != self.session_id:  # a newer manifest replaced this socket's session
          break
        if (not isinstance(payload, dict) or payload.get("type") != "item_update" or payload.get("name") != name or
            payload.get("kind") != "json" or payload.get("session_id") != session):
          continue
        self._lane_log(name, payload)  # LANE_DIAG
        self._signal_log(name, payload)  # SIGNAL_DIAG
        self._signal_write(name, payload)  # navi_signal.py reads it (launch after a stop)
        if name not in USED_JSON:
          continue  # required by the app's manifest check, not used by the card
        self.items[name] = payload.get("value") if payload.get("present") is True else None
        self.last_item = time.monotonic()
        self._dist_log(name)  # DIST_DIAG
        if name != "vehicle":
          self._write()
    finally:
      self.sockets -= 1
      self.streams -= 1
      if relay is not None:
        self._background(relay.close())
    return ws

  # --- lifecycle ---------------------------------------------------------------------------------------------
  async def start(self) -> None:
    app = web.Application(client_max_size=MAX_CONTROL_BYTES)
    app.router.add_get("/api/navi/ws/v2/control/{app_version}", self.control)
    app.router.add_get("/api/navi/ws/v2/json/{session}/{name}", self.item)
    app.router.add_get("/api/navi/ws/v2/{kind:image|render}/{session}/{name}", self.sink)
    app.router.add_get("/", self.index)
    app.router.add_get("/health", self.health)
    app.router.add_route("*", "/{tail:.*}", self.other)
    self._runner = web.AppRunner(app, access_log=None)
    await self._runner.setup()
    await web.TCPSite(self._runner, "0.0.0.0", self.port, reuse_address=True).start()
    self._tasks = [asyncio.create_task(self._refresh()), asyncio.create_task(self._refuse_direct())]
    if self.discovery:
      self._tasks.append(asyncio.create_task(self._announce()))

  async def stop(self) -> None:
    for task in self._tasks:
      task.cancel()
    if self.relay is not None:
      try:
        await self.relay.close()
      except Exception:
        pass
    if self._runner is not None:
      await self._runner.cleanup()
    try:
      os.remove(self.state_file)
    except OSError:
      pass


async def _main() -> None:
  from openpilot.common.swaglog import cloudlog

  def log(level, msg):
    getattr(cloudlog, level)(msg)

  relay = None
  try:  # the external cluster HUD's copy (ClusterHud=1); without it this server is unchanged
    from openpilot.selfdrive.carrot.navi_hud_relay import HudNaviRelay
    relay = HudNaviRelay(log=log)
  except Exception as e:
    cloudlog.warning(f"carrot_navi: no HUD relay: {e}")
  from openpilot.starpilot.navigation import wifi_direct
  server = CarrotNaviServer(log=log, relay=relay, refuse_direct=wifi_direct.refuse)
  stop = asyncio.Event()
  loop = asyncio.get_running_loop()
  for sig in (signal.SIGTERM, signal.SIGINT):
    loop.add_signal_handler(sig, stop.set)
  await server.start()
  cloudlog.info(f"carrot_navi: listening on TCP {PORT}, announcing on UDP {DISCOVERY_PORT}")
  try:
    await stop.wait()
  finally:
    await server.stop()


def main() -> None:
  asyncio.run(_main())


if __name__ == "__main__":
  main()
