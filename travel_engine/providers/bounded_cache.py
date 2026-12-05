"""Size limit for the providers' in-memory caches.

A provider cache is a dict ``key -> (stamp, ...)`` whose first value is a number that orders entries by age
(``stored_at``, or ``expires_at`` when every entry has the same lifetime). Expiry is still checked by the
provider when it reads a key; this module only keeps the dict from growing without limit.
"""

from typing import Any, Dict, Hashable, Tuple

DEFAULT_MAX_ENTRIES = 256


def remember(cache: Dict[Hashable, Tuple[Any, ...]], key: Hashable, value: Tuple[Any, ...],
             max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
    """Store ``value`` under ``key``; a new key in a full cache first drops the entries with the smallest stamp.

    Replacing an existing key never drops anything. The caller holds the lock that guards ``cache``.
    """
    if key not in cache:
        limit = max(1, int(max_entries))
        while len(cache) >= limit:
            del cache[min(cache, key=lambda k: cache[k][0])]
    cache[key] = value
