"""Mode `off` replayed against a recording made from `main`'s code.

One scripted run through `Worker.step` over both fakes and a fake clock. The
recording keeps every request (service, method, raw path with query, body,
read timeout), each log record's level and message, each step's return value,
the clock's sleeps and the metric text without `*_created` lines (those carry
the real time). `BASELINE_RECORD=1 pytest tests/test_baseline.py` rewrites the
data file; only a change that alters mode `off` on purpose does that.
"""

import json
import logging
import os
from pathlib import Path

import httpx2 as httpx
import pytest

from conftest import ADMIN, OWN, FakeClock, FakeKeycloak, FakeXnat
from scout_xnat_role_reconciler.keycloak import Keycloak
from scout_xnat_role_reconciler.metrics import Metrics
from scout_xnat_role_reconciler.model import SCOUT_ADMIN, SCOUT_USER, RoleMapping
from scout_xnat_role_reconciler.tuning import Tuning
from scout_xnat_role_reconciler.worker import Worker
from scout_xnat_role_reconciler.xnat import Xnat

DATA = Path(__file__).parent / "data" / "off-mode-baseline.json"
FORMS_DRY = RoleMapping("/form-manager", "CustomFormManager", dry_run=True)
UNDEFINED = RoleMapping(SCOUT_USER, "NoSuchRole")
SKIPPED = RoleMapping("/gone", "Privileged")
MAPPINGS = (ADMIN, FORMS_DRY, UNDEFINED, SKIPPED)
TUNING = Tuning(xnat_request_delay=0.1, daily_refresh_interval=900.0)


def recording(service: str, handler, requests: list) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(
            [
                service,
                request.method,
                request.url.raw_path.decode(),
                request.content.decode(),
                request.extensions["timeout"]["read"],
            ]
        )
        return handler(request)

    return httpx.MockTransport(handle)


def seed(xnat: FakeXnat, kc: FakeKeycloak) -> None:
    kc.add_group("/form-manager")
    kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
    kc.add_user("bob", SCOUT_USER)
    kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
    kc.add_user("dave", SCOUT_USER, "/form-manager")
    kc.add_user("erin", SCOUT_USER, SCOUT_ADMIN)
    kc.add_user("frank", enabled=False)
    xnat.add("ann_x", "Administrator", user="ann")
    xnat.add("bob_x", "Administrator", user="bob")
    xnat.add("dave_x", user="dave")
    xnat.add("erin_x", user="erin")
    xnat.add("frank_x", "Privileged", user="frank")
    xnat.add("loc", "Administrator")
    xnat.defined = {"Administrator", "non_expiring", "CustomFormManager", "Privileged"}
    xnat.faults.add("GET", "/authDetails/dave_x/$", 500)
    xnat.faults.add("PUT", "/erin_x/roles/Administrator$", 503)
    xnat.faults.add("DELETE", "/frank_x/roles/Privileged$", 500, times=2)


def play(tmp_path: Path) -> dict:
    xnat, kc, clock = FakeXnat(), FakeKeycloak(), FakeClock()
    seed(xnat, kc)
    requests: list = []
    metrics = Metrics([m.role for m in MAPPINGS])
    password, secret = tmp_path / "xnat-password", tmp_path / "kc-secret"
    password.write_text("xnat-secret")
    secret.write_text("kc-secret")
    worker = Worker(
        MAPPINGS,
        False,
        Xnat(
            "http://xnat:8080",
            OWN,
            password,
            TUNING,
            clock,
            recording("xnat", xnat, requests),
            observe=metrics.observe_request,
        ),
        Keycloak(
            "http://kc:8080",
            "scout",
            "svc",
            secret,
            TUNING,
            clock,
            recording("keycloak", kc, requests),
            observe=metrics.observe_request,
        ),
        TUNING,
        clock,
        metrics,
    )
    steps: list[float] = []

    def run_until(seconds: float) -> None:
        end = clock.now() + seconds
        for _ in range(5000):
            if clock.now() >= end:
                return
            wait = worker.step()
            steps.append(wait)
            clock.advance(min(wait, end - clock.now()) if wait else 0.0)
        raise AssertionError("the scripted run did not reach its end")

    run_until(30)
    xnat.expire_sessions()
    xnat.faults.add("GET", "/siteConfig/primaryAdminUsername$", 500)
    run_until(60)
    kc.faults.add("GET", "/groups$", RuntimeError("step error"))
    run_until(60)
    kc.faults.add("GET", "/groups$", 503, times=3)
    run_until(240)
    xnat.faults.add("GET", "/xapi/users$", 500)
    run_until(900)
    return {
        "requests": requests,
        "steps": steps,
        "sleeps": clock.slept,
        "metrics": [
            line
            for line in metrics.render().decode().splitlines()
            if "_created" not in line
        ],
        "unexpected": xnat.unexpected + kc.unexpected,
    }


def test_baseline(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
    recorded = play(tmp_path)
    recorded["logs"] = [
        [r.levelname, r.getMessage()]
        for r in caplog.records
        if r.name == "xnat-role-reconciler"
    ]
    if os.environ.get("BASELINE_RECORD") == "1":
        DATA.write_text(json.dumps(recorded, indent=1) + "\n")
        pytest.skip("recorded")
    expected = json.loads(DATA.read_text())
    for part in expected:
        assert recorded[part] == expected[part], part
