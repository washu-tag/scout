"""Health endpoints, shutdown, metrics exposition and `main` wiring."""

import logging
import signal
import socket
import threading
import urllib.request
from pathlib import Path

import pytest

from scout_xnat_role_reconciler import health, main, shutdown
from scout_xnat_role_reconciler.metrics import Metrics, Snapshot
from scout_xnat_role_reconciler.model import AccountSyncMode, RoleMapping
from scout_xnat_role_reconciler.settings import ENV_PREFIX


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port: int, path: str) -> tuple[int, bytes, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as response:
            return response.status, response.read(), response.headers["Content-Type"]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers["Content-Type"]


class TestHealth:
    @pytest.fixture
    def server(self):
        state = {"ready": False, "boom": False}

        def metrics():
            if state["boom"]:
                raise RuntimeError("scrape failed")
            return b"m 1\n"

        port = free_port()
        srv = health.serve(port, ready=lambda: state["ready"], metrics=metrics)
        yield port, state
        srv.shutdown()

    def test_endpoints(self, server):
        port, state = server
        assert get(port, "/healthz")[:2] == (200, b"ok")
        assert get(port, "/readyz")[:2] == (503, b"no Keycloak check completed yet")
        state["ready"] = True
        assert get(port, "/readyz/")[:2] == (200, b"ready")
        assert get(port, "/metrics?x=1")[:2] == (200, b"m 1\n")
        assert get(port, "/nope")[0] == 404

    def test_metrics_failure_is_a_500(self, server, caplog):
        port, state = server
        state["boom"] = True
        assert get(port, "/metrics")[0] == 500
        assert "GET /metrics failed" in caplog.text

    def test_root_path(self, server):
        assert get(server[0], "/")[0] == 404

    def test_request_logging_is_debug(self, caplog):
        handler = health.Handler.__new__(health.Handler)
        with caplog.at_level(logging.DEBUG, logger="xnat-role-reconciler"):
            handler.log_message("%s", "hello")
        assert "http hello" in caplog.text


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


def test_scrape_during_publish():
    """A scrape reads one snapshot: its account gauges never mix two."""
    metrics = Metrics(["Administrator"], account_sync=True)
    stop = threading.Event()

    def publish():
        i = 0
        while not stop.is_set():
            i += 1
            metrics.snapshot = Snapshot(
                blocked={"no_profile": i}, oldest_blocked_age=float(i)
            )

    writer = threading.Thread(target=publish)
    writer.start()
    mixed = []
    try:
        for _ in range(1000):
            text = metrics.render().decode()
            values = {
                line.rpartition(" ")[2]
                for line in text.splitlines()
                if line.startswith(
                    (
                        'scout_xnat_role_reconciler_blocked_users{reason="no_profile"}',
                        "scout_xnat_role_reconciler_oldest_blocked_user_age_seconds ",
                    )
                )
            }
            if len(values) != 1:
                mixed.append(values)
    finally:
        stop.set()
        writer.join(timeout=10)
    assert (mixed, writer.is_alive()) == ([], False)


class TestMain:
    @pytest.mark.parametrize(
        ("value", "level", "unknown"),
        [
            ("debug", logging.DEBUG, None),
            ("10", logging.DEBUG, None),
            ("noisy", logging.INFO, "noisy"),
        ],
    )
    def test_resolve_log_level(self, value, level, unknown):
        assert main.resolve_log_level(value) == (level, unknown)

    def test_unknown_log_level_warns(self, monkeypatch, caplog):
        monkeypatch.setenv(f"{ENV_PREFIX}LOG_LEVEL", "noisy")
        main.configure_logging()
        assert "is not a log level" in caplog.text

    def test_package_version(self, monkeypatch):
        assert main.package_version() != ""
        monkeypatch.setattr(
            main,
            "version",
            lambda name: (_ for _ in ()).throw(main.PackageNotFoundError()),
        )
        assert main.package_version() == "unknown"

    @pytest.fixture
    def env(self, monkeypatch, tmp_path):
        secret, password = tmp_path / "secret", tmp_path / "password"
        secret.write_text("s")
        password.write_text("p")
        monkeypatch.setenv(f"{ENV_PREFIX}CLIENT_SECRET_FILE", str(secret))
        monkeypatch.setenv(f"{ENV_PREFIX}XNAT_PASSWORD_FILE", str(password))
        monkeypatch.setenv(f"{ENV_PREFIX}PORT", str(free_port()))
        monkeypatch.setattr(shutdown, "install", lambda: None)
        return {"secret": secret, "password": password, "monkeypatch": monkeypatch}

    @pytest.mark.parametrize(
        "problem",
        ["missing", "empty"],
        ids=["missing-client-secret", "empty-xnat-password"],
    )
    def test_secret_problems_exit(self, env, problem):
        if problem == "missing":
            env["secret"].unlink()
        else:
            env["password"].write_text("  ")
        with pytest.raises(SystemExit):
            main.main()

    def test_invalid_list_serves_and_never_checks(self, env, caplog):
        env["monkeypatch"].setenv(f"{ENV_PREFIX}MAPPINGS", "not json")
        env["monkeypatch"].setattr(
            main, "Worker", lambda *a: pytest.fail("worker built")
        )
        threading.Timer(0.2, shutdown.requested.set).start()
        assert main.main() == 0
        assert "event=config_invalid" in caplog.text

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "live"])
    def test_runs_the_worker_and_warns_about_tuning(self, env, caplog, dry_run):
        env["monkeypatch"].setenv(f"{ENV_PREFIX}CHECK_INTERVAL_SECONDS", "3")
        env["monkeypatch"].setenv(f"{ENV_PREFIX}DRY_RUN", str(dry_run).lower())
        env["monkeypatch"].setenv(
            f"{ENV_PREFIX}MAPPINGS",
            '[{"keycloak_group": "/scout-admin", "xnat_role": "Administrator"}]',
        )
        ran = []

        class Stub:
            ready = True

            def __init__(self, *args):
                ran.append(args)

            def run_forever(self):
                ran.append("ran")

        env["monkeypatch"].setattr(main, "Worker", Stub)
        assert main.main() == 0
        assert ran[-1] == "ran"
        mappings, worker_dry_run = ran[0][:2]
        assert mappings == (RoleMapping("/scout-admin", "Administrator"),)
        assert worker_dry_run is dry_run
        assert (
            "changed_tuning=XNAT_ROLE_RECONCILER_CHECK_INTERVAL_SECONDS" in caplog.text
        )
        assert "event=shutdown" in caplog.text

    def run_main(self, env, caplog, settings):
        """`main` with a stub Worker; the Worker's arguments and the start line."""
        for name, value in settings.items():
            env["monkeypatch"].setenv(f"{ENV_PREFIX}{name}", value)
        ran = []

        class Stub:
            def __init__(self, *args):
                ran.append(args)

            def run_forever(self):
                pass

        env["monkeypatch"].setattr(main, "Worker", Stub)
        caplog.set_level(logging.INFO, logger="xnat-role-reconciler")
        assert main.main() == 0
        start = [m for m in caplog.messages if m.startswith("event=start ")]
        return ran[0], start

    def test_off_mode_start_line_unchanged(self, env, caplog):
        _, start = self.run_main(env, caplog, {})
        assert start == [
            f"event=start version={main.package_version()} dry_run=false "
            "mappings=0 changed_tuning=none"
        ]

    @pytest.mark.parametrize(
        ("settings", "mode"),
        [
            pytest.param({}, AccountSyncMode.OFF, id="off-by-default"),
            pytest.param(
                {"ACCOUNT_SYNC_DRY_RUN": "true"},
                AccountSyncMode.OFF,
                id="dry-run-alone-is-off",
            ),
            pytest.param({"ACCOUNT_SYNC": "true"}, AccountSyncMode.LIVE, id="live"),
            pytest.param(
                {"ACCOUNT_SYNC": "true", "ACCOUNT_SYNC_DRY_RUN": "true"},
                AccountSyncMode.DRY_RUN,
                id="own-dry-run",
            ),
            pytest.param(
                {"ACCOUNT_SYNC": "true", "DRY_RUN": "true"},
                AccountSyncMode.DRY_RUN,
                id="global-dry-run",
            ),
        ],
    )
    def test_main_mode(self, env, caplog, settings, mode):
        args, start = self.run_main(env, caplog, settings)
        exported = "account_changes_total" in args[6].render().decode()
        field = f" account_sync={mode.value}"
        assert (args[7], exported, start[0].endswith(field)) == (
            mode,
            mode is not AccountSyncMode.OFF,
            mode is not AccountSyncMode.OFF,
        )

    def test_missing_secrets_helper(self, tmp_path):
        assert main.missing_secrets(str(tmp_path / "absent"))[0].endswith(
            "No such file or directory"
        )


def test_chart_contract_env_names_parse():
    """Every env name the chart sets is a known setting."""
    chart = (
        Path(__file__).parents[2]
        / "helm"
        / "xnat-role-reconciler"
        / "templates"
        / "deployment.yaml"
    )
    from scout_xnat_role_reconciler.settings import Settings

    names = {
        line.split("name:")[1].strip()
        for line in chart.read_text().splitlines()
        if ENV_PREFIX in line and "name:" in line
    }
    fields = {f"{ENV_PREFIX}{name.upper()}" for name in Settings.model_fields} | {
        f"{ENV_PREFIX}LOG_LEVEL"
    }
    required = {
        f"{ENV_PREFIX}{name}"
        for name in ("CLIENT_SECRET_FILE", "XNAT_PASSWORD_FILE", "MAPPINGS", "DRY_RUN")
    }
    assert required <= names <= fields
