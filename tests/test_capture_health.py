"""Tests for the capture health tracker (screen -> Lumux delay)."""

from lumux.capture_health import CaptureHealth, previous_frame_delay_s

GST_CLOCK_TIME_NONE = 2**64 - 1
S = 1_000_000_000


class TestPreviousFrameDelay:
    """KWin stamps each buffer with the output's LAST presentation time,
    i.e. when the previous frame reached the screen (measured 2026-12-08:
    after a still period frames looked 1-18 s old yet arrived within ms).
    So frame N's delay = arrival(N) - pts(N+1)."""

    def test_healthy_previous_frame_is_not_late(self):
        # Previous frame arrived 5 ms after render and was presented 2 ms
        # later; the next frame carries that presentation time.
        assert previous_frame_delay_s(10 * S, 9 * S, 10 * S + 2_000_000) == 0.0

    def test_isolated_change_after_long_still_period_is_not_stale(self):
        # Next frame shows up 18 s later but carries the previous frame's
        # presentation time - the previous frame was not late at all.
        assert previous_frame_delay_s(10 * S, 9 * S, 10 * S + 1_000_000) == 0.0

    def test_backed_up_frames_report_the_real_delay(self):
        # Previous frame was shown at t=10 s but only reached Lumux at 15 s.
        assert previous_frame_delay_s(15 * S, 9 * S, 10 * S) == 5.0

    def test_no_presentation_between_frames_gives_none(self):
        # KWin records some frames back to back with no screen update in
        # between (e.g. the first two of a new session): both carry the same
        # PTS, which says nothing about when the previous frame was shown.
        # Measured 2026-12-08 after a reboot: the pair looked 15.14 s late.
        assert previous_frame_delay_s(25_140_000_000, 10 * S, 10 * S) is None

    def test_first_frame_has_no_delay(self):
        assert previous_frame_delay_s(None, None, 10 * S) is None

    def test_invalid_pts_gives_none(self):
        assert previous_frame_delay_s(10 * S, 9 * S, GST_CLOCK_TIME_NONE) is None
        assert previous_frame_delay_s(10 * S, 9 * S, None) is None

    def test_pts_from_another_clock_gives_none(self):
        assert previous_frame_delay_s(7200 * S, 0, 1) is None


class TestCaptureHealth:
    def make(self):
        return CaptureHealth(interval_s=60.0, stale_s=1.0, warn_every_s=60.0)

    def test_no_output_within_interval(self):
        h = self.make()
        assert h.record(0.03, now=100.0) == []
        assert h.record(0.03, now=159.0) == []

    def test_summary_after_interval(self):
        h = self.make()
        h.record(0.020, now=100.0)
        h.record(0.040, now=130.0)
        lines = h.record(0.030, now=160.0)
        assert len(lines) == 1
        line = lines[0]
        assert "3 frames in 60s" in line
        assert "median 30 ms" in line
        assert "max 40 ms" in line
        assert "stale 0" in line

    def test_summary_resets_window(self):
        h = self.make()
        h.record(0.5, now=100.0)
        h.record(0.5, now=160.0)
        lines = h.record(0.010, now=220.0)
        assert "1 frames in 60s" in lines[0]
        assert "max 10 ms" in lines[0]

    def test_stale_frame_warns_immediately_with_marker(self):
        h = self.make()
        lines = h.record(5.04, now=100.0)
        assert len(lines) == 1
        assert lines[0].startswith("Capture STALE")
        assert "5.04 s" in lines[0]

    def test_stale_warning_rate_limited(self):
        h = self.make()
        assert len(h.record(5.0, now=100.0)) == 1
        assert h.record(5.0, now=130.0) == []
        later = h.record(5.0, now=161.0)
        assert any(l.startswith("Capture STALE") for l in later)

    def test_stale_counted_in_summary(self):
        h = self.make()
        h.record(5.0, now=100.0)
        h.record(0.03, now=110.0)
        lines = h.record(0.03, now=160.0)
        summary = [l for l in lines if l.startswith("Capture health")][0]
        assert "stale 1" in summary
        assert "max 5000 ms" in summary

    def test_summary_reports_pipewire_clock_drift(self):
        h = self.make()
        h.set_clock_drift(-5.04)
        h.record(0.03, now=100.0)
        lines = h.record(0.03, now=160.0)
        assert "PipeWire clock drift -5.04 s" in lines[0]

    def test_summary_without_drift_measurement(self):
        h = self.make()
        h.record(0.03, now=100.0)
        lines = h.record(0.03, now=160.0)
        assert "drift" not in lines[0]

    def test_unknown_ages_counted_as_frames_only(self):
        h = self.make()
        h.record(None, now=100.0)
        lines = h.record(None, now=160.0)
        assert "2 frames in 60s" in lines[0]
        assert "delay n/a" in lines[0]


class TestPipelineClock:
    """The capture pipeline must not hold frames back to a clock.

    pipewiresrc syncs each buffer to the pipeline clock; when the clock is
    behind the buffers' timestamps every frame waits the difference
    (measured 2026-12-04: ~5 s). Modelled here with a frozen clock.
    """

    def _frames_received(self, detach_clock: bool) -> int:
        import gi
        gi.require_version("Gst", "1.0")
        gi.require_version("GstCheck", "1.0")
        from gi.repository import Gst, GstCheck

        from lumux.capture import detach_pipeline_clock

        Gst.init(None)
        pipeline = Gst.parse_launch(
            "videotestsrc is-live=true num-buffers=5 ! "
            "appsink name=sink sync=false drop=true max-buffers=1"
        )
        pipeline.use_clock(GstCheck.TestClock.new())  # never advances
        if detach_clock:
            detach_pipeline_clock(pipeline)
        sink = pipeline.get_by_name("sink")
        pipeline.set_state(Gst.State.PLAYING)
        received = 0
        try:
            while received < 5:
                if sink.try_pull_sample(Gst.SECOND // 2) is None:
                    break
                received += 1
        finally:
            pipeline.set_state(Gst.State.NULL)
        return received

    def test_lagging_clock_stalls_without_fix(self):
        # Control: proves the model reproduces the stall.
        assert self._frames_received(detach_clock=False) < 5

    def test_detached_clock_delivers_every_frame(self):
        assert self._frames_received(detach_clock=True) == 5
