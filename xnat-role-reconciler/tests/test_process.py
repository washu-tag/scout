"""Health endpoints, shutdown, metrics exposition and `main` wiring."""

import signal

from scout_xnat_role_reconciler import shutdown
from scout_xnat_role_reconciler.metrics import Metrics, Snapshot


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


def test_metrics_render_and_precreated_series():
    metrics = Metrics(["Administrator"])
    text = metrics.render().decode()
    assert (
        'scout_xnat_role_reconciler_changes_total{action="remove",role="Administrator"} 0.0'
        in text
    )
    assert (
        'scout_xnat_role_reconciler_change_failures_total{action="grant",reason="not_confirmed",role="Administrator"} 0.0'
        in text
    )
    assert "scout_xnat_role_reconciler_up 1.0" in text
    assert "last_check_success_timestamp_seconds" not in text
    metrics.observe_request("xnat", "holders", 0.5)
    assert (
        'scout_xnat_role_reconciler_request_duration_seconds_count{call="holders",service="xnat"} 1.0'
        in metrics.render().decode()
    )
    metrics.observe_request("xnat", "logins", 0.2)
    metrics.snapshot = Snapshot(last_check_success=5.0, backoff={"xnat": True})
    text = metrics.render().decode()
    assert "scout_xnat_role_reconciler_last_check_success_timestamp_seconds 5.0" in text
    assert 'scout_xnat_role_reconciler_backoff{service="xnat"} 1.0' in text
    assert 'scout_xnat_role_reconciler_backoff{service="keycloak"} 0.0' in text
