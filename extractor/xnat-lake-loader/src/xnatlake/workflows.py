"""The sync workflow: snapshots, then each feed in batches, then the feed's watermark.

A run holds a lease from `begin` to `finish`, so runs never write at the same time: a scheduled
incremental that finds the lease held is skipped, and a bulk load or reconcile waits for it.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

from .model import BatchInput, Begun, FinishInput, Progress, SyncInput

SHORT = timedelta(minutes=10)
LONG = timedelta(hours=4)
HEARTBEAT = timedelta(minutes=2)
WAIT_FOR_LEASE = RetryPolicy(
    initial_interval=timedelta(seconds=30), backoff_coefficient=1.0
)


def _add(stats: dict, feed: str, result: dict) -> None:
    totals = stats.setdefault(feed, {"units": 0, "tables": {}})
    totals["units"] += result.get("units", 0)
    for t in result.get("tables", []):
        table = totals["tables"].setdefault(t["table"], {})
        for k in ("inserted", "updated", "deleted", "rewritten"):
            if t.get(k):
                table[k] = table.get(k, 0) + t[k]


@workflow.defn(name="XnatLakeSyncWorkflow")
class XnatLakeSyncWorkflow:
    @workflow.run
    async def run(self, sync: SyncInput) -> dict:
        retry = RetryPolicy(
            maximum_interval=timedelta(minutes=5),
            maximum_attempts=5 if sync.mode == "incremental" else 0,
        )

        async def step(
            name: str,
            *args,
            timeout: timedelta = LONG,
            policy: RetryPolicy = retry,
            result_type=None,
        ):
            return await workflow.execute_activity(
                name,
                args=args,
                start_to_close_timeout=timeout,
                heartbeat_timeout=HEARTBEAT,
                retry_policy=policy,
                result_type=result_type,
            )

        progress = sync.progress or Progress(workflow.now().isoformat(), [])

        async def finish(status: str):
            await workflow.execute_activity(
                "finish",
                FinishInput(sync.mode, status, progress.started_at, progress.stats),
                start_to_close_timeout=SHORT,
            )

        try:
            if sync.progress is None:
                begun = await step(
                    "begin",
                    sync.mode,
                    timeout=SHORT,
                    result_type=Begun,
                    policy=retry if sync.mode == "incremental" else WAIT_FOR_LEASE,
                )
                if not begun.acquired:
                    return {"status": "skipped"}
                progress.plans = begun.plans
            if "snapshots" not in progress.stats:
                progress.stats["snapshots"] = await step("snapshots")
            while progress.index < len(progress.plans):
                plan = progress.plans[progress.index]
                while True:
                    result = await step("load_batch", BatchInput(plan, progress.after))
                    _add(progress.stats, f"{plan.source}/{plan.feed}", result)
                    progress.after = result["last"]
                    if progress.after is None:
                        break
                    if workflow.info().is_continue_as_new_suggested():
                        workflow.continue_as_new(SyncInput(sync.mode, progress))
                if plan.mode != "incremental":
                    _add(
                        progress.stats,
                        f"{plan.source}/{plan.feed}",
                        await step("prune", plan),
                    )
                await step("commit", plan, timeout=SHORT)
                progress.index += 1
            if sync.mode == "reconcile":
                progress.stats["maintenance"] = await step("maintain")
            progress.stats["registered"] = await step(
                "register", sync.mode, timeout=SHORT
            )
        except ActivityError:
            await finish("failed")
            raise
        await finish("completed")
        return {"status": "completed", **progress.stats}
