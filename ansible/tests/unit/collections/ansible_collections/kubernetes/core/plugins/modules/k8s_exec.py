"""A stand-in for kubernetes.core.k8s_exec; see module_utils/fake_cluster.py.

Like the real module, it runs the command in check mode too.

A rule's regex is matched against the command followed by " body=" and the
request body that the xnat role's tasks/xnat_api.yaml passes base64-encoded.
"""

import base64
import re

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kubernetes.core.plugins.module_utils import fake_cluster


def main():
    module = AnsibleModule(
        argument_spec={
            "namespace": {},
            "pod": {},
            "container": {},
            "command": {},
        },
        supports_check_mode=True,
    )
    state = fake_cluster.load()
    command = module.params["command"]
    body = re.search(r"echo (\S+) \| base64 -d", command)
    text = (
        command + " body=" + (base64.b64decode(body.group(1)).decode() if body else "")
    )
    rule = next((r for r in state.get("exec", []) if re.search(r["match"], text)), None)
    if rule is None:
        fake_cluster.record(state, "unexpected exec")
        module.fail_json(msg="no rule answers the command")
    answers = rule["answers"]
    answer = answers.pop(0) if len(answers) > 1 else answers[0]
    fake_cluster.record(state, rule["name"])
    if isinstance(answer, dict):
        module.fail_json(msg=answer["fail"])
    module.exit_json(changed=False, stdout=answer, rc=0)


if __name__ == "__main__":
    main()
