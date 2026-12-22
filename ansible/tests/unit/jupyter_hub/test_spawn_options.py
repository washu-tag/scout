#!/usr/bin/env python3
"""
Unit tests for the jupyter role's hub spawn options step.

Run from ansible/: pytest tests/unit/jupyter_hub/ -v
"""

import copy
import importlib.util
import logging
from pathlib import Path
from types import SimpleNamespace

_path = (
    Path(__file__).parents[3]
    / "roles"
    / "jupyter"
    / "files"
    / "hub"
    / "spawn_options.py"
)
_spec = importlib.util.spec_from_file_location("spawn_options", _path)
spawn_options = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(spawn_options)

STOP_AFTER = {
    "choices": {
        "8h": {"display_name": "8 hours"},
        "48h": {"display_name": "2 days", "default": True},
    }
}
PROFILES = [
    {
        "display_name": "CPU Only",
        "slug": "cpu",
        "default": True,
        "profile_options": {
            "resource_allocation": {
                "choices": {
                    "small": {
                        "kubespawner_override": {"cpu_limit": 0.5, "mem_limit": "512M"}
                    },
                    "large": {
                        "default": True,
                        "kubespawner_override": {"cpu_limit": 4, "mem_limit": "16G"},
                    },
                }
            },
            "stop_after": STOP_AFTER,
        },
    },
    {
        "display_name": "GPU",
        "slug": "gpu",
        "kubespawner_override": {
            "cpu_limit": 8,
            "mem_limit": "32G",
            "extra_resource_limits": {"nvidia.com/gpu": "1"},
        },
        "profile_options": {"stop_after": STOP_AFTER},
    },
]


def spawner(user_options):
    return SimpleNamespace(
        profile_list=PROFILES,
        _get_initialized_profile_list=copy.deepcopy,
        cpu_limit=None,
        mem_limit=None,
        extra_resource_limits={},
        user_options=user_options,
        orm_spawner=SimpleNamespace(user_options=user_options),
        log=logging.getLogger("test"),
        _log_name="user",
    )


def record(user_options):
    s = spawner(user_options)
    spawn_options.record_spawn_options(s, user_options)
    return s


def test_spawn_without_options_records_defaults():
    s = record({})
    assert s.user_options == {
        "profile": "cpu",
        "resource_allocation": "large",
        "stop_after": "48h",
        "scout_profile": "CPU Only",
        "scout_size": "4 CPU, 16 GiB",
    }


def test_saved_to_database_by_reassignment():
    picked = {"profile": "cpu", "resource_allocation": "small", "stop_after": "8h"}
    s = record(picked)
    assert s.orm_spawner.user_options is s.user_options
    assert s.user_options is not picked
    assert s.user_options["stop_after"] == "8h"
    assert s.user_options["scout_size"] == "0.5 CPU, 512 MiB"


def test_stale_values_are_replaced():
    s = record({"profile": "cpu", "stop_after": "7d", "scout_research_projects": 3})
    assert s.user_options["stop_after"] == "48h"
    assert "scout_research_projects" not in s.user_options


def test_profile_overrides_and_gpu():
    s = record({"profile": "gpu"})
    assert s.user_options["scout_profile"] == "GPU"
    assert s.user_options["scout_size"] == "8 CPU, 32 GiB, 1 GPU"


def test_failure_leaves_options_alone():
    s = spawner({"profile": "cpu"})
    s._get_initialized_profile_list = None
    spawn_options.record_spawn_options(s, s.user_options)
    assert s.user_options == {"profile": "cpu"}
