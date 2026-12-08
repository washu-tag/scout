"""The Grafana alerts, the dashboard and the runbook name only what exists."""

import re
from pathlib import Path

from prometheus_client.metrics import MetricWrapperBase

from scout_xnat_role_reconciler.metrics import PREFIX, Metrics, Snapshot

ROOT = Path(__file__).parents[2]
ALERTS = sorted(
    (ROOT / "ansible/roles/grafana/templates/alerts").glob(
        "xnat-role-reconciler-*-alert.json.j2"
    )
)
DASHBOARD = ROOT / "helm/xnat-role-reconciler/files/dashboard.json"
RUNBOOK = ROOT / "ansible/roles/xnat_role_reconciler/README.md"
SOURCE = Path(__file__).parents[1] / "src/scout_xnat_role_reconciler"
METRIC = re.compile(rf"\b{PREFIX}_[a-z_]+")
SELECTOR = re.compile(rf"\b({PREFIX}_[a-z_]+)\{{([^}}]*)\}}")
MATCHER = re.compile(r'(\w+)\s*(?:=~|!~|!=|=)\s*\\"([^"\\]*)\\"')
GROUPING = re.compile(r"\b(?:by|without)\s*\(([^)]*)\)")
EXPR = re.compile(r'"expr":\s*"((?:[^"\\]|\\.)*)"')
# Added by Prometheus's scrape configuration, not by the reconciler.
TARGET_LABELS = {"namespace"}
SUFFIXES = {
    "counter": ("_total",),
    "histogram": ("_bucket", "_sum", "_count"),
    "gauge": ("",),
}


def exported() -> set[str]:
    metrics = Metrics(["Administrator"])
    metrics.snapshot = Snapshot(last_check_success=1.0)
    return {
        family.name + suffix
        for family in metrics.registry.collect()
        for suffix in SUFFIXES[family.type]
    }


def exported_labels() -> dict[str, set[str]]:
    metrics = Metrics(["Administrator"])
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


def test_twelve_alert_files():
    assert len(ALERTS) == 12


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
