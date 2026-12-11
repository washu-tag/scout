"""Which failures inside `spark_activity_session` take the worker down.

The pod runs one activity at a time, and an unreachable Spark JVM fails a fresh
activity in about a second — much faster than the liveness probe can restart the pod.
A pod that keeps polling in that state therefore burns every queued workflow's retry
budget before it dies, which is what the `on_spark_failure` callback exists to prevent.
Its whole value is that it fires on *exactly* the Spark-connectivity branch: too broad
and one bad HL7 batch restarts the pod, too narrow and the cascade comes back.

It also covers the session's lifecycle across activities: what is kept, what ends with
an activity, and what ends the JVM.

No real Spark session is involved — `SparkSession` and `SparkContext` are mocked out,
since the subject is the classification and lifecycle, not any Spark work.
"""

import threading
from unittest import mock

import pytest
from py4j.protocol import Py4JError, Py4JJavaError
from temporalio import activity
from temporalio.exceptions import CancelledError
from temporalio.testing import ActivityEnvironment

from hl7scout.hl7extractor import deltalake
from hl7scout.hl7extractor.deltalake import spark_activity_session


@pytest.fixture
def health_file(tmp_path):
    """The file whose contents make /healthz report unhealthy. Empty == healthy."""
    path = tmp_path / "health"
    path.touch()
    return path


def _mock_session():
    session = mock.MagicMock()
    session.sparkContext._jsc.sc.return_value.isStopped.return_value = False
    session.streams.active = []
    return session


@pytest.fixture(autouse=True)
def session_builder():
    """A mocked SparkSession builder and SparkContext, with no worker session carried
    between tests."""
    deltalake._worker_spark = None
    deltalake._worker_spark_activities = 0
    deltalake._replace_worker_jvm = False
    with mock.patch.object(
        deltalake, "SparkSession"
    ) as session_class, mock.patch.object(deltalake, "SparkContext"):
        builder = (
            session_class.builder.appName.return_value.enableHiveSupport.return_value
        )
        builder.getOrCreate.return_value = _mock_session()
        yield builder
    deltalake._worker_spark = None
    deltalake._worker_spark_activities = 0
    deltalake._replace_worker_jvm = False


def _run_in_session(
    body,
    *,
    health_file,
    on_spark_failure,
    session_error=None,
    cancel=False,
    env=None,
):
    """Run `body(spark)` inside spark_activity_session in an activity context that,
    like the ingest activity, takes cancellation without a thread exception.
    `session_error` is raised by getOrCreate instead of a session being handed back;
    `cancel` puts the activity in the cancelled state before it starts."""
    env = env or ActivityEnvironment()
    if cancel:
        env.cancel()

    @activity.defn(name="test", no_thread_cancel_exception=True)
    def run():
        with spark_activity_session("Test", health_file, on_spark_failure) as spark:
            body(spark)

    if session_error is not None:
        builder = deltalake.SparkSession.builder.appName.return_value
        builder.enableHiveSupport.return_value.getOrCreate.side_effect = session_error
    env.run(run)


def test_unreachable_spark_marks_the_pod_unhealthy_and_stops_the_worker(health_file):
    on_spark_failure = mock.Mock()

    with pytest.raises(Py4JError):
        _run_in_session(
            lambda spark: None,
            health_file=health_file,
            on_spark_failure=on_spark_failure,
            session_error=Py4JError("gateway is not connected"),
        )

    assert "gateway is not connected" in health_file.read_text()
    on_spark_failure.assert_called_once_with()


def test_ordinary_activity_failure_leaves_the_worker_polling(health_file):
    """A failure that isn't a Spark connectivity problem is the retry policy's
    business: this pod is fine and must keep taking work."""
    on_spark_failure = mock.Mock()

    def body(spark):
        raise ValueError("unparsable batch")

    with pytest.raises(ValueError):
        _run_in_session(
            body, health_file=health_file, on_spark_failure=on_spark_failure
        )

    assert health_file.read_text() == ""
    on_spark_failure.assert_not_called()


def test_activities_share_the_worker_session(health_file, session_builder):
    """Each Spark context loads its own Hive metastore client, which the JVM keeps
    until it exits, so a context per activity would leak a client per activity."""
    for _ in range(2):
        _run_in_session(
            lambda spark: None, health_file=health_file, on_spark_failure=mock.Mock()
        )

    session_builder.getOrCreate.assert_called_once_with()
    session_builder.getOrCreate.return_value.stop.assert_not_called()
    deltalake.SparkContext._gateway.shutdown.assert_not_called()


@pytest.mark.parametrize("cancel", [False, True], ids=["success", "cancelled"])
def test_the_activitys_spark_work_ends_with_it(health_file, session_builder, cancel):
    session = session_builder.getOrCreate.return_value
    query = mock.Mock()
    session.streams.active = [query]

    if cancel:
        with pytest.raises(CancelledError):
            _run_in_session(
                lambda spark: deltalake.raise_if_cancelled(),
                health_file=health_file,
                on_spark_failure=mock.Mock(),
                cancel=True,
            )
    else:
        _run_in_session(
            lambda spark: None, health_file=health_file, on_spark_failure=mock.Mock()
        )

    query.stop.assert_called_once_with()
    session.catalog.clearCache.assert_called_once_with()
    session.stop.assert_not_called()


def _fail(spark):
    raise ValueError("unparsable batch")


def _fail_cleanup(spark):
    spark.catalog.clearCache.side_effect = RuntimeError("clearCache failed")


def _stop_context(spark):
    spark.sparkContext._jsc.sc.return_value.isStopped.return_value = True


def _stop_context_from_python(spark):
    spark.sparkContext._jsc = None


