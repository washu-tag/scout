#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
"""Report the environment a notebook or script runs in, for the xnat-notebook-to-container skill.

For a notebook, run it in a cell of the notebook itself, so it reports that kernel's
environment:

    %run capture_env.py

For plain scripts, run it with the interpreter that runs them:

    <that environment's python> capture_env.py

It writes env-report.json in the current directory. It always records the interpreter
(`python.executable`); `kernel_name` appears only when run from a kernel. It records environment
variable names, never their values (except the Jupyter image name).
"""
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path


def run(cmd, timeout=180):
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def lines(text):
    return [line for line in (text or "").splitlines() if line.strip()]


def scrub_url(url):
    """Drop user:password@ from a git remote URL."""
    return re.sub(r"//[^/@]+@", "//", url) if url else url


def os_release():
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip('"')
    except OSError:
        pass
    return platform.platform()


def git_info(location):
    if not shutil.which("git"):
        return {}
    git = ["git", "-C", location]
    commit = run(git + ["rev-parse", "HEAD"])
    if not commit:
        return {}
    status = lines(run(git + ["status", "--porcelain"]))
    return {
        "commit": commit.strip(),
        "branch": (run(git + ["rev-parse", "--abbrev-ref", "HEAD"]) or "").strip(),
        "remote": scrub_url((run(git + ["remote", "get-url", "origin"]) or "").strip()),
        "dirty": bool(status),
        "changed_files": len(status),
        # Remote branches (as of the clone's last fetch) that contain HEAD. Empty: the
        # commit exists only in this clone, so installing from git at it would fail.
        "on_remote_branches": [
            b.strip() for b in lines(run(git + ["branch", "-r", "--contains", "HEAD"]))
        ],
    }


def packages():
    """name==version for every installed distribution, plus PEP 610 direct references."""
    found, direct, editable = {}, [], []
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"]
        if not name or name.lower() in found:
            continue
        found[name.lower()] = f"{name}=={dist.version}"
        try:
            ref = json.loads(dist.read_text("direct_url.json") or "null")
        except ValueError:
            ref = None
        if not ref:
            continue
        url = scrub_url(ref.get("url", ""))
        if ref.get("dir_info", {}).get("editable"):
            location = url[len("file://") :] if url.startswith("file://") else url
            editable.append(
                {
                    "name": name,
                    "version": dist.version,
                    "location": location,
                    **git_info(location),
                }
            )
        elif "vcs_info" in ref:
            direct.append(
                f"{name} @ {ref['vcs_info'].get('vcs', 'git')}+{url}@{ref['vcs_info'].get('commit_id', '')}"
            )
        elif not url.startswith("file://"):
            direct.append(f"{name} @ {url}")
    return sorted(found.values(), key=str.lower), direct, editable


def conda_packages():
    if not (Path(sys.prefix) / "conda-meta").is_dir():
        return None
    conda = (
        os.environ.get("CONDA_EXE") or shutil.which("mamba") or shutil.which("conda")
    )
    if not conda:
        return None
    return lines(run([conda, "list", "-p", sys.prefix, "--export"]))


def kernel_name():
    """The kernelspec this code runs in, when run from a notebook (%run)."""
    try:
        import ipykernel

        return json.loads(ipykernel.get_connection_info()).get("kernel_name") or None
    except Exception:
        return None


def kernels():
    jupyter = shutil.which("jupyter")
    out = run([jupyter, "kernelspec", "list", "--json"]) if jupyter else None
    try:
        specs = json.loads(out)["kernelspecs"] if out else {}
    except (ValueError, KeyError):
        return None
    return {
        name: {
            "display_name": s["spec"].get("display_name"),
            "python": (s["spec"].get("argv") or [None])[0],
        }
        for name, s in specs.items()
    }


def gpu():
    info = {
        "nvidia_smi": lines(
            run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.total,driver_version",
                    "--format=csv,noheader",
                ]
            )
        )
    }
    if importlib.util.find_spec("torch"):
        try:
            import torch

            info["torch"] = torch.__version__
            info["torch_cuda"] = torch.version.cuda
            info["cuda_available"] = torch.cuda.is_available()
        except Exception as exc:  # report, don't fail
            info["torch_error"] = repr(exc)
    return info


def main():
    pkgs, direct, editable = packages()
    kernel = kernel_name()
    report = {
        "jupyter_image": os.environ.get("JUPYTER_IMAGE_SPEC")
        or os.environ.get("JUPYTER_IMAGE"),
        "os": os_release(),
        "machine": platform.machine(),
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "prefix": sys.prefix,
            "base_prefix": sys.base_prefix,
            "conda_env": (Path(sys.prefix) / "conda-meta").is_dir(),
            "in_workspace": sys.prefix.startswith("/workspace"),
            "in_home": sys.prefix.startswith(str(Path.home())),
        },
        "kernels": kernels(),
        "packages": pkgs,
        "direct_references": direct,  # git and URL installs: name==version can't reproduce them
        "editable": editable,
        "conda_export": conda_packages(),
        "gpu": gpu(),
        "env_var_names": sorted(os.environ),
    }
    if kernel:
        report["kernel_name"] = kernel
    path = Path.cwd() / "env-report.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Wrote {path}")
    print(
        f"{'kernel=' + kernel if kernel else 'interpreter=' + sys.executable} image={report['jupyter_image']} python={report['python']['version']} "
        f"prefix={sys.prefix} packages={len(report['packages'])} "
        f"editable={len(report['editable'])} cuda={report['gpu'].get('cuda_available')}"
    )
    local = [
        e["name"]
        for e in report["editable"]
        if e.get("dirty") or not e.get("on_remote_branches")
    ]
    if local:
        print("Editable installs with changes not on any remote:", ", ".join(local))
    if not kernel:
        print(
            "Not run from a notebook kernel: the report records the interpreter, not a "
            "kernel. For a notebook, run it with %run in the notebook itself."
        )


if __name__ == "__main__":
    main()
