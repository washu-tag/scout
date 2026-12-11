"""`spark_activity_session` against real PySpark: activities share one Spark context
in one JVM and leave no streaming query or cached data behind; a cancel stops the
running Spark job, including one inside a foreachBatch, without breaking the py4j
connection or the session; and a failed activity, a stopped context, the activity
limit and Spark work that outlives a cancel each get the next activity a new JVM,
while a failed activity's Spark error can still be formatted after it returns, as
Temporal does to report it. Runs in a subprocess, so the suite's shared session is
untouched.
"""

import subprocess
import sys
import textwrap

ESCALATION = "--- spark work that outlives the cancel ---"

SCRIPT = textwrap.dedent(
    """
    import sys
    import threading
    import time

    from pyspark import SparkContext
    from pyspark.errors import AnalysisException
    from temporalio import activity
    from temporalio.exceptions import CancelledError
    from temporalio.testing import ActivityEnvironment

    from hl7scout.hl7extractor import deltalake
    from hl7scout.hl7extractor.deltalake import spark_activity_session

    def run(body, cancel_after=None):
        env = ActivityEnvironment()

        @activity.defn(name="test", no_thread_cancel_exception=True)
        def run_activity():
            with spark_activity_session("Test") as spark:
                if cancel_after is not None:
                    threading.Timer(cancel_after, env.cancel).start()
                return body(spark)

        return env.run(run_activity)

    def seconds_to_stop_after_cancel(body, cancel_after):
        start = time.monotonic()
        try:
            run(body, cancel_after)
        except CancelledError:
            return time.monotonic() - start - cancel_after
        raise AssertionError("expected CancelledError")

    def jvm_pid():
        return SparkContext._gateway.proc.pid

    def long_job(spark):
        spark.range(0, 1 << 40, 1, 2).selectExpr("max(id)").collect()

    def long_batch(spark):
        spark.range(3).write.mode("overwrite").parquet("source")
        (
            spark.readStream.schema("id long").parquet("source")
            .writeStream.foreachBatch(lambda df, batch_id: long_job(spark))
            .option("checkpointLocation", "checkpoint")
            .trigger(availableNow=True)
            .start()
            .awaitTermination()
        )

    def leave_work_behind(spark):
        spark.range(10).createOrReplaceTempView("numbers")
        spark.catalog.cacheTable("numbers")
        spark.readStream.format("rate").load().writeStream.format("noop").start()
        return spark

    spark = run(leave_work_behind)
    pid = jvm_pid()
    assert not spark.streams.active
    assert not spark.catalog.isCached("numbers")
    assert run(lambda s: s) is spark

    for body, cancel_after in ((long_job, 2), (long_batch, 5)):
        assert seconds_to_stop_after_cancel(body, cancel_after) < 10
        assert run(lambda s: s) is spark
        assert not spark.streams.active
        assert spark.range(3).count() == 3
    assert jvm_pid() == pid

    try:
        run(lambda s: s.read.text("missing"))
        raise AssertionError("expected AnalysisException")
    except AnalysisException as e:
        assert "PATH_NOT_FOUND" in str(e)
    spark = run(lambda s: s)
    assert jvm_pid() != pid
    pid = jvm_pid()

    spark.sparkContext._jsc.sc().stop()
    spark = run(lambda s: s)
    assert jvm_pid() != pid
    pid = jvm_pid()
    assert spark.range(3).count() == 3

    deltalake.RECYCLE_AFTER_ACTIVITIES = deltalake._worker_spark_activities + 1
    assert run(lambda s: s) is spark
    deltalake.RECYCLE_AFTER_ACTIVITIES = 100
    spark = run(lambda s: s)
    assert jvm_pid() != pid
    pid = jvm_pid()

    print("ESCALATION", file=sys.stderr, flush=True)
    deltalake.CANCEL_GRACE_SECONDS = 2
    sleep = lambda s: s._jvm.java.lang.Thread.sleep(600000)
    assert seconds_to_stop_after_cancel(sleep, 1) < 10
    spark = run(lambda s: s)
    assert jvm_pid() != pid
    assert spark.range(3).count() == 3
    """
).replace("ESCALATION", ESCALATION)


def test_worker_session_lifecycle(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stderr[-4000:]
    before_escalation = result.stderr.split(ESCALATION)[0]
    for error in (
        "Exception while sending command",
        "Error ending the activity's Spark work",
        "Error stopping spark",
    ):
        assert error not in before_escalation, before_escalation[-4000:]
