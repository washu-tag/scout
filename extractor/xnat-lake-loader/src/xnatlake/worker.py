"""The Temporal worker. It also creates the loader's tables in the state database and keeps the two
schedules (incremental, reconcile) matching its settings."""

import asyncio
import logging
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleUpdate,
)
from temporalio.worker import Worker

from .activities import Activities
from .config import Config
from .model import WORKFLOW, SyncInput
from .workflows import XnatLakeSyncWorkflow

log = logging.getLogger("xnatlake")
HEALTH_PORT = 8000


class _Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/healthz" else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


async def ensure_schedules(client: Client, cfg: Config) -> None:
    wanted = {
        "xnat-lake-incremental": (
            "incremental",
            ScheduleSpec(
                intervals=[
                    ScheduleIntervalSpec(
                        every=timedelta(seconds=cfg.incremental_every_seconds)
                    )
                ]
            ),
        ),
        "xnat-lake-reconcile": (
            "reconcile",
            ScheduleSpec(cron_expressions=[cfg.reconcile_cron]),
        ),
    }
    for schedule_id, (mode, spec) in wanted.items():
        schedule = Schedule(
            action=ScheduleActionStartWorkflow(
                WORKFLOW,
                SyncInput(mode=mode),
                id=schedule_id,
                task_queue=cfg.task_queue,
            ),
            spec=spec,
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        )
        try:
            await client.create_schedule(schedule_id, schedule)
        except ScheduleAlreadyRunningError:

            def update(current, schedule=schedule):
                kept = current.description.schedule
                kept.action, kept.spec, kept.policy = (
                    schedule.action,
                    schedule.spec,
                    schedule.policy,
                )
                return ScheduleUpdate(schedule=kept)

            await client.get_schedule_handle(schedule_id).update(update)


async def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    cfg = Config()
    activities = Activities(cfg)
    activities.state.ensure_schema()
    client = await Client.connect(
        cfg.temporal_address, namespace=cfg.temporal_namespace
    )
    await ensure_schedules(client, cfg)

    health = HTTPServer(("0.0.0.0", HEALTH_PORT), _Health)
    threading.Thread(target=health.serve_forever, daemon=True).start()

    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    with ThreadPoolExecutor(max_workers=4) as pool:
        async with Worker(
            client,
            task_queue=cfg.task_queue,
            workflows=[XnatLakeSyncWorkflow],
            activities=activities.all(),
            activity_executor=pool,
        ):
            log.info("worker started on task queue %s", cfg.task_queue)
            await stop.wait()
    health.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
