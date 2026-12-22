import re

_BYTE_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def _bytes(value):
    if value is None or isinstance(value, (int, float)):
        return value
    match = re.match(r"^\s*([0-9.]+)\s*([KMGT])?\s*$", str(value))
    if not match:
        return None
    return float(match.group(1)) * _BYTE_UNITS.get(match.group(2), 1)


def _number(value):
    return ("%g" % float(value)) if value is not None else None


def _size(cpu, mem, gpu):
    parts = []
    if cpu:
        parts.append("%s CPU" % _number(cpu))
    mem = _bytes(mem)
    if mem:
        gib = mem / 1024**3
        parts.append(
            "%s GiB" % _number(round(gib, 1))
            if gib >= 1
            else "%s MiB" % _number(round(mem / 1024**2))
        )
    if gpu and _number(gpu) != "0":
        parts.append("%s GPU" % _number(gpu))
    return ", ".join(parts) or None


def _choice(option, picked):
    choices = option.get("choices") or {}
    if picked in choices:
        return picked
    return next(
        (k for k, c in choices.items() if (c or {}).get("default")),
        next(iter(choices), None),
    )


def spawn_display_options(spawner, user_options):
    """user_options with every profile option's pick, scout_profile and scout_size."""
    options = {
        k: v for k, v in (user_options or {}).items() if k != "scout_research_projects"
    }
    profiles = spawner._get_initialized_profile_list(spawner.profile_list)
    if not profiles:
        return options
    slug = options.get("profile")
    profile = next((p for p in profiles if p["slug"] == slug), None) or next(
        p for p in profiles if p.get("default")
    )
    options["profile"] = profile["slug"]

    overrides = [profile.get("kubespawner_override") or {}]
    for name, option in (profile.get("profile_options") or {}).items():
        if options.get(name + "--unlisted-choice"):
            continue
        picked = _choice(option, options.get(name))
        if picked is None:
            continue
        options[name] = picked
        overrides.append(option["choices"][picked].get("kubespawner_override") or {})

    cpu, mem = spawner.cpu_limit, spawner.mem_limit
    gpu = (spawner.extra_resource_limits or {}).get("nvidia.com/gpu")
    for override in overrides:
        cpu = override.get("cpu_limit", cpu)
        mem = override.get("mem_limit", mem)
        gpu = (override.get("extra_resource_limits") or {}).get("nvidia.com/gpu", gpu)

    options["scout_profile"] = profile.get("display_name") or profile["slug"]
    size = _size(cpu, mem, gpu)
    if size:
        options["scout_size"] = size
    return options


def record_spawn_options(spawner, user_options):
    """Saves the picks the server starts with in its user_options, for the hub API."""
    try:
        options = spawn_display_options(spawner, user_options)
    except Exception:
        spawner.log.exception(
            "Recording spawn options for %s failed", spawner._log_name
        )
        return
    # Reassigned, not changed in place: the database saves user_options only on assignment.
    spawner.user_options = options
    spawner.orm_spawner.user_options = options
