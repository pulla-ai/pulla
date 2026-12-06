"""Canonical JSON packing and content fingerprints.

Fingerprints are only used to check that a confirmation card still matches the
order. They are not a quality score and they do not mark a step as stale.
"""

import hashlib
import json


def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(pack(value).encode()).hexdigest()
