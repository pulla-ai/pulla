"""Process-local, bounded connector sessions. Values are serialized snapshots."""
from collections import OrderedDict
import json
from threading import Lock
from weakref import WeakValueDictionary
import time

_entries = OrderedDict()
_lock = Lock()
_generations = WeakValueDictionary()


class _Generation:
    pass


def namespace(root, slot, environment, actor, credential_digest):
    # Entries and running scripts keep their generation alive. Revocation also
    # prevents a script that was already running from repopulating the cache.
    with _lock:
        epoch = _generations.get((root, slot))
        if epoch is None:
            epoch = _generations[root, slot] = _Generation()
        return (root, slot, environment, actor, credential_digest, epoch)


def access(namespace, op, key, value=None, ttl=600):
    if not isinstance(key, str) or not 1 <= len(key.encode()) <= 256:
        raise ValueError("缓存键必须是 1–256 字节的字符串")
    entry = (*namespace, key)
    if op == "cache_set":
        if type(ttl) is not int or not 10 <= ttl <= 3600:
            raise ValueError("缓存有效期必须是 10–3600 秒的整数")
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if len(encoded) > 32 * 1024:
            raise ValueError("单项缓存超过 32 KiB")
    with _lock:
        if _generations.get(namespace[:2]) is not namespace[-1]:
            return None
        previous = _entries.pop(entry, None)
        if op == "cache_get" and previous and previous[0] > time.monotonic():
            _entries[entry] = previous
            return json.loads(previous[1])
        if op == "cache_set":
            _entries[entry] = (time.monotonic() + ttl, encoded)
            if len(_entries) > 512:
                _entries.popitem(last=False)
    return None


def invalidate(root, slot):
    with _lock:
        _generations.pop((root, slot), None)
        for k in list(_entries):
            if k[:2] == (root, slot):
                del _entries[k]

