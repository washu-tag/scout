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

import os
import tempfile
import threading
import time
from unittest import mock

import pytest
from py4j.protocol import Py4JError, Py4JJavaError, Py4JNetworkError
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
def session_builder(tmp_path):
    """A mocked SparkSession builder and SparkContext, with no worker session carried
    between tests."""
    deltalake._worker_spark = None
    deltalake._worker_local_dir = None
    deltalake._worker_spark_activities = 0
    deltalake._replace_worker_jvm = False
    with mock.patch.object(
        deltalake, "SparkSession"
    ) as session_class, mock.patch.object(deltalake, "SparkContext"), mock.patch.object(
        tempfile, "tempdir", str(tmp_path)
    ):
        builder = session_class.builder.appName.return_value
        builder.config.return_value = builder
        builder.enableHiveSupport.return_value = builder
        builder.getOrCreate.return_value = _mock_session()
        yield builder
    deltalake._worker_spark = None
    deltalake._worker_local_dir = None
    deltalake._worker_spark_activities = 0
    deltalake._replace_worker_jvm = False


def _in_jvm_call(fn):
    """Call ``fn`` from a frame that looks like a py4j call into the JVM."""
    namespace = {"__name__": "py4j.java_gateway", "fn": fn}
    exec("def call():\n    return fn()\n", namespace)
    return namespace["call"]()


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
        builder.getOrCreate.side_effect = session_error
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
    checkpointed = mock.Mock()
    session.sparkContext._jsc.getPersistentRDDs.return_value = {7: checkpointed}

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
    checkpointed.unpersist.assert_called_once_with(False)
    session.stop.assert_not_called()


def _fail_in_spark(spark):
    raise _JvmSideError()


def _lose_jvm(spark):
    isStopped = spark.sparkContext._jsc.sc.return_value.isStopped
    isStopped.side_effect = Py4JNetworkError("Error while sending or receiving")


def _fail_cleanup(spark):
    spark.catalog.clearCache.side_effect = RuntimeError("clearCache failed")


def _stop_context(spark):
    spark.sparkContext._jsc.sc.return_value.isStopped.return_value = True


def _stop_context_from_python(spark):
    spark.sparkContext._jsc = None


@pytest.mark.parametrize(
    "body",
    [
        _fail_in_spark,
        _fail_cleanup,
        _stop_context,
        _stop_context_from_python,
        _lose_jvm,
    ],
    ids=["failed", "failed-cleanup", "stopped", "stopped-from-python", "jvm-gone"],
)
def test_the_next_activity_gets_a_new_jvm(health_file, session_builder, body):
    """A session that may be broken is replaced, and never without its JVM, since the
    JVM would keep the old context's Hive client. The JVM outlives the activity,
    which Temporal reports after it returns, formatting its Spark error in the JVM.
    A JVM that is gone by then is replaced too, without restarting the pod."""
    first, second = _mock_session(), _mock_session()
    session_builder.getOrCreate.side_effect = [first, second]
    gateway = deltalake.SparkContext._gateway
    on_spark_failure = mock.Mock()
    try:
        _run_in_session(body, health_file=health_file, on_spark_failure=mock.Mock())
    except Py4JJavaError:
        pass
    gateway.shutdown.assert_not_called()
    local_dir = deltalake._worker_local_dir
    assert local_dir is not None

    sessions = []
    _run_in_session(
        sessions.append, health_file=health_file, on_spark_failure=on_spark_failure
    )

    first.stop.assert_called_once_with()
    gateway.shutdown.assert_called_once_with()
    gateway.proc.stdin.close.assert_called_once_with()
    gateway.proc.kill.assert_not_called()
    assert deltalake.SparkContext._gateway is None
    assert sessions == [second]
    assert health_file.read_text() == ""
    on_spark_failure.assert_not_called()
    assert deltalake._worker_local_dir != local_dir
    assert not os.path.exists(local_dir)


def test_a_failure_outside_spark_keeps_the_worker_session(health_file, session_builder):
    """A data error leaves the session as healthy as a success does."""
    with pytest.raises(ValueError):
        _run_in_session(
            lambda spark: _raise(ValueError("No HL7 files found")),
            health_file=health_file,
            on_spark_failure=mock.Mock(),
        )
    sessions = []
    _run_in_session(
        sessions.append, health_file=health_file, on_spark_failure=mock.Mock()
    )

    session_builder.getOrCreate.assert_called_once_with()
    assert sessions == [session_builder.getOrCreate.return_value]


