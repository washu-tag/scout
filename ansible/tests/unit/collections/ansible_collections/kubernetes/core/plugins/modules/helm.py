"""A stand-in for kubernetes.core.helm; see module_utils/fake_cluster.py."""

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kubernetes.core.plugins.module_utils import fake_cluster


def main():
    module = AnsibleModule(
        argument_spec={
            "name": {},
            "chart_ref": {},
            "chart_version": {},
            "release_namespace": {},
            "create_namespace": {"type": "bool"},
            "release_state": {"default": "present"},
            "update_repo_cache": {"type": "bool"},
            "wait": {"type": "bool"},
            "wait_timeout": {},
            "atomic": {"type": "bool"},
            "values": {"type": "dict"},
            "values_files": {"type": "list", "elements": "str"},
        },
        supports_check_mode=True,
    )
    p = module.params
    state = fake_cluster.load()
    message = state.get("fail", {}).get("helm")
    if isinstance(message, list):
        message = message.pop(0) if len(message) > 1 else message[0]
    fake_cluster.record(state, f"helm {p['release_state']} {p['name']}")
    if message:
        module.fail_json(msg=message, stderr=message)
    module.exit_json(changed=True, stderr="")


if __name__ == "__main__":
    main()
