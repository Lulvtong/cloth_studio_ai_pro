"""60 Hz display smoothing between asynchronous engine snapshots.

The solver produces frames at its own pace (roughly 30-50 Hz while dragging a
real garment on CPU).  Blender still ticks the preview timer at 60 Hz.  Applying
a new engine packet only when it arrives makes the cloth alternate between
"frozen" and "jump" frames, which is what reads as stutter while dragging.

DisplaySmoother keeps the render rate independent from the solver rate:

* every engine packet updates a *target* pose and an EMA-filtered velocity;
* each timer tick predicts the target slightly (capped lead, never more than
  one engine frame) and moves the displayed vertices toward it with an
  exponential response;
* noisy packet intervals only change the amount of lead, never the mesh
  frame rate, and the display converges to the exact engine pose when the
  simulation settles.

This module is deliberately independent from ``bpy`` so it can be unit tested
with synthetic packet streams.  It operates on flat engine-space float32
positions (x, y, z per vertex), matching ``FramePacket.positions``.
"""
from __future__ import annotations

import math
import time
from typing import Optional

import numpy as np


class DisplaySmoother:
    """Turn jittery solver snapshots into continuous 60 Hz display frames."""

    def __init__(
        self,
        response: float = 55.0,
        velocity_gain: float = 0.70,
        max_lead_s: float = 0.025,
        snap_distance: float = 0.35,
        settle_eps: float = 2e-6,
        max_speed: float = 30.0,
    ) -> None:
        self.response = float(response)
        self.velocity_gain = float(velocity_gain)
        self.max_lead_s = float(max_lead_s)
        self.snap_distance = float(snap_distance)
        self.settle_eps = float(settle_eps)
        self.max_speed = float(max_speed)
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        self._initialized = False
        self._target: Optional[np.ndarray] = None
        self._display: Optional[np.ndarray] = None
        self._velocity: Optional[np.ndarray] = None
        self._last_packet_time = 0.0
        self._last_sample_time = 0.0
        self._last_frame_index = -1
        self._avg_interval = 1.0 / 40.0
        self._emitted: Optional[np.ndarray] = None

    @property
    def initialized(self) -> bool:
        return self._initialized

    @property
    def vertex_count(self) -> int:
        return 0 if self._target is None else int(self._target.size // 3)

    def _snap(self, positions: np.ndarray, frame_index: int, now: float) -> None:
        self._target = positions.copy()
        self._display = positions.copy()
        self._velocity = np.zeros_like(positions)
        self._emitted = None  # force the first sample() to emit this pose
        self._last_packet_time = float(now)
        self._last_sample_time = float(now)
        self._last_frame_index = int(frame_index)
        self._initialized = True

    # ----------------------------------------------------------------- inputs
    def push(self, positions, frame_index: int, now: Optional[float] = None) -> bool:
        """Register a new solver packet. Returns True when state was reset/snapped."""
        arr = np.asarray(positions, dtype=np.float32).reshape(-1)
        if arr.size == 0 or arr.size % 3 != 0 or not np.all(np.isfinite(arr)):
            self.reset()
            return True
        now = time.perf_counter() if now is None else float(now)
        frame_index = int(frame_index)
        if not self._initialized or self._target is None or self._target.size != arr.size:
            self._snap(arr, frame_index, now)
            return True
        # Engine restarted / timeline scrubbed backwards: do not smear across it.
        if frame_index < self._last_frame_index:
            self._snap(arr, frame_index, now)
            return True
        dt = now - self._last_packet_time
        if dt <= 1e-5 or dt > 0.5:
            self._snap(arr, frame_index, now)
            return True
        delta = arr - self._target
        max_delta = float(np.max(np.abs(delta))) if delta.size else 0.0
        if max_delta > self.snap_distance:
            # Teleport / reset / huge scene edit: never interpolate through it.
            self._snap(arr, frame_index, now)
            return True
        if max_delta < self.settle_eps:
            raw_v = np.zeros_like(delta)
        else:
            raw_v = delta / float(max(dt, 0.004))
            speed = float(np.max(np.linalg.norm(raw_v.reshape(-1, 3), axis=1)))
            if speed > self.max_speed:
                raw_v *= self.max_speed / max(speed, 1e-9)
        gain = self.velocity_gain
        self._velocity = (raw_v * gain + self._velocity * (1.0 - gain)).astype(np.float32, copy=False)
        self._avg_interval = 0.8 * self._avg_interval + 0.2 * float(dt)
        self._target = arr.copy()
        self._last_packet_time = now
        self._last_frame_index = frame_index
        return False

    # ----------------------------------------------------------------- output
    def sample(self, now: Optional[float] = None):
        """Return the next display pose (flat float32) or None if unchanged."""
        if not self._initialized or self._target is None or self._display is None:
            return None
        now = time.perf_counter() if now is None else float(now)
        tick_dt = now - self._last_sample_time
        if tick_dt <= 0.0:
            tick_dt = 1.0 / 60.0
        tick_dt = min(max(tick_dt, 1e-4), 0.1)
        self._last_sample_time = now
        elapsed = max(0.0, now - self._last_packet_time)
        lead = min(elapsed, self.max_lead_s, self._avg_interval * 0.85)
        stale_after = max(self.max_lead_s, self._avg_interval * 1.4)
        if elapsed > stale_after:
            # No fresh packet arrived beyond normal jitter (engine paused,
            # delayed, or user released the grab): bleed the estimated
            # velocity to zero so the display settles on the exact last engine
            # pose instead of holding an extrapolated offset forever.
            decay = math.exp(-40.0 * min(tick_dt, 0.05))
            self._velocity = (self._velocity * decay).astype(np.float32, copy=False)
        predicted = self._target + self._velocity * float(lead)
        alpha = 1.0 - math.exp(-self.response * tick_dt)
        self._display += (predicted - self._display) * float(alpha)
        # Snap tiny residuals so an idle simulation stops issuing mesh updates.
        if float(np.max(np.abs(predicted - self._display))) < 2e-5:
            self._display = predicted.copy()
        if self._emitted is None or self._emitted.size != self._display.size:
            self._emitted = self._display.copy()
            return self._display.copy()
        if float(np.max(np.abs(self._display - self._emitted))) <= self.settle_eps:
            return None
        self._emitted = self._display.copy()
        return self._display.copy()

    def lead_seconds(self, now: Optional[float] = None) -> float:
        """Current prediction lead (diagnostic/testing)."""
        if not self._initialized:
            return 0.0
        now = time.perf_counter() if now is None else float(now)
        elapsed = max(0.0, now - self._last_packet_time)
        return float(min(elapsed, self.max_lead_s, self._avg_interval * 0.85))