@pytest.mark.parametrize(
    "body",
    [_fail, _fail_cleanup, _stop_context, _stop_context_from_python],
    ids=["failed", "failed-cleanup", "stopped", "stopped-from-python"],
)
def test_the_next_activity_gets_a_new_jvm(health_file, session_builder, body):
    """A session that may be broken is replaced, and never without its JVM, since the
    JVM would keep the old context's Hive client. The JVM outlives the activity,
    which Temporal reports after it returns, formatting its Spark error in the JVM."""
    first, second = _mock_session(), _mock_session()
    session_builder.getOrCreate.side_effect = [first, second]
    gateway = deltalake.SparkContext._gateway
    try:
        _run_in_session(body, health_file=health_file, on_spark_failure=mock.Mock())
    except ValueError:
        pass
    gateway.shutdown.assert_not_called()

    sessions = []
    _run_in_session(
        sessions.append, health_file=health_file, on_spark_failure=mock.Mock()
    )

    first.stop.assert_called_once_with()
    gateway.shutdown.assert_called_once_with()
    gateway.proc.stdin.close.assert_called_once_with()
    assert deltalake.SparkContext._gateway is None
    assert sessions == [second]


def test_the_jvm_is_replaced_after_a_set_number_of_activities(
    health_file, session_builder, monkeypatch
):
    monkeypatch.setattr(deltalake, "RECYCLE_AFTER_ACTIVITIES", 2)
    first, second = _mock_session(), _mock_session()
    session_builder.getOrCreate.side_effect = [first, second]

    sessions = []
    for _ in range(3):
        _run_in_session(
            sessions.append, health_file=health_file, on_spark_failure=mock.Mock()
        )

    assert sessions == [first, first, second]


def test_cancellation_keeps_the_worker_session(health_file, session_builder):
    """The cancel stops the activity's Spark jobs rather than its py4j call, so the
    session is left as healthy as after any other activity."""
    with pytest.raises(CancelledError):
        _run_in_session(
            lambda spark: deltalake.raise_if_cancelled(),
            health_file=health_file,
            on_spark_failure=mock.Mock(),
            cancel=True,
        )
    sessions = []
    _run_in_session(
        sessions.append, health_file=health_file, on_spark_failure=mock.Mock()
    )

    session_builder.getOrCreate.assert_called_once_with()
    assert sessions == [session_builder.getOrCreate.return_value]
    deltalake.SparkContext._gateway.shutdown.assert_not_called()


def test_a_cancel_cancels_the_running_spark_jobs(health_file):
    env = ActivityEnvironment()
    jobs_cancelled = threading.Event()
    spark_context = deltalake.SparkContext._active_spark_context
    spark_context.cancelAllJobs.side_effect = jobs_cancelled.set

    def body(spark):
        env.cancel()
        assert jobs_cancelled.wait(5)
        raise _JvmSideError()

    with pytest.raises(CancelledError):
        _run_in_session(
            body, health_file=health_file, on_spark_failure=mock.Mock(), env=env
        )


def test_spark_work_that_outlives_the_cancel_ends_the_jvm(health_file, monkeypatch):
    monkeypatch.setattr(deltalake, "CANCEL_GRACE_SECONDS", 0)
    env = ActivityEnvironment()
    killed = threading.Event()
    deltalake.SparkContext._gateway.proc.kill.side_effect = killed.set
    on_spark_failure = mock.Mock()

    def body(spark):
        env.cancel()
        assert killed.wait(5)
        raise Py4JError("Answer from Java side is empty")

    with pytest.raises(CancelledError):
        _run_in_session(
            body, health_file=health_file, on_spark_failure=on_spark_failure, env=env
        )

    assert health_file.read_text() == ""
    on_spark_failure.assert_not_called()


class _JvmSideError(Py4JJavaError):
    """A Py4JJavaError without a live gateway (the real one stringifies via py4j)."""

    def __init__(self):
        Exception.__init__(self, "java.nio.file.AccessDeniedException")

    def __str__(self):
        return "java.nio.file.AccessDeniedException"


def test_jvm_side_error_leaves_the_worker_polling(health_file):
    """A Py4JJavaError (S3 AccessDenied, bad SQL) means the gateway answered: the
    pod is fine, so it is the retry policy's business, not a restart."""
    on_spark_failure = mock.Mock()

    def body(spark):
        raise _JvmSideError()

    with pytest.raises(Py4JJavaError):
        _run_in_session(
            body, health_file=health_file, on_spark_failure=on_spark_failure
        )

    assert health_file.read_text() == ""
    on_spark_failure.assert_not_called()


def test_jvm_error_building_the_session_marks_the_pod_unhealthy(health_file):
    """No session means the JVM itself is broken, whatever py4j calls the error."""
    on_spark_failure = mock.Mock()

    with pytest.raises(Py4JJavaError):
        _run_in_session(
            lambda spark: None,
            health_file=health_file,
            on_spark_failure=on_spark_failure,
            session_error=_JvmSideError(),
        )

    assert "AccessDeniedException" in health_file.read_text()
    on_spark_failure.assert_called_once_with()


def test_cancellation_does_not_stop_the_worker(health_file):
    """A Temporal cancel that lands mid-Spark surfaces as whatever the torn-down py4j
    call raises (issue #458), so it can look exactly like an unreachable JVM. Spark is
    healthy here — cancelling one activity must not take the worker down with it."""
    on_spark_failure = mock.Mock()

    def body(spark):
        raise Py4JError("connection reset")

    with pytest.raises(CancelledError):
        _run_in_session(
            body,
            health_file=health_file,
            on_spark_failure=on_spark_failure,
            cancel=True,
        )

    assert health_file.read_text() == ""
    on_spark_failure.assert_not_called()
