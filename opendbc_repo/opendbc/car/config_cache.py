"""Bounded reuse of static configuration predicates for exact CarParams snapshots."""
from functools import lru_cache, wraps

from capnp.lib.capnp import _DynamicStructBuilder, _DynamicStructReader
from opendbc.car.structs import CarParams

# The CarParams object whose control cycle is running: (object, its bytes, results). Only card sets it,
# and only functions that read nothing but CarParams and constants may be held.
_held = None
_last = None


def hold_config(cp):
  """Start a cycle in which this exact object's configuration predicates are answered once.

  The object is serialized once per cycle: any change since the last cycle drops every earlier result."""
  global _held, _last
  if type(cp) is not _DynamicStructBuilder:
    _held = None
    return
  key = cp.copy().to_bytes()
  if _last is None or _last[0] is not cp or _last[1] != key:
    _last = (cp, key, {})
  _held = _last


def release_config():
  """End the cycle. Outside of one every predicate is computed as usual."""
  global _held
  _held = None


def held_config(check):
  """Reuse a pure CarParams predicate within a held cycle, for the held object only.

  Put it on what card itself asks. Helpers inside those run once a cycle anyway, and a wrapper costs the other processes."""
  @wraps(check)
  def held(cp, *args, **kwargs):
    current = _held
    if current is None or current[0] is not cp:
      return check(cp, *args, **kwargs)
    results = current[2]
    key = (check, args, tuple(kwargs.items())) if args or kwargs else check
    try:
      if key in results:
        return results[key]
    except TypeError:  # an argument that cannot be a key
      return check(cp, *args, **kwargs)
    result = results[key] = check(cp, *args, **kwargs)
    return result
  return held


def cached_config(check):
  # Cache only boolean configuration predicates, never sources or permissions.
  @lru_cache(maxsize=8)
  def from_bytes(key, args, kwargs):
    with CarParams.from_bytes(key) as cp:
      return check(cp, *args, **dict(kwargs))

  @wraps(check)
  def cached(cp, *args, **kwargs):
    current = _held
    if current is not None and current[0] is cp:
      return held(cp, *args, **kwargs)
    cp_type = type(cp)
    if cp_type is _DynamicStructBuilder or cp_type is _DynamicStructReader:
      try:
        if cp.schema == CarParams.schema:
          # Serializing a copy preserves the original builder's write state.
          snapshot = cp.copy() if cp_type is _DynamicStructBuilder else cp.as_builder()
          key = snapshot.to_bytes()
          if len(key) <= 64 * 1024:
            return from_bytes(key, args, tuple(sorted(kwargs.items())))
      except Exception:
        pass
    return check(cp, *args, **kwargs)

  held = held_config(check)
  cached.cache_clear = from_bytes.cache_clear
  cached.cache_info = from_bytes.cache_info
  return cached
