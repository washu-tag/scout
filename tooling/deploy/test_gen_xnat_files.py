import yaml

import gen_xnat_files as gen


def test_committed_copies_are_current():
    assert gen.main(["--check"]) == 0


def test_every_ansible_var_is_a_flux_value_and_dollars_are_escaped():
    files = gen.outputs()
    edge = files["xnat/edge/edge.yaml"]
    assert "{{" not in "".join(files.values())
    assert ".{0,6}$$)" in edge  # the bearer route's regex, kept literal by Flux
    docs = list(yaml.safe_load_all(edge))
    csp = docs[0]["spec"]["headers"]["contentSecurityPolicy"]
    assert csp.endswith("frame-ancestors 'self' https://${server_hostname}")
