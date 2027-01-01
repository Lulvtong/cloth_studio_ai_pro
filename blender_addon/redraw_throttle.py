"""Small pure-Python redraw rate limiter used by the grab modal operator.

Kept free of bpy so the rate-limit behaviour can be property-tested without
starting Blender.  The first call is always allowed; subsequent calls are
allowed once at least ``interval`` seconds have elapsed since the last allowed
call.  This caps explicit ``Area.tag_redraw()`` calls from high-polling-rate
mouse MOUSEMOVE events to the viewport refresh cadence.
"""
from __future__ import annotations


class RedrawThrottle:
    def __init__(self, interval: float = 1.0 / 60.0) -> None:
        if not (interval > 0.0):
            raise ValueError("interval must be positive")
        self.interval = float(interval)
        self._last_allowed = None  # type: float | None

    def allow(self, now: float) -> bool:
        """Return True (and record ``now``) when a redraw should be issued."""
        if self._last_allowed is None or (now - self._last_allowed) >= self.interval:
            self._last_allowed = now
            return True
        return False

    def reset(self) -> None:
        self._last_allowed = None