def test_a_jvm_that_does_not_stop_is_killed(health_file, session_builder, monkeypatch):
    monkeypatch.setattr(deltalake, "JVM_STOP_SECONDS", 0.2)
    first, second = _mock_session(), _mock_session()
    session_builder.getOrCreate.side_effect = [first, second]
    gateway = deltalake.SparkContext._gateway
    killed = threading.Event()
    gateway.proc.kill.side_effect = killed.set
    first.stop.side_effect = lambda: killed.wait(5)
    with pytest.raises(Py4JJavaError):
        _run_in_session(
            _fail_in_spark, health_file=health_file, on_spark_failure=mock.Mock()
        )

    sessions = []
    _run_in_session(
        sessions.append, health_file=health_file, on_spark_failure=mock.Mock()
    )

    gateway.proc.kill.assert_called_once_with()
    gateway.proc.stdin.close.assert_not_called()
    assert sessions == [second]


def _raise(error):
    raise error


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


def _cancelled_spark_work_kills_the_jvm(spark, env, killed):
    env.cancel()
    _in_jvm_call(lambda: killed.wait(5))
    raise Py4JError("Answer from Java side is empty")


def _cleanup_outlives_the_cancel(spark, env, killed):
    """Cleanup that succeeds just as the watcher ends the JVM."""
    spark.catalog.clearCache.side_effect = lambda: _in_jvm_call(lambda: killed.wait(5))
    env.cancel()
    deltalake.raise_if_cancelled()


@pytest.mark.parametrize(
    "body",
    [_cancelled_spark_work_kills_the_jvm, _cleanup_outlives_the_cancel],
    ids=["during-work", "during-cleanup"],
)
def test_spark_work_that_outlives_the_cancel_ends_the_jvm(
    health_file, session_builder, monkeypatch, body
):
    """The next activity gets a new JVM, however the activity ended."""
    monkeypatch.setattr(deltalake, "CANCEL_GRACE_SECONDS", 0)
    first, second = _mock_session(), _mock_session()
    session_builder.getOrCreate.side_effect = [first, second]
    env = ActivityEnvironment()
    killed = threading.Event()
    deltalake.SparkContext._gateway.proc.kill.side_effect = killed.set
    on_spark_failure = mock.Mock()

    with pytest.raises(CancelledError):
        _run_in_session(
            lambda spark: body(spark, env, killed),
            health_file=health_file,
            on_spark_failure=on_spark_failure,
            env=env,
        )
    assert killed.is_set()
    sessions = []
    _run_in_session(
        sessions.append, health_file=health_file, on_spark_failure=on_spark_failure
    )

    assert sessions == [second]
    first.stop.assert_called_once_with()
    assert health_file.read_text() == ""
    on_spark_failure.assert_not_called()


def test_python_work_that_outlives_the_cancel_keeps_the_jvm(
    health_file, session_builder, monkeypatch
):
    """Work outside the JVM, such as downloading zips, stops at the next cancel
    check; ending the JVM would not stop it sooner."""
    monkeypatch.setattr(deltalake, "CANCEL_GRACE_SECONDS", 0)
    env = ActivityEnvironment()
    gateway = deltalake.SparkContext._gateway

    def body(spark):
        env.cancel()
        time.sleep(3)
        deltalake.raise_if_cancelled()

    with pytest.raises(CancelledError):
        _run_in_session(
            body, health_file=health_file, on_spark_failure=mock.Mock(), env=env
        )
    sessions = []
    _run_in_session(
        sessions.append, health_file=health_file, on_spark_failure=mock.Mock()
    )

    gateway.proc.kill.assert_not_called()
    assert sessions == [session_builder.getOrCreate.return_value]


def test_cleanup_is_not_cancelled(health_file, session_builder):
    """Once the activity ends its Spark work, the watcher stops cancelling jobs, so a
    cancel can't fail the cleanup and cost the worker its JVM."""
    env = ActivityEnvironment()
    session = session_builder.getOrCreate.return_value
    cancel_all = deltalake.SparkContext._active_spark_context.cancelAllJobs
    calls_during_cleanup = []

    def clear_cache():
        before = cancel_all.call_count
        time.sleep(2.5)
        calls_during_cleanup.append(cancel_all.call_count - before)

    session.catalog.clearCache.side_effect = clear_cache

    def body(spark):
        env.cancel()
        time.sleep(2.5)
        deltalake.raise_if_cancelled()

    with pytest.raises(CancelledError):
        _run_in_session(
            body, health_file=health_file, on_spark_failure=mock.Mock(), env=env
        )

    assert cancel_all.call_count > 0
    assert calls_during_cleanup == [0]


def test_a_cancel_stops_the_zip_downloads(tmp_path):
    env = ActivityEnvironment()
    fs = mock.Mock()
    fs.download.side_effect = lambda *args: env.cancel()
    zip_map = {"s3a://bucket/a.zip": [], "s3a://bucket/b.zip": []}

    @activity.defn(name="test", no_thread_cancel_exception=True)
    def download():
        deltalake.download_and_extract_zips(zip_map, str(tmp_path))

    with mock.patch.object(
        deltalake, "S3FileSystem", return_value=fs
    ), mock.patch.object(deltalake.zipfile, "ZipFile"):
        with pytest.raises(CancelledError):
            env.run(download)

    fs.download.assert_called_once()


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
