"""The Grafana alerts, the dashboard and the runbook name only what exists."""

import re
from pathlib import Path

import pytest

from prometheus_client.metrics import MetricWrapperBase

from scout_xnat_role_reconciler.metrics import (
    ACCOUNT_SYNC_CALLS,
    PREFIX,
    Metrics,
    Snapshot,
)
from scout_xnat_role_reconciler.model import BlockReason
from scout_xnat_role_reconciler.tuning import Tuning

ROOT = Path(__file__).parents[2]
ALERT_DIR = ROOT / "ansible/roles/grafana/templates/alerts"
ALERTS = sorted(ALERT_DIR.glob("xnat-role-reconciler-*-alert.json.j2"))
DASHBOARD = ROOT / "helm/xnat-role-reconciler/files/dashboard.json"
RUNBOOK = ROOT / "ansible/roles/xnat_role_reconciler/README.md"
SOURCE = Path(__file__).parents[1] / "src/scout_xnat_role_reconciler"
METRIC = re.compile(rf"\b{PREFIX}_[a-z_]+")
SELECTOR = re.compile(rf"\b({PREFIX}_[a-z_]+)\{{([^}}]*)\}}")
MATCHER = re.compile(r'(\w+)\s*(?:=~|!~|!=|=)\s*\\"([^"\\]*)\\"')
GROUPING = re.compile(r"\b(?:by|without)\s*\(([^)]*)\)")
UID = re.compile(r'"uid":\s*"([^"]+)"')
EXPR = re.compile(r'"expr":\s*"((?:[^"\\]|\\.)*)"')
THRESHOLD = re.compile(
    r'"evaluator":\s*\{\s*"params":\s*\[([^\]]*)\],\s*"type":\s*"gt"'
)
FOR = re.compile(r'"for":\s*"([^"]+)"')
# Added by Prometheus's scrape configuration, not by the reconciler.
TARGET_LABELS = {"namespace"}
SUFFIXES = {
    "counter": ("_total",),
    "histogram": ("_bucket", "_sum", "_count"),
    "gauge": ("",),
}


ACCOUNT_SYNC_FAMILIES = {
    f"{PREFIX}_{name}"
    for name in (
        "account_changes_total",
        "account_change_failures_total",
        "blocked_users",
        "oldest_blocked_user_age_seconds",
        "oldest_due_disable_age_seconds",
        "planned_account_changes",
        "approval_group_unavailable",
    )
}
ACCOUNT_SYNC_SNAPSHOT = Snapshot(
    last_check_success=1.0,
    blocked={"no_profile": 1},
    oldest_blocked_age=1.0,
    oldest_due_disable_age=1.0,
    planned_accounts={"create": 1},
    approval_groups_unread=("/scout-user",),
)


def exported() -> set[str]:
    metrics = Metrics(["Administrator"], account_sync=True)
    metrics.snapshot = Snapshot(last_check_success=1.0)
    return {
        family.name + suffix
        for family in metrics.registry.collect()
        for suffix in SUFFIXES[family.type]
    }


def exported_labels() -> dict[str, set[str]]:
    metrics = Metrics(["Administrator"], account_sync=True)
    metrics.snapshot = Snapshot(last_check_success=1.0)
    labels = {}
    for wrapper in vars(metrics).values():
        if isinstance(wrapper, MetricWrapperBase):
            labels[wrapper._name] = set(wrapper._labelnames)
    for family in metrics.registry.collect():
        names = labels.setdefault(family.name, set(getattr(family, "_labelnames", ())))
        if family.type == "histogram":
            names.add("le")
    return {
        family_name + suffix: names | TARGET_LABELS
        for family_name, names in labels.items()
        for suffix in ("", "_total", "_bucket", "_sum", "_count")
    }


def string_literals() -> set[str]:
    return {
        value
        for path in SOURCE.glob("*.py")
        for value in re.findall(r'"([^"\\]*)"', path.read_text())
    }


def test_alerts_and_dashboard_filter_and_group_only_by_exported_labels():
    labels = exported_labels()
    literals = string_literals()
    for path in [*ALERTS, DASHBOARD]:
        for expr in EXPR.findall(path.read_text()):
            selected = SELECTOR.findall(expr)
            assert len(selected) == len(METRIC.findall(expr)), (path.name, expr)
            for metric, matchers in selected:
                for name, value in MATCHER.findall(matchers):
                    assert name in labels[metric], (path.name, metric, name)
                    if "[%" not in value and "$" not in value:
                        assert value in literals, (path.name, metric, name, value)
            for grouping in GROUPING.findall(expr):
                for name in filter(None, (n.strip() for n in grouping.split(","))):
                    for metric, _ in selected:
                        assert name in labels[metric], (path.name, metric, name)


def test_backoff_and_credentials_rejected_export_both_services_when_clear():
    metrics = Metrics(["Administrator"])
    metrics.snapshot = Snapshot()
    series = {
        (sample.name, sample.labels.get("service"), sample.value)
        for family in metrics.registry.collect()
        for sample in family.samples
        if sample.name in (f"{PREFIX}_backoff", f"{PREFIX}_credentials_rejected")
    }
    assert series == {
        (f"{PREFIX}_{name}", service, 0.0)
        for name in ("backoff", "credentials_rejected")
        for service in ("keycloak", "xnat")
    }


