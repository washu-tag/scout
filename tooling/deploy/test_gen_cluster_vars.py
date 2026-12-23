"""Tests for gen_cluster_vars: derived-value parity + fail-closed key coverage."""

import json
import re
from pathlib import Path

import pytest
import yaml

import ansible_render as ar
from gen_cluster_vars import (
    DOUBLE_QUOTED,
    XNAT_SITE_ID,
    bad_site_names,
    build,
    check,
    component_list,
    component_names,
    component_requires,
    derive,
    load_required,
    load_rules,
    main,
    render_configmap,
    unquotable,
)

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "cluster-vars.values.json"
REQUIRED = HERE.parents[1] / "deploy" / "required-vars.txt"


@pytest.fixture
def values():
    return json.loads(FIXTURE.read_text())


@pytest.fixture
def required():
    return load_required(REQUIRED)


def test_sizing_computations_exact(values):
    """The 2 jvm_memory_to_k8s sizings, to exact strings."""
    d = derive(values)
    # hl7_transformer_spark_memory=1G: request x1, limit x4
    assert d["hl7_transformer_memory_request"] == "1Gi"
    assert d["hl7_transformer_memory_limit"] == "4Gi"


def test_nested_flattenings_exact(values):
    """The 17 nested flattenings (9 postgres_parameters + 4 postgres_resources
    + 4 hl7log_extractor_resources), to exact strings."""
    d = derive(values)
    assert d["postgres_max_connections"] == "100"
    assert d["postgres_shared_buffers"] == "256MB"
    assert d["postgres_effective_cache_size"] == "1GB"
    assert d["postgres_maintenance_work_mem"] == "64MB"
    assert d["postgres_wal_buffers"] == "4MB"
    assert d["postgres_default_statistics_target"] == "100"
    assert d["postgres_work_mem"] == "4MB"
    assert d["postgres_min_wal_size"] == "1GB"
    assert d["postgres_max_wal_size"] == "4GB"

    assert d["postgres_cpu_request"] == "250m"
    assert d["postgres_cpu_limit"] == "2"
    assert d["postgres_memory_request"] == "1Gi"
    assert d["postgres_memory_limit"] == "2Gi"

    assert d["hl7log_extractor_resources_requests_cpu"] == "100m"
    assert d["hl7log_extractor_resources_requests_memory"] == "1Gi"
    assert d["hl7log_extractor_resources_limits_cpu"] == "2"
    assert d["hl7log_extractor_resources_limits_memory"] == "2Gi"


def test_string_composites_exact(values):
    """The 8 string composites, reproduced from the Ansible definitions."""
    d = derive(values)
    assert d["hive_metastore_endpoint"] == "thrift://hive-metastore.scout-data:9083"
    assert (
        d["hive_metastore_endpoint_readonly"]
        == "thrift://hive-metastore-readonly.scout-data:9083"
    )
    assert d["delta_lake_path"] == "s3a://lake/delta"
    assert d["scratch_path"] == "s3://scratch"
    assert d["hl7_path"] == "s3://lake/hl7"
    assert d["keycloak_realm_url"] == "https://keycloak.scout.example.edu/realms/scout"
    assert d["keycloak_internal_url"] == "http://keycloak-service.scout-core:8080"
    assert d["trino_rw_endpoint_host"] == "trino-rw.scout-extractor"


def test_output_key_set_equals_required_vars(values, required):
    """Fail-closed contract: built data key set == required-vars.txt EXACTLY."""
    data = build(values, required)
    missing, extra = check(data, required)
    assert missing == [], "declared but not produced: {}".format(missing)
    assert extra == [], "produced but not declared: {}".format(extra)
    assert set(data) == set(required)


@pytest.mark.parametrize(
    "repository,tag",
    [
        (None, None),
        (
            "registry.example.test:5000/scout/apache/superset",
            "dockerize@sha256:" + "a" * 64,
        ),
    ],
)
def test_superset_init_image_defaults_and_overrides(values, required, repository, tag):
    values.pop("superset_init_image_repository", None)
    values.pop("superset_init_image_tag", None)
    if repository is not None:
        values.update(
            superset_init_image_repository=repository, superset_init_image_tag=tag
        )
    data = build(values, required)
    assert data["superset_init_image_repository"] == (repository or "apache/superset")
    assert data["superset_init_image_tag"] == (tag or "dockerize")
    assert check(data, required) == ([], [])


def test_valkey_endpoints_default_to_the_in_cluster_services(values, required):
    """On-prem (ADR 0050): no site override renders today's in-cluster URLs."""
    for key in ("valkey_host", "valkey_cache_host", "valkey_scheme"):
        values.pop(key, None)
    data = build(values, required)
    assert data["valkey_host"] == "valkey.scout-core"
    assert data["valkey_cache_host"] == "valkey-cache.scout-core"
    assert data["valkey_scheme"] == "redis"
    assert check(data, required) == ([], [])


