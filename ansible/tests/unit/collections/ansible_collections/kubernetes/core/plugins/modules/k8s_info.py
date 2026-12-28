"""A stand-in for kubernetes.core.k8s_info; see module_utils/fake_cluster.py."""

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kubernetes.core.plugins.module_utils import fake_cluster


def main():
    module = AnsibleModule(
        argument_spec={"api_version": {}, "kind": {}, "name": {}, "namespace": {}},
        supports_check_mode=True,
    )
    p = module.params
    state = fake_cluster.load()
    key = f"{p['kind']}/{p['namespace']}/{p['name']}"
    fake_cluster.record(state, f"k8s_info {p['kind']}/{p['name']}")
    found = state.get("objects", {}).get(key)
    module.exit_json(changed=False, resources=[found] if found is not None else [])


if __name__ == "__main__":
    main()
