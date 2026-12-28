from temporalio import activity
from temporalio.exceptions import CancelledError


def raise_if_cancelled() -> None:
    """End a cancelled activity here. The ingest activity takes cancellation without a
    thread exception, so these calls are where it stops once its Spark jobs are cancelled.
    """
    if activity.is_cancelled():
        raise CancelledError("Activity cancelled")
