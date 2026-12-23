"""Shared state of the kubernetes.core stand-ins used by Ansible unit tests.

The JSON file that the environment variable FAKE_K8S names holds:

- exec: rules for k8s_exec, [{name, match, answers}]. A command gets the next
  answer of the first rule whose regex `match` it contains (see k8s_exec.py
  for the request body); the last answer
  repeats. An answer is the command's stdout, or {"fail": message}. A command
  that matches no rule fails, so a test sees every unexpected request.
- objects: Kubernetes objects by "Kind/namespace/name", read by k8s_info and
  changed by k8s.
- fail: {"helm": message} makes the helm stand-in fail with that message. A
  list of messages gives each helm call the next one; the last one repeats, and
  an empty message lets the call pass.
- calls: what the stand-ins did, one string per call, appended here.
"""

import json
import os


def load():
    with open(os.environ["FAKE_K8S"]) as f:
        return json.load(f)


def save(state):
    with open(os.environ["FAKE_K8S"], "w") as f:
        json.dump(state, f)


def record(state, call):
    state.setdefault("calls", []).append(call)
    save(state)
