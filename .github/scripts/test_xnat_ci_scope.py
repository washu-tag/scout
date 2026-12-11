"""On a pull request smoke-test-xnat runs only when the changes job's `xnat` path
filter matches or a pin named in PINS changes. These tests read ci.yaml, the XNAT
playbook, the roles it runs and versions.yaml, and fail when one of them names
something neither list covers. They import nothing from the repo."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
JOBS = yaml.safe_load((ROOT / ".github/workflows/ci.yaml").read_text())["jobs"]
# Every deploy job uses these; a change to one reaches smoke-test-xnat on main.
SHARED_ROLES = {"scout_common"}
SHARED_FILES = {
    ".github/ci_resources/inventory.yaml",
    ".github/scripts/run-playbooks.sh",
}
SHARED_IMAGES = {"keycloak", "keycloak-fragment-reconciler"}
INCLUDED_ROLE = re.compile(r"(?:include|import)_role:\s*\n\s*name:\s*([\w.]+)")


def step(job: str, step_id: str) -> dict:
    return next(s for s in JOBS[job]["steps"] if s.get("id") == step_id)


def xnat_filter() -> list[str]:
    return yaml.safe_load(step("changes", "filter")["with"]["filters"])["xnat"]


def covered(path: str) -> bool:
    return any(
        path == pattern or (pattern.endswith("/**") and path.startswith(pattern[:-2]))
        for pattern in xnat_filter()
    )


def assert_in_filter(paths: dict[str, str]):
    """paths maps a repo path to the reason smoke-test-xnat depends on it."""
    missing = [
        f"  - '{p}'   # {why}" for p, why in sorted(paths.items()) if not covered(p)
    ]
    assert not missing, (
        "smoke-test-xnat depends on paths that would not start it on a pull request.\n"
        "Add them to the `xnat` filter of the `changes` job in "
        ".github/workflows/ci.yaml:\n" + "\n".join(missing)
    )


def role_files(role: str) -> list[Path]:
    return [
        p
        for p in (ROOT / "ansible/roles" / role).rglob("*")
        if p.suffix in {".yaml", ".yml", ".j2"}
    ]


def playbook_roles() -> set[str]:
    playbook = (ROOT / "ansible/playbooks/xnat.yaml").read_text()
    pending = [r["role"] for r in yaml.safe_load(playbook)[0]["roles"]]
    pending += INCLUDED_ROLE.findall(playbook)
    seen = set()
    while pending:
        role = pending.pop()
        if role in seen or role in SHARED_ROLES:
            continue
        seen.add(role)
        meta = ROOT / "ansible/roles" / role / "meta/main.yaml"
        deps = (yaml.safe_load(meta.read_text()) or {}) if meta.exists() else {}
        pending += [
            d["role"] if isinstance(d, dict) else d
            for d in deps.get("dependencies") or []
        ]
        for path in role_files(role):
            pending += INCLUDED_ROLE.findall(path.read_text())
    return seen


def test_filter_covers_the_playbook_and_every_role_it_runs():
    roles = playbook_roles()
    assert {"xnat", "xnat_role_reconciler"} <= roles
    paths = {"ansible/playbooks/xnat.yaml": "the playbook smoke-test-xnat runs"}
    for role in roles:
        paths[f"ansible/roles/{role}/**"] = "role run by ansible/playbooks/xnat.yaml"
    assert_in_filter(paths)


def test_filter_covers_the_in_repo_charts_the_roles_install():
    paths = {}
    for role in playbook_roles():
        for path in role_files(role):
            for chart in re.findall(
                r"scout_repo_dir \}\}/(helm/[\w./-]+)", path.read_text()
            ):
                paths[f"{chart}/**"] = f"chart installed by role {role}"
    assert_in_filter(paths)


def test_filter_covers_the_images_the_job_imports_except_shared_ones():
    imported = {
        s["with"]["subproject"]
        for s in JOBS["smoke-test-xnat"]["steps"]
        if s.get("uses", "").endswith("k3s-image-import-or-pull")
    }
    assert "xnat-role-reconciler" in imported
    assert_in_filter(
        {f"{i}/**": "image smoke-test-xnat imports" for i in imported - SHARED_IMAGES}
    )


def test_filter_covers_the_files_the_job_runs():
    runs = " ".join(s.get("run", "") for s in JOBS["smoke-test-xnat"]["steps"])
    files = set(re.findall(r"(?:tests|\.github)/[\w./-]+\.(?:sh|py|yaml)", runs))
    assert files - SHARED_FILES
    assert_in_filter(
        {f: "file a smoke-test-xnat step runs or reads" for f in files - SHARED_FILES}
    )


def test_pins_cover_every_versions_yaml_key_the_roles_read():
    pins = set(step("changes", "xnat")["env"]["PINS"].split())
    versions = yaml.safe_load(
        (ROOT / "ansible/group_vars/all/versions.yaml").read_text()
    )
    assert {"xnat_image_tag", "keycloak_version"} <= pins
    unknown = sorted(pins - set(versions))
    assert not unknown, (
        f"PINS in the `changes` job of .github/workflows/ci.yaml names {unknown}, "
        "which ansible/group_vars/all/versions.yaml does not define. Remove or rename them."
    )
    words = set()
    for role in playbook_roles():
        for path in role_files(role):
            words |= set(re.findall(r"\w+", path.read_text()))
    unpinned = sorted((set(versions) & words) - pins)
    assert not unpinned, (
        f"The roles of ansible/playbooks/xnat.yaml read {unpinned} from "
        "ansible/group_vars/all/versions.yaml, so a bump would not start "
        "smoke-test-xnat on a pull request. Add them to PINS in the `changes` job "
        "step 'Decide whether smoke-test-xnat runs on this PR' in .github/workflows/ci.yaml."
    )
