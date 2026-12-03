"""Temporary, read-only capture of the raw NDA UDP packets, to learn which fields the phone app sends.

Off unless /data/nda_capture/ENABLED exists. Never raises into the caller, never changes the packet,
and stops writing once the capture folder reaches MAX_BYTES.
  keys.json      every key path seen, with its count and first sample value
  samples.jsonl  one full packet per new key set, plus one packet every SAMPLE_EVERY_S seconds
"""
import json
import os
import time

DIR = "/data/nda_capture"
ENABLE_FILE = os.path.join(DIR, "ENABLED")
KEYS_FILE = os.path.join(DIR, "keys.json")
SAMPLES_FILE = os.path.join(DIR, "samples.jsonl")
MAX_BYTES = 5 * 1024 * 1024
SAMPLE_EVERY_S = 5.0
KEYS_FLUSH_EVERY_S = 10.0
HIDDEN_KEYS = ("cmd", "echo_cmd")  # command packets: record that they came, not what they run

_keys: dict[str, dict] = {}
_key_sets: set[frozenset] = set()
_last_sample = 0.0
_last_flush = 0.0
_enabled_checked = 0.0
_enabled = False


def _is_enabled(now: float) -> bool:
  global _enabled_checked, _enabled
  if now - _enabled_checked >= 5.0:
    _enabled_checked = now
    _enabled = os.path.exists(ENABLE_FILE)
  return _enabled


def _paths(obj, prefix=""):
  if isinstance(obj, dict):
    for k, v in obj.items():
      path = f"{prefix}.{k}" if prefix else str(k)
      if isinstance(v, dict):
        yield from _paths(v, path)
      else:
        yield path, v
  elif prefix:
    yield prefix, obj


def _size() -> int:
  return sum(os.path.getsize(os.path.join(DIR, f)) for f in os.listdir(DIR) if os.path.isfile(os.path.join(DIR, f)))


def _flush_keys(now: float) -> None:
  global _last_flush
  _last_flush = now
  tmp = KEYS_FILE + ".tmp"
  with open(tmp, "w") as f:
    json.dump(dict(sorted(_keys.items())), f, ensure_ascii=False, indent=1)
  os.replace(tmp, KEYS_FILE)


def capture(data: bytes, port: int, buffer_size: int) -> None:
  global _last_sample
  try:
    now = time.monotonic()
    if not _is_enabled(now) or _size() >= MAX_BYTES:
      return
    truncated = len(data) >= buffer_size
    try:
      obj = json.loads(data.decode())
    except Exception:
      obj = {"_not_json": data[:300].decode(errors="replace")}
    if isinstance(obj, dict):
      obj = {k: ("<hidden>" if k in HIDDEN_KEYS else v) for k, v in obj.items()}
    else:
      obj = {"_non_object": obj}

    new_key = False
    for path, value in _paths(obj):
      entry = _keys.get(path)
      if entry is None:
        _keys[path] = {"count": 1, "sample": str(value)[:200], "port": port}
        new_key = True
      else:
        entry["count"] += 1
    if truncated:
      new_key = new_key or "_truncated_packets" not in _keys
      _keys.setdefault("_truncated_packets", {"count": 0, "sample": f">= {buffer_size} bytes", "port": port})["count"] += 1

    key_set = frozenset(p for p, _ in _paths(obj))
    new_set = key_set not in _key_sets
    if new_set:
      _key_sets.add(key_set)
    if new_set or now - _last_sample >= SAMPLE_EVERY_S:
      _last_sample = now
      with open(SAMPLES_FILE, "a") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "port": port, "bytes": len(data),
                            "truncated": truncated, "packet": obj}, ensure_ascii=False) + "\n")
    if new_key or now - _last_flush >= KEYS_FLUSH_EVERY_S:
      _flush_keys(now)
  except Exception:
    pass
