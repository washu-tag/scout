import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from xnatlake.model import BatchInput, Begun, FeedPlan, FinishInput, SyncInput
from xnatlake.workflows import XnatLakeSyncWorkflow


class Steps:
    """Stand-ins for the activities that record the order they ran in."""

    def __init__(self, acquired=True, batches=1, fail_batch=False):
        self.calls, self.acquired, self.batches, self.fail_batch = (
            [],
            acquired,
            batches,
            fail_batch,
        )

    @activity.defn
    def begin(self, mode: str) -> Begun:
        self.calls.append(f"begin {mode}")
        return Begun(
            self.acquired,
            [
                FeedPlan("xnat", "sessions", mode, None, "w1"),
                FeedPlan("dicom", "headers", mode, None, "w1"),
            ],
        )

    @activity.defn
    def snapshots(self) -> list[dict]:
        self.calls.append("snapshots")
        return [{"table": "access/scopes", "inserted": 1}]

    @activity.defn
    def load_batch(self, batch: BatchInput) -> dict:
        self.calls.append(f"load {batch.plan.feed} after {batch.after}")
        if self.fail_batch:
            raise ApplicationError("contract version 9", non_retryable=True)
        n = 0 if batch.after is None else int(batch.after)
        return {
            "feed": batch.plan.feed,
            "units": 2,
            "last": str(n + 1) if n + 1 < self.batches else None,
            "tables": [
                {"table": "research/studies", "inserted": 2, "updated": 0, "deleted": 1}
            ],
        }

    @activity.defn
    def prune(self, plan: FeedPlan) -> dict:
        self.calls.append(f"prune {plan.feed}")
        return {
            "feed": plan.feed,
            "tables": [{"table": "research/studies", "deleted": 3}],
        }

    @activity.defn
    def commit(self, plan: FeedPlan) -> None:
        self.calls.append(f"commit {plan.feed} {plan.watermark}")

    @activity.defn
    def maintain(self) -> list[dict]:
        self.calls.append("maintain")
        return []

    @activity.defn
    def register(self, mode: str) -> list[str]:
        self.calls.append(f"register {mode}")
        return ["research/studies"]

    @activity.defn
    def finish(self, done: FinishInput) -> None:
        self.calls.append(f"finish {done.status}")
        self.finished = done


@pytest.fixture(scope="module")
async def env():
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


async def run(env, steps, mode):
    queue = str(uuid.uuid4())
    with ThreadPoolExecutor() as pool:
        async with Worker(
            env.client,
            task_queue=queue,
            workflows=[XnatLakeSyncWorkflow],
            activity_executor=pool,
            activities=[
                steps.begin,
                steps.snapshots,
                steps.load_batch,
                steps.prune,
                steps.commit,
                steps.maintain,
                steps.register,
                steps.finish,
            ],
        ):
            return await env.client.execute_workflow(
                XnatLakeSyncWorkflow.run,
                SyncInput(mode=mode),
                id=str(uuid.uuid4()),
                task_queue=queue,
            )


async def test_incremental_runs_snapshots_then_each_feed_in_batches_and_commits_after_its_last_batch(
    env,
):
    steps = Steps(batches=3)
    result = await run(env, steps, "incremental")
    assert steps.calls == [
        "begin incremental",
        "snapshots",
        "load sessions after None",
        "load sessions after 1",
        "load sessions after 2",
        "commit sessions w1",
        "load headers after None",
        "load headers after 1",
        "load headers after 2",
        "commit headers w1",
        "register incremental",
        "finish completed",
    ]
    assert result["status"] == "completed"
    assert result["xnat/sessions"] == {
        "units": 6,
        "tables": {"research/studies": {"inserted": 6, "deleted": 3}},
    }
    assert steps.finished.stats["xnat/sessions"]["units"] == 6


async def test_reconcile_prunes_each_feed_before_committing_and_then_maintains(env):
    steps = Steps()
    result = await run(env, steps, "reconcile")
    assert steps.calls == [
        "begin reconcile",
        "snapshots",
        "load sessions after None",
        "prune sessions",
        "commit sessions w1",
        "load headers after None",
        "prune headers",
        "commit headers w1",
        "maintain",
        "register reconcile",
        "finish completed",
    ]
    assert result["xnat/sessions"]["tables"]["research/studies"] == {
        "inserted": 2,
        "deleted": 4,
    }


async def test_bulk_prunes_and_does_not_maintain(env):
    steps = Steps()
    await run(env, steps, "bulk")
    assert "prune sessions" in steps.calls and "maintain" not in steps.calls


async def test_an_incremental_that_finds_the_lease_held_is_skipped(env):
    steps = Steps(acquired=False)
    assert await run(env, steps, "incremental") == {"status": "skipped"}
    assert steps.calls == ["begin incremental"]


async def test_a_failed_step_is_recorded_and_nothing_is_committed(env):
    steps = Steps(fail_batch=True)
    with pytest.raises(WorkflowFailureError):
        await run(env, steps, "incremental")
    assert steps.calls == [
        "begin incremental",
        "snapshots",
        "load sessions after None",
        "finish failed",
    ]
