"""The sample site values and the required vars of gen_cluster_vars, for the tests here."""

import json
from pathlib import Path

import pytest

from gen_cluster_vars import DEFAULT_REQUIRED, load_required

FIXTURE = Path(__file__).parent / "fixtures" / "cluster-vars.values.json"


@pytest.fixture
def values():
    return json.loads(FIXTURE.read_text())


@pytest.fixture
def required():
    return load_required(DEFAULT_REQUIRED)