def test_valkey_endpoints_take_site_overrides(values, required):
    """aws (ADR 0050): a site points both endpoints at ElastiCache over rediss."""
    values.update(
        valkey_host="main.abc123.use1.cache.amazonaws.com",
        valkey_cache_host="cache.abc123.use1.cache.amazonaws.com",
        valkey_scheme="rediss",
    )
    data = build(values, required)
    assert data["valkey_host"] == "main.abc123.use1.cache.amazonaws.com"
    assert data["valkey_cache_host"] == "cache.abc123.use1.cache.amazonaws.com"
    assert data["valkey_scheme"] == "rediss"


def test_rendered_configmap_keys_match_required(values, required, tmp_path):
    """End-to-end via main(): the emitted ConfigMap data keys == required-vars."""
    out = tmp_path / "cluster-vars.yaml"
    main(
        [
            "--values",
            str(FIXTURE),
            "--required-vars",
            str(REQUIRED),
            "-o",
            str(out),
        ]
    )
    text = out.read_text()
    assert "kind: ConfigMap" in text
    assert "name: cluster-vars" in text
    # split on the standalone data: line, not the "data:" inside "metadata:"
    body = text.split("\ndata:\n", 1)[1]
    keys = set(re.findall(r"^  ([A-Za-z0-9_]+):", body, re.MULTILINE))
    assert keys == set(required)


def test_missing_input_fails_closed(values, required):
    """A site values file missing a required direct var must not render partial."""
    broken = dict(values)
    del broken["server_hostname"]  # a keycloak_realm_url derivation input -> KeyError
    with pytest.raises(KeyError):
        build(broken, required)


def test_missing_direct_var_reported(values, required):
    """A required var that is neither derived nor in the input is reported missing."""
    broken = dict(values)
    del broken["timezone"]  # plain pass-through required var
    data = build(broken, required)
    missing, extra = check(data, required)
    assert "timezone" in missing


def test_a_list_is_comma_separated(values, required):
    """An Ansible-shaped list, which the charts take comma-separated."""
    views = ["patient_id_links", "other_view"]
    data = build(
        dict(values, keycloak_fragment_reconciler_offered_app_views=views), required
    )
    assert (
        data["keycloak_fragment_reconciler_offered_app_views"]
        == "patient_id_links,other_view"
    )


def test_double_quoted_matches_the_bases():
    """DOUBLE_QUOTED lists exactly the keys the deploy/ bases wrap in ${dq}."""
    wrapped = set()
    for f in REQUIRED.parent.rglob("*.yaml"):
        wrapped |= set(re.findall(r"\$\{dq\}\$\{([A-Za-z0-9_]+)", f.read_text()))
    assert wrapped == set(DOUBLE_QUOTED)


def test_yaml_significant_free_text_allowed(values, required):
    data = build(dict(values, deployer_name="Children's: #1 & 'more'"), required)
    assert unquotable(data) == []


@pytest.mark.parametrize("value", ['Say "hi"', "back\\slash", "two\nlines"])
def test_unquotable_free_text_fails_closed(values, tmp_path, value):
    src = tmp_path / "values.json"
    src.write_text(json.dumps(dict(values, launchpad_imaging_group_title=value)))
    out = tmp_path / "cluster-vars.yaml"
    with pytest.raises(SystemExit):
        main(["--values", str(src), "--required-vars", str(REQUIRED), "-o", str(out)])
    assert not out.exists()


def test_omitted_later_settings_take_their_defaults(values, required):
    del values["product_name"], values["launchpad_show_developer_credit"]
    data = build(values, required)
    assert data["product_name"] == "XNAT"
    assert data["launchpad_show_developer_credit"] == "true"
    assert check(data, required) == ([], [])


@pytest.mark.parametrize("name", ["XNAT", "Example Imaging", "Site (Synthetic)"])
def test_site_names_within_the_rule_pass(values, required, name):
    data = build(dict(values, product_name=name, scout_env=name), required)
    assert (data["product_name"], data["scout_env"]) == (name, name)
    assert bad_site_names(data) == []


def test_site_names_are_trimmed_and_a_blank_product_name_is_xnat(values, required):
    data = build(
        dict(values, product_name="  ", scout_env=" Site (Synthetic) "), required
    )
    assert data["product_name"] == "XNAT"
    assert data["scout_env"] == "Site (Synthetic)"
    assert build(dict(values, scout_env=""), required)["scout_env"] == ""


