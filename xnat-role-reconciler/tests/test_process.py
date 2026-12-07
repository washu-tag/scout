"""Health endpoints, shutdown, metrics exposition and `main` wiring."""

import signal

from scout_xnat_role_reconciler import shutdown


class TestShutdown:
    def test_first_signal_requests_a_stop(self, monkeypatch):
        installed = {}
        monkeypatch.setattr(
            signal,
            "signal",
            lambda number, handler: installed.setdefault(number, handler),
        )
        shutdown.install()
        installed[signal.SIGTERM](signal.SIGTERM, None)
        assert shutdown.requested.is_set()
        assert shutdown.sleep(5) is False

    def test_second_signal_falls_back_to_the_default(self, monkeypatch):
        raised = []
        monkeypatch.setattr(signal, "signal", lambda number, handler: None)
        monkeypatch.setattr(signal, "raise_signal", raised.append)
        shutdown.requested.set()
        shutdown._request(signal.SIGINT, None)
        assert raised == [signal.SIGINT]

    def test_sleep_and_system_clock(self):
        clock = shutdown.SystemClock()
        assert clock.sleep(-1) is True
        assert clock.now() <= clock.now() and clock.wall() > 1e9
