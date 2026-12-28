"""Charts that show the platform's or the site's name render one within the rule, trimmed,
and refuse one outside it (ansible/roles/scout_common/tasks/site_names.yaml)."""

import subprocess

import pytest
import yaml

LAUNCHPAD = {"catalog": {"discovery": {"image": {"tag": "test"}}}}
# chart, value, values the chart needs, and how the name shows in the render
CASES = [
    ("helm/launchpad", "productName", LAUNCHPAD, 'value: "{}"'),
    ("helm/launchpad", "scoutEnv", LAUNCHPAD, 'value: "{}"'),
    ("helm/keycloak-config-cli", "productName", {}, '"displayName": "{}"'),
    ("helm/keycloak-config-cli", "siteName", {}, '"name": "Accept {} Terms of Use"'),
    ("helm/report-viewer", "productName", {}, 'value: "{}"'),
]
RULE = "may hold only ASCII letters, digits, spaces and . , - ( )"


def render(tmp_path, chart, values):
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values))
    return subprocess.run(
        ["helm", "template", "t", chart, "-f", str(path)],
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("chart,key,base,shown", CASES)
@pytest.mark.parametrize("name", ["XNAT", "Example Imaging", "Site (Synthetic)"])
def test_name_within_the_rule_renders_trimmed(tmp_path, chart, key, base, shown, name):
    result = render(tmp_path, chart, {**base, key: f" {name} "})
    assert result.returncode == 0, result.stderr
    assert shown.format(name) in result.stdout


@pytest.mark.parametrize("chart,key,base,shown", CASES)
@pytest.mark.parametrize(
    "name", ["Dr. Smith's Lab", "$(KEYCLOAK_CLIENT_SECRET)", "{{.Title}}", "A" * 65]
)
def test_name_outside_the_rule_fails(tmp_path, chart, key, base, shown, name):
    result = render(tmp_path, chart, {**base, key: name})
    assert result.returncode != 0
    assert f"{key} {RULE}" in result.stderr