@pytest.mark.parametrize("key", ["product_name", "scout_env"])
@pytest.mark.parametrize(
    "name",
    [
        "Dr. Smith's Lab",
        "$(KEYCLOAK_CLIENT_SECRET)",
        "<b>Lab</b>",
        "{{.Title}}",
        "A" * 65,
    ],
)
def test_site_names_outside_the_rule_fail_closed(values, tmp_path, key, name):
    src = tmp_path / "values.json"
    src.write_text(json.dumps(dict(values, **{key: name})))
    out = tmp_path / "cluster-vars.yaml"
    with pytest.raises(SystemExit):
        main(["--values", str(src), "--required-vars", str(REQUIRED), "-o", str(out)])
    assert not out.exists()


def test_a_component_adds_its_vars_with_the_ansible_role_defaults(values, required):
    path = component_list(REQUIRED, "xnat")
    xnat, rules = load_required(path), load_rules(path)
    assert "xnat_namespace" not in build(values, required)
    data = build(values, required + xnat, rules)
    assert check(data, required + xnat) == ([], [])
    role, common = ar.defaults("xnat"), ar.defaults("scout_common")
    resources, params = (
        role["xnat_postgres_resources_default"],
        role["xnat_postgres_parameters"],
    )
    want = {
        "xnat_namespace": common["xnat_namespace"],
        "xnat_admin_email": "admin@" + values["server_hostname"],
        "xnat_smtp_enabled": str(role["xnat_smtp_enabled"]).lower(),
        "xnat_postgres_cpu_request": resources["requests"]["cpu"],
        "xnat_postgres_cpu_limit": str(resources["limits"]["cpu"]),
        "xnat_postgres_memory_request": resources["requests"]["memory"],
        "xnat_postgres_memory_limit": resources["limits"]["memory"],
        "xnat_postgres_max_connections": params["max_connections"],
        "xnat_postgres_shared_buffers": params["shared_buffers"],
    }
    for key in xnat:
        if key in role and key not in want:
            want[key] = str(role[key])
    assert {k: data[k] for k in want} == want
    # GitOps-only: the realm flag, and the xnat-setup Job's rerun knob.
    assert data["xnat_setup_revision"] == "1"
    assert set(want) == set(xnat) - {"keycloak_enable_xnat", "xnat_setup_revision"}


def test_the_gpu_and_data_generator_defaults_are_the_roles(values, required):
    def defaults(path):
        cm = yaml.safe_load((REQUIRED.parent / "base" / path).read_text())
        return yaml.safe_load(cm["data"]["values.yaml"])

    gpu = ar.defaults("gpu-operator")["gpu_operator_values"]
    assert defaults("gpu-operator/defaults.yaml") == gpu
    role = ar.defaults("data-generator")
    want = {
        "replicaCount": role["data_generator_replicas"],
        "resources": role["data_generator_resources_default"],
        "javaToolOptions": role["data_generator_java_tool_opts"],
        "volumes": [
            {"name": "data", "hostPath": {"path": "${data_generator_workspace}"}},
            {"name": "output", "hostPath": {"path": "${data_generator_output}"}},
        ],
    }
    assert defaults("data-generator/defaults.yaml") == want


@pytest.mark.parametrize(
    "component, role_name",
    [
        ("hl7-listener", "hl7-listener"),
        ("data-explorer", "data_explorer"),
        ("data-generator", "data-generator"),
    ],
)
def test_component_cluster_var_defaults_are_the_roles(
    values, required, component, role_name
):
    path = component_list(REQUIRED, component)
    own = load_required(path)
    data = build(values, required + own, load_rules(path))
    assert check(data, required + own) == ([], [])
    role = ar.defaults(role_name)
    assert {k: data[k] for k in own} == {k: str(role[k]) for k in own}


def test_the_hl7_listener_defaults_are_the_roles():
    cm = yaml.safe_load(
        (REQUIRED.parent / "base/hl7-listener/listener/defaults.yaml").read_text()
    )
    ours = yaml.safe_load(cm["data"]["values.yaml"])
    role = ar.defaults("hl7-listener")

    def resources(prefix):
        return {
            "requests": {
                "cpu": role[prefix + "_cpu_request"],
                "memory": role[prefix + "_memory_request"],
            },
            "limits": {
                "cpu": role[prefix + "_cpu_limit"],
                "memory": role[prefix + "_memory_limit"],
            },
        }

    assert ours == {
        "listener": {
            "port": role["hl7_listener_port"],
            "service": {
                "type": role["hl7_listener_service_type"],
                "nodePort": role["hl7_listener_node_port"],
            },
            "resources": resources("hl7_listener"),
        },
        "batcher": {
            "enabled": role["hl7_batcher_enabled"],
            "maxPollRecords": role["hl7_batcher_max_poll_records"],
            "pollTimeoutMs": role["hl7_batcher_poll_timeout_ms"],
            "batchingIntervalMs": role["hl7_batcher_batching_interval_ms"],
            "resources": resources("hl7_batcher"),
        },
        "testSender": {
            "enabled": role["hl7_test_sender_enabled"],
            "period": role["hl7_test_sender_period"],
            "resources": resources("hl7_test_sender"),
        },
    }


