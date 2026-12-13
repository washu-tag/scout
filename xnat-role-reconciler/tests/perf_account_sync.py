"""Memory and CPU of account sync at scale, against the test fakes.

Run by hand, not by CI:

    .venv/bin/python tests/perf_account_sync.py 50000 [sampled steps]

N Keycloak users, all in /scout-user, each linked to one enabled XNAT account.
The phases: the start-up fill, the 15-minute profiles read, a Keycloak check
with no change, a check after every user left /scout-user (N disables queued),
then sampled steps that drain the queue while the 15-minute read and a full
read fall due. Each phase prints CPU seconds per step, the steps, the requests
to each fake and the process's peak resident memory so far.
"""

import argparse
import resource
import sys
import tempfile
import time
from pathlib import Path

from conftest import SCOUT_USER, Person, make_world
from scout_xnat_role_reconciler.model import AccountSyncMode

QUARTER = 900.0


def peak_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


class Phases:
    def __init__(self, world):
        self.world = world

    def run(self, name, before=None, steps=None, limit=1_000_000):
        """Run `before`, then steps until the worker waits (or `steps`
        steps); print the phase's line."""
        w = self.world
        xnat, kc = len(w.xnat.log), len(w.kc.log)
        start = time.process_time()
        if before:
            before(w)
        cpu_steps = []
        for _ in range(steps or limit):
            began = time.process_time()
            wait = w.worker.step()
            cpu_steps.append(time.process_time() - began)
            if steps is None and wait > 0:
                break
        else:
            if steps is None:
                raise SystemExit(f"{name}: no wait after {limit} steps")
        total = time.process_time() - start
        print(
            f"{name:<34} steps={len(cpu_steps):>6} cpu={total:8.2f}s "
            f"step_max={max(cpu_steps) * 1000:9.1f}ms "
            f"step_mean={sum(cpu_steps) / len(cpu_steps) * 1000:8.2f}ms "
            f"xnat_requests={len(w.xnat.log) - xnat:>6} "
            f"kc_requests={len(w.kc.log) - kc:>4} "
            f"queue={len(w.worker.queue):>6} peak_rss={peak_mib():7.1f}MiB"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("users", type=int)
    parser.add_argument("steps", type=int, nargs="?", default=200)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp))
        world.mode = AccountSyncMode.LIVE
        world.people(*(Person(f"user{i}") for i in range(args.users)))
        print(f"users={args.users} setup_peak_rss={peak_mib():.1f}MiB")
        phases = Phases(world)
        phases.run("start-up fill and first check")
        phases.run("15-minute profiles read", lambda w: w.clock.advance(QUARTER))
        phases.run(
            "check, no change",
            lambda w: w.clock.advance(w.tuning.check_interval),
        )

        def everyone_leaves(w):
            w.kc.members[SCOUT_USER].clear()
            w.clock.advance(w.tuning.check_interval)

        phases.run("check planning N disables", everyone_leaves, steps=1)
        phases.run("disables (sampled)", steps=args.steps)
        phases.run(
            "disables with 15-min read due",
            lambda w: w.clock.advance(QUARTER),
            steps=args.steps,
        )
        phases.run(
            "disables with full read due",
            lambda w: w.clock.advance(w.tuning.daily_refresh_interval),
            steps=args.steps,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
