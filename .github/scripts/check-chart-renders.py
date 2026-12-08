#!/usr/bin/env python3
"""Render every chart that has a ci/ folder with each of its values files.

A chart opts in by adding helm/<chart>/ci/<case>-values.yaml files (the folder
layout of Helm's chart-testing tool). Each chart renders once with its defaults
and once per values file. A render fails on a Helm error, a document that is not
YAML, a ConfigMap entry ending in .json that is not JSON or repeats a key, or two
resources with the same kind, namespace and name. Charts with dependencies and
subcharts under a charts/ folder are not supported.

Usage: check-chart-renders.py [helm-dir]
"""

import json
import subprocess
import sys
from pathlib import Path

import yaml


def strict_json(text: str):
    def no_duplicates(pairs):
        keys = [key for key, _ in pairs]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        if repeated:
            raise ValueError(f"duplicate key {repeated[0]!r}")
        return dict(pairs)

    return json.loads(text, object_pairs_hook=no_duplicates)


def documents(text: str) -> list[dict]:
    return [doc for doc in yaml.safe_load_all(text) if isinstance(doc, dict)]


def problems(docs: list[dict]) -> list[str]:
    found, seen = [], set()
    for doc in docs:
        meta = doc.get("metadata") or {}
        key = (doc.get("kind"), meta.get("namespace"), meta.get("name"))
        if key in seen:
            found.append(f"duplicate resource {key}")
        seen.add(key)
        if doc.get("kind") == "ConfigMap":
            for name, value in (doc.get("data") or {}).items():
                if name.endswith(".json"):
                    try:
                        strict_json(value)
                    except ValueError as exc:
                        found.append(f"ConfigMap {meta.get('name')} {name}: {exc}")
    return found


def charts(helm_dir: Path) -> list[Path]:
    return sorted(
        {
            values.parent.parent
            for values in helm_dir.glob("**/ci/*-values.yaml")
            if "charts" not in values.relative_to(helm_dir).parts
        }
    )


def helm_error(stderr: str) -> str:
    lines = stderr.strip().splitlines() or ["helm template failed"]
    line = next((line for line in lines if line.startswith("Error:")), lines[-1])
    return line if len(line) <= 300 else "..." + line[-300:]


def check(chart: Path, values: Path | None) -> list[str]:
    args = ["helm", "template", "t", str(chart)] + (
        ["-f", str(values)] if values else []
    )
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        return [helm_error(result.stderr)]
    try:
        return problems(documents(result.stdout))
    except yaml.YAMLError as exc:
        return [f"not YAML: {exc}"]


def main(helm_dir: Path) -> int:
    found_any = False
    for chart in charts(helm_dir):
        for values in [None, *sorted((chart / "ci").glob("*-values.yaml"))]:
            label = f"{chart} {values.name if values else 'defaults'}"
            found = check(chart, values)
            for problem in found:
                print(f"::error::{label}: {problem}")
            print(f"  {'FAIL' if found else 'ok  '} {label}")
            found_any = found_any or bool(found)
    if not charts(helm_dir):
        print("::error::no chart has a ci/*-values.yaml file")
        return 1
    return 1 if found_any else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "helm")))
