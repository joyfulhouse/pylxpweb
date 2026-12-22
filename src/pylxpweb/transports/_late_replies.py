"""Tells whether an acknowledgement of an earlier write may still arrive.

A Modbus acknowledgement carries no request ID that a serial bus preserves,
and an FC16 one does not even show the values, so one that arrives late can
look exactly like the acknowledgement of the next write. Reconnecting does not
help: on a shared bus the late answer reaches the new session too.

What does help is that a device answers in order. Once a read sent after the
write is answered, the write has been answered too, or never will be. That
read must be recognisable, though: an even older read may still be answered as
well. A read reply shows how many registers it carries, so the read uses a
size that no read since the last such check has used.
"""

from __future__ import annotations

import weakref
from typing import Any

# Reads start at holding register 0. Some dongles reject more than 40 registers.
_MAX_SIZE = 40


class LateReplies:
    """Late-reply state of one device; outlives the connections used to reach it."""

    def __init__(self) -> None:
        self.possible = False
        # Sizes of the reads sent since the last check, least recent first.
        self._sizes: dict[int, None] = {}

    def read_sent(self, size: int) -> None:
        """Record a read before it is sent."""
        self._sizes.pop(size, None)
        self._sizes[size] = None

    def unused_size(self) -> int:
        """The size to check with: unused, else the one used longest ago."""
        for size in range(1, _MAX_SIZE + 1):
            if size not in self._sizes:
                return size
        return next(size for size in self._sizes if size <= _MAX_SIZE)

    def settled(self, size: int) -> None:
        """A check of ``size`` registers was answered."""
        self.possible = False
        # The backend may have resent the check, so its size stays used.
        self._sizes = {size: None}


_SHARED: weakref.WeakValueDictionary[tuple[Any, ...], LateReplies] = weakref.WeakValueDictionary()


def shared_late_replies(*key: Any) -> LateReplies:
    """The state every live transport to the same device shares."""
    state = _SHARED.get(key)
    if state is None:
        state = _SHARED[key] = LateReplies()
    return state
