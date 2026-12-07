"""A stand-in for kubernetes.core.k8s; see module_utils/fake_cluster.py.

Like the real module without apply, state present creates an object or merges
the definition into it, state patched merges into an existing object and does
nothing to a missing one, and a null value in a merge deletes the key.
"""

import copy

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kubernetes.core.plugins.module_utils import fake_cluster


def merge(target, patch):
    for key, value in patch.items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict) and isinstance(target.get(key), dict):
            merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def main():
    module = AnsibleModule(
        argument_spec={
            "state": {"default": "present"},
            "definition": {"type": "raw"},
            "api_version": {},
            "kind": {},
            "name": {},
            "namespace": {},
        }
    )
    p = module.params
    definition = p["definition"] or {}
    metadata = definition.get("metadata", {})
    kind = p["kind"] or definition.get("kind")
    name = p["name"] or metadata.get("name")
    namespace = p["namespace"] or metadata.get("namespace")
    key = f"{kind}/{namespace}/{name}"
    state = fake_cluster.load()
    objects = state.setdefault("objects", {})
    before = copy.deepcopy(objects.get(key))
    if p["state"] == "absent":
        objects.pop(key, None)
        after = None
    elif before is None and p["state"] == "patched":
        after = None
    else:
        after = copy.deepcopy(before) if before is not None else {}
        merge(after, definition)
        objects[key] = after
    fake_cluster.record(state, f"k8s {p['state']} {kind}/{name}")
    module.exit_json(changed=before != after, result=after or {})


if __name__ == "__main__":
    main()
