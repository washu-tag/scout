"""A stand-in for kubernetes.core.helm_template that runs `helm template`.

It accepts the options Scout's roles pass and fails with the real module's
message format, which quotes helm's stderr.
"""

import json
import tempfile

from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(
        argument_spec={
            "chart_ref": {"required": True},
            "release_name": {},
            "release_namespace": {},
            "release_values": {"type": "dict", "default": {}},
            "values_files": {"type": "list", "elements": "str", "default": []},
            "show_only": {"type": "list", "elements": "str", "default": []},
        }
    )
    p = module.params
    with tempfile.NamedTemporaryFile("w", suffix=".json") as values:
        json.dump(p["release_values"], values)
        values.flush()
        command = ["helm", "template", p["release_name"] or "release", p["chart_ref"]]
        if p["release_namespace"]:
            command += ["--namespace", p["release_namespace"]]
        for path in p["values_files"] + [values.name]:
            command += ["-f", path]
        for path in p["show_only"]:
            command += ["--show-only", path]
        rc, out, err = module.run_command(command)
    if rc != 0:
        module.fail_json(
            msg=f"Failure when executing Helm command. Exited {rc}.\nstdout: {out}\nstderr: {err}",
            stdout=out,
            stderr=err,
        )
    module.exit_json(changed=True, stdout=out, stderr=err, rc=rc)


if __name__ == "__main__":
    main()
