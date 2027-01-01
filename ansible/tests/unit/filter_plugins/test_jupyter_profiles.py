#!/usr/bin/env python3
"""
Unit tests for the jupyter_profiles filter plugin.

Run from ansible/: pytest tests/unit/filter_plugins/test_jupyter_profiles.py -v
"""

import sys
from pathlib import Path

filter_plugins_path = Path(__file__).parent.parent.parent.parent / "filter_plugins"
sys.path.insert(0, str(filter_plugins_path))

import pytest
from jupyter_profiles import (
    jupyter_longest_stop_after,
    jupyter_profile_list,
    jupyter_stop_after_errors,
)

INTERFACES = {
    "interface": {
        "display_name": "Interface",
        "choices": {
            "vscode": {"display_name": "VS Code", "default": True},
            "jupyterlab": {"display_name": "JupyterLab"},
        },
    }
}
ZONES = {
    "zone": {
        "display_name": "Data",
        "choices": {
            "research": {"display_name": "Research", "default": True},
            "clinical": {
                "display_name": "Clinical",
                "kubespawner_override": {"environment": {"XNAT_HOST": None}},
            },
        },
    }
}
STOP_AFTER = {
    "stop_after": {
        "display_name": "Stop after",
        "hint": "Stops then, even if busy.",
        "choices": {
            "8h": {"display_name": "8 hours"},
            "24h": {"display_name": "1 day"},
            "48h": {"display_name": "2 days", "default": True},
        },
    }
}
SHARED = {**INTERFACES, **ZONES, **STOP_AFTER}
SIZE = {
    "display_name": "Size",
    "choices": {"small": {"display_name": "Small", "default": True}},
}


def without_order(value):
    if isinstance(value, dict):
        return {k: without_order(v) for k, v in value.items() if k != "display_order"}
    return value


def profile(slug="cpu", **options):
    return {"display_name": slug.upper(), "slug": slug, "profile_options": options}


class TestProfileList:
    def test_own_options_come_before_shared_ones(self):
        [result] = jupyter_profile_list([profile(resource_allocation=SIZE)], SHARED)
        options = result["profile_options"]
        order = ["resource_allocation", "interface", "zone", "stop_after"]
        assert list(options) == order
        assert [options[k]["display_order"] for k in order] == [0, 1, 2, 3]
        assert without_order(options["stop_after"]) == STOP_AFTER["stop_after"]
        assert (
            without_order(options["zone"]["choices"]["clinical"])
            == ZONES["zone"]["choices"]["clinical"]
        )

    def test_choices_are_numbered_in_order(self):
        [result] = jupyter_profile_list([profile()], SHARED)
        choices = result["profile_options"]["stop_after"]["choices"]
        assert [(k, c["display_order"]) for k, c in choices.items()] == [
            ("8h", 0),
            ("24h", 1),
            ("48h", 2),
        ]

    def test_profile_without_options_gets_shared_ones(self):
        [result] = jupyter_profile_list(
            [{"display_name": "GPU", "slug": "gpu"}], SHARED
        )
        assert list(result["profile_options"]) == ["interface", "zone", "stop_after"]

    def test_profile_stop_after_choices_replace_shared_ones(self):
        own = {"choices": {"4h": {"display_name": "4 hours", "default": True}}}
        [result] = jupyter_profile_list([profile(stop_after=own)], SHARED)
        option = result["profile_options"]["stop_after"]
        assert without_order(option["choices"]) == own["choices"]
        assert option["display_name"] == "Stop after"
        assert option["hint"] == "Stops then, even if busy."

    def test_profile_stop_after_without_choices_keeps_shared_choices(self):
        [result] = jupyter_profile_list(
            [profile(stop_after={"hint": "Other hint"})], SHARED
        )
        option = result["profile_options"]["stop_after"]
        assert option["hint"] == "Other hint"
        assert without_order(option["choices"]) == STOP_AFTER["stop_after"]["choices"]

    def test_other_shared_options_still_merge(self):
        own = {
            "choices": {"vscode": {"default": False}, "jupyterlab": {"default": True}}
        }
        [result] = jupyter_profile_list([profile(interface=own)], SHARED)
        choices = result["profile_options"]["interface"]["choices"]
        assert without_order(choices["vscode"]) == {
            "display_name": "VS Code",
            "default": False,
        }
        assert without_order(choices["jupyterlab"]) == {
            "display_name": "JupyterLab",
            "default": True,
        }

    def test_inputs_are_not_changed(self):
        own = {"choices": {"4h": {"display_name": "4 hours", "default": True}}}
        profiles = [profile(stop_after=own), profile("gpu")]
        jupyter_profile_list(profiles, SHARED)
        assert SHARED["stop_after"]["choices"]["48h"] == {
            "display_name": "2 days",
            "default": True,
        }
        assert profiles[1]["profile_options"] == {}


class TestStopAfterErrors:
    def test_defaults_are_valid(self):
        assert jupyter_stop_after_errors(STOP_AFTER, [profile()]) == []

    def test_bad_duration(self):
        shared = {"stop_after": {"choices": {"2days": {"default": True}}}}
        [error] = jupyter_stop_after_errors(shared, [])
        assert "jupyter_stop_after_choices" in error and "'2days'" in error

    @pytest.mark.parametrize("defaults", [0, 2])
    def test_profile_needs_exactly_one_default(self, defaults):
        choices = {"%dh" % (n + 1): {"default": n < defaults} for n in range(3)}
        [error] = jupyter_stop_after_errors(
            STOP_AFTER, [profile("gpu", stop_after={"choices": choices})]
        )
        assert (
            "'gpu'" in error
            and "exactly one default" in error
            and "has %d" % defaults in error
        )

    def test_empty_choices(self):
        [error] = jupyter_stop_after_errors({"stop_after": {"choices": {}}}, [])
        assert "needs choices" in error

    def test_profile_stop_after_checked_when_shared_is_off(self):
        own = {"choices": {"1w": {"default": True}}}
        [error] = jupyter_stop_after_errors({}, [profile(stop_after=own)])
        assert "'1w'" in error

    def test_no_stop_after_anywhere(self):
        assert jupyter_stop_after_errors({}, [profile()]) == []


class TestLongestStopAfter:
    def test_defaults(self):
        assert jupyter_longest_stop_after(STOP_AFTER, [profile()]) == 48 * 3600

    def test_longest_profile_choice_wins(self):
        own = {"choices": {"7d": {"default": True}}}
        assert (
            jupyter_longest_stop_after(STOP_AFTER, [profile(stop_after=own)])
            == 7 * 86400
        )

    def test_shared_choices_count_when_every_profile_replaces_them(self):
        own = {"choices": {"4h": {"default": True}}}
        assert (
            jupyter_longest_stop_after(STOP_AFTER, [profile(stop_after=own)])
            == 48 * 3600
        )

    def test_none(self):
        assert jupyter_longest_stop_after({}, [profile()]) == 0