def test_alert_files():
    assert len(ALERTS) == 17


def test_alert_uids_fit_grafanas_limit():
    # Grafana refuses to provision a rule whose UID is longer than 40 characters.
    uids = {u for path in ALERTS for u in UID.findall(path.read_text())}
    assert {u for u in uids if len(u) > 40} == set()


def series(account_sync: bool) -> set[tuple[str, tuple]]:
    metrics = Metrics(["Administrator"], account_sync=account_sync)
    metrics.snapshot = ACCOUNT_SYNC_SNAPSHOT
    return {
        (sample.name, tuple(sorted(sample.labels.items())))
        for family in metrics.registry.collect()
        for sample in family.samples
        if not sample.name.endswith("_created")
    }


def test_off_mode_exports_no_new_series():
    on, off = series(True), series(False)
    new = {
        (name, labels)
        for name, labels in on
        if name in ACCOUNT_SYNC_FAMILIES
        or dict(labels).get("call") in ACCOUNT_SYNC_CALLS
    }
    assert {name for name, _ in new} >= ACCOUNT_SYNC_FAMILIES
    assert off == on - new


def test_alerts_and_dashboard_query_only_exported_metrics():
    names = exported()
    for path in [*ALERTS, DASHBOARD]:
        used = set(METRIC.findall(path.read_text()))
        assert used <= names, (path.name, used - names)


def test_every_alert_names_one_existing_runbook_section():
    headings = set(re.findall(r"^### (.+)$", RUNBOOK.read_text(), re.MULTILINE))
    sections = []
    for path in ALERTS:
        named = re.findall(r'section \\"([^"\\]+)\\"', path.read_text())
        assert len(named) == 1, path.name
        assert named[0] in headings, (path.name, named[0])
        sections.append(named[0])
    assert len(set(sections)) == len(ALERTS)


def test_blocked_user_runbook_lists_each_block_reason_once():
    section = re.search(
        r"^### A13 Blocked user$(.*?)^### ", RUNBOOK.read_text(), re.M | re.S
    )
    listed = re.findall(r"^- `(\w+)`:", section.group(1), re.M)
    assert sorted(listed) == sorted(reason.value for reason in BlockReason)


FAILURE_WINDOW = f"[{int(Tuning.account_failure_window // 60)}m]"


@pytest.mark.parametrize(
    "name, threshold, wait, expr_parts",
    [
        pytest.param(
            "blocked-user",
            3600.0,
            "0s",
            ("oldest_blocked_user_age_seconds",),
            id="S54-blocked-user-one-hour",
        ),
        pytest.param(
            "approval-group",
            0.0,
            "5m",
            ("approval_group_unavailable",),
            id="S77-approval-group-five-minutes",
        ),
        pytest.param(
            "account-dry-run-planned",
            258.5,
            "0s",
            ("planned_account_changes", "[24h:5m]"),
            id="S91-dry-run-planned-90-percent-of-24h",
        ),
        pytest.param(
            "account-change-failing",
            Tuning.account_failures_before_block - 0.5,
            "0s",
            ("sum by (action)", "account_change_failures_total", FAILURE_WINDOW),
            id="S127-change-failing-3-in-30-minutes",
        ),
    ],
)
def test_account_sync_alert_rule(name, threshold, wait, expr_parts):
    text = (ALERT_DIR / f"xnat-role-reconciler-{name}-alert.json.j2").read_text()
    assert [float(v) for v in THRESHOLD.findall(text)] == [threshold]
    assert FOR.findall(text) == [wait]
    (expr,) = EXPR.findall(text)
    for part in expr_parts:
        assert part in expr, part


def test_runbook_tells_admins_to_offboard_not_delete():
    (row,) = re.findall(
        r"^\| Remove a person for good \|.*$", RUNBOOK.read_text(), re.M
    )
    assert "Offboard the user" in row
    assert "never delete the Keycloak user" in row


def test_alerts_and_dashboard_filter_by_the_charts_container_name():
    deployment = (
        ROOT / "helm/xnat-role-reconciler/templates/deployment.yaml"
    ).read_text()
    containers = set(
        re.findall(r"^\s+containers:\s*\n\s+- name: (\S+)", deployment, re.M)
    )
    assert containers == {"reconciler"}
    filtered = [
        (path.name, name)
        for path in [*ALERTS, DASHBOARD]
        for name in re.findall(r'container=\\"([^"\\]*)\\"', path.read_text())
    ]
    assert len(filtered) == 3
    for path_name, name in filtered:
        assert name in containers, (path_name, name)


ACCOUNT_SYNC_EVENTS = (
    "account_created",
    "account_disabled",
    "account_enabled",
    "account_verified",
    "account_blocked",
    "account_planned",
    "account_change_failed",
    "account_change_dropped",
    "approval_group_unavailable",
    "profiles_read_failed",
)


@pytest.mark.parametrize("name", ACCOUNT_SYNC_EVENTS)
def test_dashboard_log_panel_shows_account_sync_events(name):
    (listed,) = re.findall(r"event=\(([^)]*)\)", DASHBOARD.read_text())
    assert name in listed.split("|")