def test_component_option_adds_its_list_and_its_rules_hold(values, tmp_path):
    src = tmp_path / "values.json"
    out = tmp_path / "cluster-vars.yaml"
    args = ["--values", str(src), "--required-vars", str(REQUIRED), "-o", str(out)]
    src.write_text(
        json.dumps(dict(values, keycloak_enable_xnat="true", xnat_site_id="SCOUT"))
    )
    main(args + ["--component", "xnat"])
    assert 'xnat_site_id: "SCOUT"' in out.read_text()
    with pytest.raises(SystemExit, match="no component nope"):
        main(args + ["--component", "nope"])
    # A folder inside a component is not a component.
    with pytest.raises(SystemExit, match="no component xnat/on-prem"):
        main(args + ["--component", "xnat/on-prem"])
    # The realm's XNAT clients come with the flag.
    src.write_text(json.dumps(dict(values, keycloak_enable_xnat="false")))
    with pytest.raises(SystemExit):
        main(args + ["--component", "xnat"])


@pytest.mark.parametrize("site_id", ["WashU XNAT", "1XNAT", "X" * 25, "XNAT-1"])
def test_xnat_site_ids_outside_the_roles_rule_fail_closed(values, tmp_path, site_id):
    src = tmp_path / "values.json"
    src.write_text(
        json.dumps(dict(values, keycloak_enable_xnat="true", xnat_site_id=site_id))
    )
    with pytest.raises(SystemExit):
        main(
            ["--values", str(src), "--required-vars", str(REQUIRED)]
            + ["--component", "xnat", "-o", str(tmp_path / "out.yaml")]
        )


def test_the_xnat_site_id_rule_is_the_roles():
    tasks = yaml.safe_load((ar.ROLES / "xnat" / "tasks" / "deploy.yaml").read_text())
    check = next(t for t in tasks if t.get("name") == "Validate the site ID")
    (that,) = check["ansible.builtin.assert"]["that"]
    assert "match('^{}$')".format(XNAT_SITE_ID.pattern) in that


def test_a_component_needs_the_components_it_requires(values, tmp_path):
    src = tmp_path / "values.json"
    out = tmp_path / "cluster-vars.yaml"
    args = ["--values", str(src), "--required-vars", str(REQUIRED), "-o", str(out)]
    src.write_text(json.dumps(dict(values, keycloak_enable_xnat="true")))
    with pytest.raises(SystemExit):
        main(args + ["--component", "data-explorer"])
    assert not out.exists()
    main(args + ["--component", "xnat", "--component", "data-explorer"])
    assert 'data_explorer_namespace: "data-explorer"' in out.read_text()


def test_every_required_component_exists():
    names = set(component_names(REQUIRED))
    for name in names:
        assert set(component_requires(REQUIRED, name)) <= names - {name}, name
    assert component_requires(REQUIRED, "data-explorer") == ["xnat"]
    assert component_requires(REQUIRED, "xnat") == []


def test_data_explorer_site_values_default_to_the_roles():
    # The settings a site sets in data-explorer-site-values are left at the chart's
    # defaults, which must stay the role's.
    chart = yaml.safe_load(
        (REQUIRED.parents[1] / "helm/data-explorer/values.yaml").read_text()
    )
    role = ar.defaults("data_explorer")
    for dotted, key in {
        "subdomain": "subdomain",
        "llm.url": "llm_url",
        "llm.model": "llm_model",
        "llm.api": "llm_api",
        "downloads.show": "show_downloads",
        "inactiveProjects.mergeSubjectsByLabel": "merge_inactive_subjects",
        "maxJsonBytes": "max_json_bytes",
        "resources": "resources_default",
    }.items():
        value = chart
        for part in dotted.split("."):
            value = value[part]
        assert value == role["data_explorer_" + key], dotted


def test_component_rules_parse_fail_closed(tmp_path):
    bad = tmp_path / "required-vars.txt"
    bad.write_text("a\nb default=x y\nc must=true\nd sometimes\n")
    with pytest.raises(ValueError, match="d: unknown rule sometimes"):
        load_rules(bad)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
