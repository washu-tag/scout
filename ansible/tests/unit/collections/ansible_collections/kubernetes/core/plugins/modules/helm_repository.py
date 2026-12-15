"""A stand-in for kubernetes.core.helm_repository; see module_utils/fake_cluster.py."""

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kubernetes.core.plugins.module_utils import fake_cluster


def main():
    module = AnsibleModule(argument_spec={"name": {}, "repo_url": {}})
    state = fake_cluster.load()
    fake_cluster.record(state, f"helm_repository {module.params['name']}")
    module.exit_json(changed=False)


if __name__ == "__main__":
    main()
