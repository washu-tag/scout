#!/usr/bin/env python3
"""JupyterHub profile list and Server lifetime checks for the jupyter role.

``jupyter_profile_list`` adds the options every profile shares (Data, Interface,
Server lifetime) to each profile, after the profile's own options, and numbers the
options and choices in that order. A profile's own value for a shared option is
merged over it, except that its ``stop_after`` choices replace the shared ones. ``jupyter_stop_after_errors`` lists what is wrong
with the Server lifetime choices, and ``jupyter_longest_stop_after`` gives the longest
choice in seconds.
"""

import copy
import re

STOP_AFTER = "stop_after"
_DURATION = re.compile(r"^([0-9]+)([mhd])$")
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}


def _merge(base, override):
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _merge_option(slug, shared, own):
    if slug != STOP_AFTER or "choices" not in own:
        return _merge(shared, own)
    merged = _merge({k: v for k, v in shared.items() if k != "choices"}, own)
    merged["choices"] = copy.deepcopy(own["choices"])
    return merged


def _with_display_order(options):
    for option_order, option in enumerate(options.values()):
        option["display_order"] = option_order
        for choice_order, choice in enumerate((option.get("choices") or {}).values()):
            if isinstance(choice, dict):
                choice["display_order"] = choice_order
    return options


def jupyter_profile_list(profiles, shared_options):
    """Each profile with its own options first, then ``shared_options`` in order.

    Helm sorts map keys, so each option and choice gets a ``display_order`` for the
    spawn page to sort by.
    """
    result = []
    for profile in profiles:
        own = (profile or {}).get("profile_options") or {}
        options = {
            k: copy.deepcopy(v) for k, v in own.items() if k not in shared_options
        }
        for slug, shared in shared_options.items():
            options[slug] = _merge_option(slug, shared, own.get(slug) or {})
        result.append(
            dict(copy.deepcopy(profile), profile_options=_with_display_order(options))
        )
    return result


def duration_seconds(choice):
    """``'5m'`` -> 300, ``'8h'`` -> 28800, ``'7d'`` -> 604800."""
    match = _DURATION.match(str(choice))
    if not match:
        raise ValueError("%r is not a duration like 8h or 7d" % (choice,))
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)]


def _stop_after_lists(shared_options, profiles):
    shared = (shared_options or {}).get(STOP_AFTER)
    if shared:
        yield "jupyter_stop_after_choices", shared
    for profile in profiles or []:
        own = ((profile or {}).get("profile_options") or {}).get(STOP_AFTER)
        if own and ("choices" in own or not shared):
            name = "profile %r" % (profile or {}).get(
                "slug", (profile or {}).get("display_name")
            )
            yield name, _merge_option(STOP_AFTER, shared or {}, own or {})


def jupyter_stop_after_errors(shared_options, profiles):
    """Problems with the Server lifetime choices of ``shared_options`` and ``profiles``."""
    errors = []
    for name, option in _stop_after_lists(shared_options, profiles):
        choices = option.get("choices") or {}
        if not isinstance(choices, dict) or not choices:
            errors.append("%s: stop_after needs choices" % name)
            continue
        for key in choices:
            if not _DURATION.match(str(key)):
                errors.append(
                    "%s: stop_after choice %r is not a duration like 8h or 7d"
                    % (name, key)
                )
        defaults = [k for k, c in choices.items() if (c or {}).get("default")]
        if len(defaults) != 1:
            errors.append(
                "%s: stop_after needs exactly one default choice, has %d"
                % (name, len(defaults))
            )
    return errors


def jupyter_longest_stop_after(shared_options, profiles):
    """The longest Server lifetime choice in seconds, or 0 when there are none."""
    longest = 0
    for _, option in _stop_after_lists(shared_options, profiles):
        for key in option.get("choices") or {}:
            longest = max(longest, duration_seconds(key))
    return longest


class FilterModule(object):
    """Ansible filter plugin class."""

    def filters(self):
        return {
            "jupyter_profile_list": jupyter_profile_list,
            "jupyter_stop_after_errors": jupyter_stop_after_errors,
            "jupyter_longest_stop_after": jupyter_longest_stop_after,
        }
