"""Capture freshness tracking.

KWin stamps every screencast buffer with the output's last presentation time
(OutputScreenCastSource::clock() = renderLoop()->lastPresentationTimestamp()),
taken when the frame is recorded - that is when the PREVIOUS frame reached
the screen, not when this one was rendered. Comparing a frame's own PTS with
its arrival therefore overstates the delay by the gap to the previous frame:
after a still period a frame looks seconds old while arriving within ms.

What does measure the delay is pairing consecutive frames: frame N+1 carries
the time frame N was shown, so arrival(N) - pts(N+1) is how late frame N
reached Lumux - when the PTS advanced between them (see below). Healthy: ~0 (frames arrive before they are even presented).
A backed-up pipeline (2026-12-04: every frame held ~5 s by a clock wait)
shows the full delay.
"""

import statistics
from typing import List, Optional

_GST_CLOCK_TIME_NONE = 2**64 - 1
# Anything larger is not a CLOCK_MONOTONIC compositor timestamp.
_MAX_PLAUSIBLE_DELAY_S = 3600.0

STALE_MARKER = "Capture STALE"


def previous_frame_delay_s(
    prev_arrival_ns: Optional[int],
    prev_pts_ns: Optional[int],
    pts_ns: Optional[int],
) -> Optional[float]:
    """Delay of the previous frame, in seconds, from the next frame's PTS.

    ``prev_arrival_ns``: CLOCK_MONOTONIC time the previous frame reached
    Lumux; ``prev_pts_ns``/``pts_ns``: the previous and current frame's PTS.
    The current PTS is when the previous frame was presented - but only if
    the screen updated in between. KWin also records frames back to back
    with no presentation between them (e.g. the first two of a new session);
    those share a PTS that can be seconds old, so they give no measurement.

    Returns None when there is nothing to measure; never negative.
    """
    if prev_arrival_ns is None or pts_ns is None or pts_ns == _GST_CLOCK_TIME_NONE:
        return None
    if prev_pts_ns is not None and pts_ns <= prev_pts_ns:
        return None
    delay = (prev_arrival_ns - pts_ns) / 1e9
    if delay > _MAX_PLAUSIBLE_DELAY_S:
        return None
    return max(delay, 0.0)


class CaptureHealth:
    """Collects frame delays; returns log lines to print.

    record() returns a periodic one-line summary every ``interval_s`` and an
    immediate warning (starting with STALE_MARKER) when a frame is later
    than ``stale_s``, at most once per ``warn_every_s``.
    """

    def __init__(
        self,
        interval_s: float = 60.0,
        stale_s: float = 1.0,
        warn_every_s: float = 60.0,
    ):
        self.interval_s = interval_s
        self.stale_s = stale_s
        self.warn_every_s = warn_every_s
        self._window_start: Optional[float] = None
        self._frames = 0
        self._ages: List[float] = []
        self._stale = 0
        self._last_warn: Optional[float] = None
        self._clock_drift_s: Optional[float] = None

    def set_clock_drift(self, drift_s: Optional[float]) -> None:
        """Latest PipeWire-clock-minus-real-time change since capture start.

        Diagnostic only - the pipeline no longer syncs to that clock. It
        stayed at 0.00 s over 600+ logged minutes (2026-12-05..08), so drift
        was not what delayed frames; kept to catch it if that changes.
        """
        self._clock_drift_s = drift_s

    def record(self, age_s: Optional[float], now: float) -> List[str]:
        lines: List[str] = []
        if self._window_start is None:
            self._window_start = now

        self._frames += 1
        if age_s is not None:
            self._ages.append(age_s)
            if age_s > self.stale_s:
                self._stale += 1
                if (
                    self._last_warn is None
                    or now - self._last_warn >= self.warn_every_s
                ):
                    self._last_warn = now
                    lines.append(
                        f"{STALE_MARKER}: a frame reached Lumux {age_s:.2f} s "
                        "after it was on screen - lights are lagging the screen"
                    )

        elapsed = now - self._window_start
        if elapsed >= self.interval_s:
            lines.append(self._summary(elapsed))
            self._window_start = now
            self._frames = 0
            self._ages = []
            self._stale = 0
        return lines

    def _summary(self, elapsed: float) -> str:
        head = (
            f"Capture health: {self._frames} frames in {elapsed:.0f}s "
            f"({self._frames / elapsed:.1f}/s)"
        )
        if not self._ages:
            line = f"{head}, delay n/a"
        else:
            median_ms = statistics.median(self._ages) * 1000
            max_ms = max(self._ages) * 1000
            line = (
                f"{head}, delay median {median_ms:.0f} ms, "
                f"max {max_ms:.0f} ms, stale {self._stale}"
            )
        if self._clock_drift_s is not None:
            line += f", PipeWire clock drift {self._clock_drift_s:.2f} s"
        return line
