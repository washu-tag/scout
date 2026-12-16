import contextvars
import logging
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from delta.tables import DeltaTable
from py4j.protocol import Py4JError, Py4JJavaError
from pyspark import SparkContext
from pyspark.errors import PySparkException
from pyspark.sql import SparkSession, Column, DataFrame, Window
from pyspark.sql import functions as F
from s3fs import S3FileSystem
from temporalio import activity
from temporalio.exceptions import ApplicationError, CancelledError

from hl7scout.db import write_errors, write_successes
from .activityutils import raise_if_cancelled
from .schemautils import (
    split_and_transform_repeated_field,
    extract_person_names_from_xpn,
    extract_person_names_from_xcn,
    extract_person_names_from_cnn,
    read_first_struct_name_friendly,
    read_struct_of_names_friendly,
    struct_with_nulls,
)
from .dataextraction import process_derivative_data
from .hl7reader import read_hl7
from .sparkutils import (
    CONTENT_HASH_COL,
    merge_df_into_dt_on_column,
    with_content_hash,
)

import os
import tempfile
import zipfile


suffixes = {
    "addendum": ["ADT", "ADN"],
    "findings": ["GDT"],
    "impression": ["IMP"],
    "technician_note": ["TCM"],
}


def parse_s3_zip_paths(hl7_file_paths: list[str]) -> dict[str, list[str]]:
    """Parse S3 zip paths into a dictionary mapping zip files to their contents."""
    zip_map = defaultdict(list)
    for path in hl7_file_paths:
        zip_path, hl7_inside_zip = path.split(".zip/")
        zip_map[f"{zip_path}.zip"].append(hl7_inside_zip)
    return zip_map


def download_and_extract_zips(zip_map, local_dir):
    """Download and extract zip files from S3 to a local directory."""
    fs = S3FileSystem()
    extracted_files = []
    for s3_zip_path, hl7_files in zip_map.items():
        raise_if_cancelled()
        local_zip = os.path.join(local_dir, os.path.basename(s3_zip_path))
        fs.download(s3_zip_path, local_zip)
        with zipfile.ZipFile(local_zip, "r") as z:
            for hl7_file in hl7_files:
                out_path = os.path.join(local_dir, hl7_file)
                z.extract(hl7_file, local_dir)
                extracted_files.append((out_path, f"{s3_zip_path}/{hl7_file}"))
    return extracted_files


def extract_observation_id_suffix_content(column, suffix_list):
    """Assemble a report section from the pos-sorted obx_rows array: the obx_5 values
    of the rows whose OBX-3 suffix matches, joined in file order (concat_ws skips
    NULL values, matching the old collect_list behavior)."""
    return F.concat_ws(
        "\n",
        F.transform(
            F.filter("obx_rows", lambda r: r["obx_3_suffix"].isin(suffix_list)),
            lambda r: r["obx_5"],
        ),
    ).alias(f"report_section_{column.lower()}")


# Whenever this method is being used, it is partially to emphasize that the objects
# accessed are *NOT* proper CNN datatypes. We have separated components for OBR-32,
# OBR-33, OBR-34, and OBR-35 that should be separated subcomponents in the standard.
# In addition, even if we assume that's a simple mistake, there are more subcomponents
# with values than are allowed by the CNN data type.
def extract_people_from_obr_field(column: str) -> Column:
    return extract_person_names_from_cnn(
        column, lambda name: name.family_name.isNotNull()
    )


_worker_spark: Optional[SparkSession] = None
_worker_local_dir: Optional[str] = None
_worker_spark_activities = 0
_replace_worker_jvm = False
RECYCLE_AFTER_ACTIVITIES = 100
CANCEL_GRACE_SECONDS = 300
JVM_STOP_SECONDS = 60


def _start_thread(target: Callable[..., None], *args) -> threading.Thread:
    """Start a daemon thread that runs in the caller's activity context."""
    thread = threading.Thread(
        target=contextvars.copy_context().run, args=(target, *args), daemon=True
    )
    thread.start()
    return thread


def _stop_spark(session: SparkSession, gateway) -> None:
    for stop in (session.stop, gateway.shutdown):
        try:
            stop()
        except Exception as e:
            activity.logger.error("Error stopping spark", exc_info=e)


def _end_worker_jvm() -> None:
    """Stop the worker's Spark session and end the JVM under it, so the next activity
    starts both anew. The JVM keeps the Hive metastore client of every Spark context
    it ran until it exits, so a context is never replaced on its own."""
    global _worker_spark, _worker_local_dir, _worker_spark_activities
    global _replace_worker_jvm
    session, _worker_spark = _worker_spark, None
    local_dir, _worker_local_dir = _worker_local_dir, None
    _worker_spark_activities = 0
    _replace_worker_jvm = False
    gateway = SparkContext._gateway
    activity.logger.info("Ending the Spark JVM")
    stopping = _start_thread(_stop_spark, session, gateway)
    stopping.join(JVM_STOP_SECONDS)
    if stopping.is_alive():
        activity.logger.error("Spark did not stop; killing its JVM")
        gateway.proc.kill()
        stopping.join(JVM_STOP_SECONDS)
    else:
        gateway.proc.stdin.close()
    try:
        gateway.proc.wait(timeout=JVM_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        gateway.proc.kill()
        gateway.proc.wait()
    SparkContext._gateway = None
    SparkContext._jvm = None
    SparkContext._active_spark_context = None
    if local_dir is not None:
        shutil.rmtree(local_dir, ignore_errors=True)


def _worker_jvm_usable() -> bool:
    jsc = _worker_spark.sparkContext._jsc
    try:
        return jsc is not None and not jsc.sc().isStopped()
    except Py4JError:
        return False


def _worker_spark_session(app_name: str) -> SparkSession:
    """The worker's long-lived Spark session, replaced with its JVM if the last
    activity asked for that, its context stopped or its JVM is gone. Each JVM keeps
    its local files in a directory of its own, removed with the JVM."""
    global _worker_spark, _worker_local_dir, _worker_spark_activities
    if _worker_spark is not None and (_replace_worker_jvm or not _worker_jvm_usable()):
        _end_worker_jvm()
    if _worker_spark is None:
        activity.logger.info("Creating Spark session")
        local_dir = tempfile.mkdtemp(prefix="spark-worker-")
        try:
            _worker_spark = (
                SparkSession.builder.appName(app_name)
                .config("spark.local.dir", local_dir)
                .config("spark.hadoop.hive.exec.scratchdir", f"{local_dir}/hive")
                .config(
                    "spark.hadoop.hive.exec.local.scratchdir", f"{local_dir}/hive-local"
                )
                .config(
                    "spark.hadoop.hive.downloaded.resources.dir",
                    f"{local_dir}/hive-resources",
                )
                .enableHiveSupport()
                .getOrCreate()
            )
        except BaseException:
            shutil.rmtree(local_dir, ignore_errors=True)
            raise
        _worker_local_dir = local_dir
    _worker_spark_activities += 1
    return _worker_spark


@dataclass
class _ActivityWatch:
    """What an activity and its watcher thread share."""

    activity_thread: int
    done: threading.Event = field(default_factory=threading.Event)
    ending: bool = False
    killed_jvm: bool = False


def _in_jvm_call(thread_id: int) -> bool:
    """Whether the thread is waiting on a py4j call into the JVM."""
    frame = sys._current_frames().get(thread_id)
    while frame is not None:
        if frame.f_globals.get("__name__", "").startswith("py4j."):
            return True
        frame = frame.f_back
    return False


def _watch_activity(watch: _ActivityWatch) -> None:
    """Heartbeat until the activity is done. Once it's cancelled, keep cancelling its
    Spark jobs until it ends its Spark work, and end the JVM if the activity has
    waited on one call into it for CANCEL_GRACE_SECONDS."""
    cancelled = False
    in_jvm_since = None
    while not watch.done.wait(1):
        try:
            activity.heartbeat()
        except Exception as e:
            activity.logger.warning("Error heartbeating", exc_info=e)
        if not activity.is_cancelled():
            continue
        if not cancelled:
            activity.logger.info("Activity cancelled; cancelling its Spark jobs")
            cancelled = True
        if not _in_jvm_call(watch.activity_thread):
            in_jvm_since = None
        elif in_jvm_since is None:
            in_jvm_since = time.monotonic()
        elif time.monotonic() - in_jvm_since > CANCEL_GRACE_SECONDS:
            activity.logger.error("Spark work kept running after the cancel")
            try:
                SparkContext._gateway.proc.kill()
            except Exception as e:
                activity.logger.error("Error ending the Spark JVM", exc_info=e)
                in_jvm_since = None
                continue
            watch.killed_jvm = True
            return
        if watch.ending:
            continue
        try:
            SparkContext._active_spark_context.cancelAllJobs()
        except Exception as e:
            activity.logger.warning("Error cancelling Spark jobs", exc_info=e)


def _end_activity_spark_work(spark: SparkSession) -> bool:
    """Stop the streaming queries and drop the cached and checkpointed data an
    activity left in the shared session. False if that failed."""
    try:
        for query in spark.streams.active:
            query.stop()
        spark.catalog.clearCache()
        for rdd in spark.sparkContext._jsc.getPersistentRDDs().values():
            rdd.unpersist(False)
        return True
    except Exception as e:
        activity.logger.error("Error ending the activity's Spark work", exc_info=e)
        return False


@contextmanager
def spark_activity_session(
    app_name: str,
    health_file: Optional[Path] = None,
    on_spark_failure: Optional[Callable[[], None]] = None,
):
    """Yield a Hive-enabled Spark session for a Temporal activity, owning the full
    session lifecycle + error-handling contract for the ingest activity:

    * hand out the worker's long-lived session and heartbeat while the activity runs.
      The activity takes cancellation without a thread exception
      (``no_thread_cancel_exception``), so a cancel never lands inside a py4j call:
      it cancels the activity's Spark jobs instead, and the activity stops at the
      failed job or its next ``raise_if_cancelled()``;
    * classify any failure by *cancellation state*, not exception type (issue #458),
      since a cancel surfaces as whatever the cancelled Spark work raised:

        - if cancelled: do *not* touch ``health_file``; re-raise as a Temporal
          ``CancelledError`` so the activity is recorded Cancelled — never a phantom
          success, never a retryable failure;
        - else on a genuine Spark connectivity failure (``Py4JError`` other than
          ``Py4JJavaError``, or ``ConnectionError``): append the message to ``health_file`` (marking the pod
          unhealthy so k8s restarts it), invoke ``on_spark_failure``, and re-raise;
        - else (any other error, including a genuine ``TimeoutError``): re-raise so
          Temporal's retry policy fires;

    * on the way out, stop the activity's streaming queries and drop its cached and
      checkpointed data, but keep the session. After an activity that failed in
      Spark, a failed cleanup, a JVM ended after a cancel, a stopped or unreachable
      context, or every RECYCLE_AFTER_ACTIVITIES activities, the next activity ends
      the session's JVM and starts a new one.

    ``on_spark_failure`` gets called when the spark JVM is unreachable. The
    callback runs on the activity's worker thread; it must not block.
    """
    global _replace_worker_jvm
    spark = None
    spark_failed = False
    watch = _ActivityWatch(threading.get_ident())
    watcher = _start_thread(_watch_activity, watch)
    try:
        spark = _worker_spark_session(app_name)
        yield spark
    except Exception as e:
        if activity.is_cancelled():
            activity.logger.info(
                "Activity %s cancelled; propagating cancellation", app_name
            )
            if isinstance(e, CancelledError):
                raise
            # Re-raise as a Temporal cancellation so the activity is recorded Cancelled
            # (not a phantom success, not a retryable failure). Do NOT touch health_file.
            raise CancelledError("Activity cancelled during Spark work") from e
        spark_failed = isinstance(e, (Py4JError, PySparkException))
        # Not cancelled: a genuine Spark connectivity failure marks the pod unhealthy so
        # k8s restarts it. Py4JJavaError subclasses Py4JError but, once a session exists,
        # is a JVM-side failure (e.g. S3 AccessDenied) for Temporal's retries.
        if isinstance(e, ConnectionError) or (
            isinstance(e, Py4JError)
            and (spark is None or not isinstance(e, Py4JJavaError))
        ):
            activity.logger.error("Spark error in %s. Marking pod unhealthy.", app_name)
            try:
                message = str(e)
            except Exception:
                message = "Unknown error"
            if health_file is not None:
                # Write the error message to the health file
                with health_file.open("a") as f:
                    f.write(message + "\n")
            if on_spark_failure is not None:
                try:
                    on_spark_failure()
                except Exception:
                    activity.logger.exception("Error reporting Spark failure to worker")
            raise
        # Anything else (including a real TimeoutError) is re-raised untouched so
        # Temporal's retry policy fires.
        activity.logger.exception("Error in %s", app_name, exc_info=e)
        raise
    finally:
        watch.ending = True
        ended = spark is not None and _end_activity_spark_work(spark)
        watch.done.set()
        watcher.join()
        # The JVM is ended when the next activity starts: Temporal formats this
        # activity's Spark error after it returns, and that needs the JVM.
        _replace_worker_jvm = spark is not None and (
            spark_failed
            or not ended
            or watch.killed_jvm
            or _worker_spark_activities >= RECYCLE_AFTER_ACTIVITIES
        )


def merge_report_df_into_table(
    spark: SparkSession, report_df: DataFrame, report_table_name: str
) -> bool:
    """Upsert extracted report rows into ``default.<report_table_name>`` (issue #482).

    Adds the bookkeeping columns (``updated``, ``content_hash``), creates the table if
    needed, drops incoming rows whose (source_file, year) already exists with an
    identical content_hash (pre-merge anti-join — an identical re-ingest produces NO
    commit, no CDF, and therefore no derivative-table churn), and merges the remainder
    with a conditional matched-update as a race/retry safety belt: even if an identical
    row slips past the anti-join (concurrent merge, Temporal activity retry), the
    matched clause updates nothing and emits no CDF event.

    Returns True iff a merge commit was executed.
    """
    full_name = f"default.{report_table_name}"
    df = with_content_hash(report_df.withColumn("updated", F.current_timestamp()))

    table_exists = spark.catalog.tableExists(full_name)
    (
        DeltaTable.createIfNotExists(spark)
        .tableName(full_name)
        .property("delta.enableChangeDataFeed", "true")
        .addColumns(df.schema)
        .partitionedBy("year")
        .execute()
    )

    df_to_merge = df
    if table_exists:
        if CONTENT_HASH_COL not in spark.table(full_name).columns:
            # One-time, metadata-only migration for tables created before this
            # column existed. Explicit ALTER (rather than merge-time schema
            # evolution) so t.content_hash is guaranteed resolvable in the matched
            # condition and the projection below is uniform.
            spark.sql(
                f"ALTER TABLE {full_name} ADD COLUMNS ({CONTENT_HASH_COL} STRING)"
            )
        # The anti-join requires year equality, so an incoming row can only match an
        # existing row in the same year partition. Restrict `existing` to the batch's
        # years (year is the partition column, so Delta prunes the scan to those dirs)
        # rather than reading/shuffling all of history on every ingest. NULL-year rows
        # are excluded — they never anti-match anyway (plain `=` below) and always fall
        # through to insert; an all-NULL-year batch yields empty `existing`, so
        # everything merges, matching the unfiltered behavior. `df` is cached at the
        # call site, so this distinct() is a cheap job over materialized data.
        batch_years = [
            row.year
            for row in df.select("year").distinct().collect()
            if row.year is not None
        ]
        existing = (
            spark.table(full_name)
            .where(F.col("year").isin(batch_years))
            .select(
                F.col("source_file").alias("_existing_source_file"),
                F.col("year").alias("_existing_year"),
                F.col(CONTENT_HASH_COL).alias("_existing_content_hash"),
            )
        )
        # Plain `=` on source_file/year mirrors the MERGE match condition exactly
        # (a NULL-year row never matches and still falls through to insert, as
        # today); null-safe `<=>` only on the hash, so a NULL legacy hash never
        # suppresses its one-time backfill update.
        unchanged = (
            (F.col("source_file") == F.col("_existing_source_file"))
            & (F.col("year") == F.col("_existing_year"))
            & F.col(CONTENT_HASH_COL).eqNullSafe(F.col("_existing_content_hash"))
        )
        df_to_merge = df.join(existing, on=unchanged, how="left_anti").cache()

    try:
        if table_exists and df_to_merge.isEmpty():
            return False  # nothing new or changed: no commit at all
        merge_df_into_dt_on_column(
            # A fresh handle, acquired after any ALTER above — a handle from before
            # the migration would fail to resolve t.content_hash in the condition.
            DeltaTable.forName(spark, full_name),
            df_to_merge,
            "source_file",
            update_condition=f"NOT (t.{CONTENT_HASH_COL} <=> s.{CONTENT_HASH_COL})",
            # The dynamically pivoted patient-ID columns can add new columns in any
            # batch; production covers this via the session-wide autoMerge conf, but
            # make it explicit here.
            with_schema_evolution=True,
        )
        return True
    finally:
        if df_to_merge is not df:
            df_to_merge.unpersist()


def import_hl7_files_to_deltalake(
    hl7_manifest_file_path: str,
    modality_map_csv_path: str,
    report_table_name: str,
    health_file: Path,
    create_mapping: bool = True,
    on_spark_failure: Optional[Callable[[], None]] = None,
    publish_app_views: bool = False,
) -> int:
    """Extract data from HL7 messages and write to Delta Lake."""
    activity_info = activity.info()
    workflow_id = activity_info.workflow_id
    activity_id = activity_info.activity_id
    success_paths = []
    with tempfile.TemporaryDirectory() as temp_dir, spark_activity_session(
        "IngestHL7ToDeltaLake", health_file, on_spark_failure
    ) as spark:
        raise_if_cancelled()
        activity.logger.info("Reading HL7 manifest file %s", hl7_manifest_file_path)
        hl7_manifest_file_path = hl7_manifest_file_path.replace("s3://", "s3a://")
        file_path_file_df = spark.read.text(hl7_manifest_file_path)

        zipped_hl7_file_paths_from_spark = [
            row.value.replace("s3://", "s3a://") for row in file_path_file_df.collect()
        ]
        if not zipped_hl7_file_paths_from_spark:
            raise ApplicationError("No HL7 files found in HL7 file path files")

        raise_if_cancelled()

        zip_map = parse_s3_zip_paths(zipped_hl7_file_paths_from_spark)
        activity.logger.info("Downloading and extracting %d zip files", len(zip_map))
        temp_to_s3 = download_and_extract_zips(zip_map, temp_dir)
        temp_hl7_files = [temp_path for temp_path, _ in temp_to_s3]

        raise_if_cancelled()
        activity.logger.info("Reading %d HL7 messages", len(temp_hl7_files))

        # Create a DataFrame with the temp file paths and their corresponding S3 paths
        temp_to_s3_df = spark.createDataFrame(temp_to_s3, ["temp_path", "source_file"])
        temp_to_s3_df = temp_to_s3_df.withColumn(
            "source_file",
            F.regexp_replace(F.col("source_file"), "^s3a://", "s3://"),
        )

        # Spark appends "file://" to the path, so we need to add it here for the join to work
        temp_to_s3_df = temp_to_s3_df.withColumn(
            "temp_path",
            F.concat(F.lit("file://"), F.col("temp_path")),
        )

        # Read the temp HL7 files
        df = read_hl7(spark, temp_hl7_files)

        # Join with the temp to s3 mapping df to get the S3 paths
        df = df.withColumn("temp_path", F.input_file_name())
        df = df.join(temp_to_s3_df, on="temp_path", how="left")
        df = df.drop("temp_path")

        raise_if_cancelled()
        # Extract the HL7 segments from the parsed messages
        df = (
            df.select(
                "source_file",
                # MSH is stored in its own "message" column
                F.split("message", "\\|").alias("msh"),
                # Other segments are stored in objects in the "segments" column.
                # We need to find the ones we want using their "id" field;
                # for most of them we use the first item in the list.
                *[
                    F.expr(
                        f"filter(segments, x -> x.id = '{segment}')[0].fields"
                    ).alias(segment.lower())
                    for segment in ("PID", "PV1", "ORC", "OBR", "ZDS")
                ],
                # OBX and DG1 are special cases; we need to keep them as lists for now so
                # later we can explode them into separate rows or iterate over them
                F.expr("filter(segments, x -> x.id = 'OBX')").alias("obx_lines"),
                F.expr("filter(segments, x -> x.id = 'DG1')").alias("dg1_lines"),
            )
            .select(
                "source_file",
                "obx_lines",
                "dg1_lines",
                # Extract all the fields where we only want the first component
                *[
                    F.split(F.col(segment).getItem(field - 1), "\\^")
                    .getItem(0)
                    .alias(f"{segment}-{field}")
                    for segment, fields in (
                        ("msh", (4, 7, 10, 12)),
                        ("pid", (2, 7, 8, 10, 22)),
                        ("pv1", (2,)),
                        ("orc", (2, 3)),
                        ("obr", (2, 3, 6, 7, 8, 22, 24)),
                        ("zds", (1,)),
                    )
                    for field in fields
                ],
                # Extract all the fields where we want multiple components
                *[
                    F.split(F.col(segment).getItem(field - 1), "\\^")
                    .getItem(component - 1)
                    .alias(f"{segment}-{field}-{component}")
                    for segment, field, components in (
                        ("pid", 11, (5, 6)),
                        ("obr", 4, (1, 2, 3)),
                    )
                    for component in components
                ],
                # PID-3 and PID-5 are special cases.
                # We keep them as-is for now so we can explode or decompose them later.
                F.col("pid").getItem(2).alias("pid-3"),
                F.col("pid").getItem(4).alias("pid-5"),
                # We need multiple repetitions from OBR-16, OBR-33 and OBR-34.
                # We could handle OBR-32 above, but it's easier to centralize the logic here.
                F.col("obr").getItem(15).alias("obr-16"),
                F.col("obr").getItem(31).alias("obr-32"),
                F.col("obr").getItem(32).alias("obr-33"),
                F.col("obr").getItem(33).alias("obr-34"),
            )
            .cache()
        )

        # Filter out rows from unparsable HL7 files
        null_message_ids = (
            df.filter(F.col("msh-10").isNull()).select("source_file").collect()
        )
        error_paths = [row.source_file for row in null_message_ids]
        if error_paths:
            # Write error paths to db
            write_errors(
                error_paths,
                "File is not parsable as HL7",
                workflow_id,
                activity_id,
            )

            # Remove empty / unparsable rows from df
            df = df.filter(F.col("msh-10").isNotNull())

        if df.isEmpty():
            raise ApplicationError("No data extracted from HL7 messages")

        raise_if_cancelled()
        if activity.logger.isEnabledFor(logging.INFO):
            activity.logger.info("Extracted data from %d HL7 messages", df.count())

        # Read modality map
        modality_map_csv_path = modality_map_csv_path.replace("s3://", "s3a://")
        activity.logger.info("Reading modality map from %s", modality_map_csv_path)
        modality_map = (
            spark.read.option("header", True)
            .csv(modality_map_csv_path)
            .select(
                F.col("Exam Code").alias("service_identifier"),
                F.col("Modality").alias("modality"),
            )
        ).cache()

        raise_if_cancelled()
        activity.logger.info("Creating report df")
        # We need to explode the OBX segments into separate rows,
        # then get the report text from the OBX-5 field and status from OBX-11
        report_df = (
            df.select(
                "source_file",
                # Get all OBX segments and explode into separate rows, keeping the index as "pos" column
                F.posexplode(F.col("obx_lines")),
            )
            .withColumn("obx", F.col("col").getField("fields"))
            .select(
                "source_file",
                # Bundle each OBX line into a pos-led struct so the aggregation below
                # can restore file order after the groupBy shuffle.
                F.struct(
                    # "pos" holds the index of the OBX segment
                    F.col("pos").alias("pos"),
                    # "obx" holds the OBX segment data
                    F.when(
                        # TX data type has a ~ delimiter, replace with newline
                        F.col("obx").getItem(1) == "TX",
                        F.regexp_replace(F.col("obx").getItem(4), "~", "\n"),
                    )
                    # Other data types are a single line as the value
                    .otherwise(F.col("obx").getItem(4)).alias("obx_5"),
                    F.split(F.col("obx").getItem(2), "&")
                    .getItem(1)
                    .alias("obx_3_suffix"),
                    F.col("obx").getItem(10).alias("obx_11"),
                ).alias("obx_row"),
            )
            .groupby("source_file")
            # collect_list order after a shuffle is NOT deterministic; sorting the
            # pos-led structs restores file order so re-parsing identical input always
            # yields identical rows. The content-hash re-ingest gate (issue #482)
            # depends on this — without it, multi-OBX reports hash differently from
            # run to run and spuriously re-merge.
            .agg(F.array_sort(F.collect_list("obx_row")).alias("obx_rows"))
            .select(
                "source_file",
                # Join all lines of report text into one string, in file order
                F.concat_ws("\n", F.transform("obx_rows", lambda r: r["obx_5"])).alias(
                    "report_text"
                ),
                # Assume report statuses are the same, pick the first line's
                # (F.first was order-nondeterministic)
                F.col("obx_rows").getItem(0).getField("obx_11").alias("report_status"),
                *[
                    extract_observation_id_suffix_content(column, suffix_list)
                    for column, suffix_list in suffixes.items()
                ],
            )
        )

        raise_if_cancelled()
        activity.logger.info("Creating diagnosis df")
        diagnosis_df = (
            df.select("source_file", "dg1_lines")
            .withColumn(
                "diagnoses",
                F.transform(
                    F.transform(
                        F.col("dg1_lines"), lambda item: F.split(item.fields[2], "\\^")
                    ),
                    lambda parts: F.struct(
                        parts[0].alias("diagnosis_code"),
                        parts[1].alias("diagnosis_code_text"),
                        parts[2].alias("diagnosis_code_coding_system"),
                    ),
                ),
            )
            .withColumn(
                "diagnoses_consolidated",
                F.array_join(
                    F.transform(
                        "diagnoses",
                        lambda diagnosis: diagnosis.diagnosis_code_text,
                    ),
                    "; ",
                ),
            )
            .drop("dg1_lines")
        )

        raise_if_cancelled()
        activity.logger.info("Creating physician df")
        name_df = (
            df.select("source_file", "pid-5", "obr-16", "obr-32", "obr-33", "obr-34")
            .withColumns(
                {
                    "full_patient_name": extract_person_names_from_xpn("pid-5"),
                    "full_ordering_provider": extract_person_names_from_xcn(
                        "obr-16", lambda name: name.family_name.isNotNull()
                    ),
                    "full_principal_result_interpreter": extract_people_from_obr_field(
                        "obr-32"
                    ),
                    "full_assistant_result_interpreter": extract_people_from_obr_field(
                        "obr-33"
                    ),
                    "full_technician": extract_people_from_obr_field("obr-34"),
                }
            )
            .withColumns(
                {
                    "patient_name": read_first_struct_name_friendly(
                        "full_patient_name"
                    ),
                    "ordering_provider": read_first_struct_name_friendly(
                        "full_ordering_provider"
                    ),
                    "principal_result_interpreter": read_first_struct_name_friendly(
                        "full_principal_result_interpreter"
                    ),
                    "assistant_result_interpreter": read_struct_of_names_friendly(
                        "full_assistant_result_interpreter"
                    ),
                    "technician": read_struct_of_names_friendly("full_technician"),
                }
            )
            .drop("pid-5", "obr-16", "obr-32", "obr-33", "obr-34")
        )

        raise_if_cancelled()
        activity.logger.info("Extracting patient id columns")
        patient_ids_df = (
            df.select("source_file", "pid-3")
            .withColumn(
                "patient_ids",
                split_and_transform_repeated_field(
                    "pid-3",
                    lambda parts: struct_with_nulls(
                        id_number=parts[0],
                        assigning_authority=parts[3],
                        identifier_type_code=parts[4],
                        assigning_facility=parts[5],
                    ),
                    lambda patient_id: ~patient_id["identifier_type_code"].eqNullSafe(
                        "SS"
                    ),  # no SSNs please
                ),
            )
            .drop("pid-3")
            .cache()
        )

        raise_if_cancelled()
        activity.logger.info("Creating patient id df")
        patient_id_df = (
            patient_ids_df.select(
                "source_file", F.explode("patient_ids").alias("patient_id")
            )
            .filter(
                "patient_id.id_number != '' AND (patient_id.assigning_facility != '' OR (patient_id.assigning_authority != '' AND patient_id.identifier_type_code != ''))"
            )
            .select(
                "source_file",
                F.col("patient_id.id_number").alias("id_number"),
                F.when(
                    F.col("patient_id.assigning_authority").isNotNull()
                    & F.col("patient_id.identifier_type_code").isNotNull(),
                    F.concat_ws(
                        "_",
                        F.lower("patient_id.assigning_authority"),
                        F.lower("patient_id.identifier_type_code"),
                    ),
                )
                .otherwise(
                    F.concat(
                        F.lit("legacy_patient_id_"),
                        F.lower("patient_id.assigning_facility"),
                    )
                )
                .alias("patient_id_col_name"),
            )
            .groupBy("source_file")
            .pivot(
                "patient_id_col_name"
            )  # Turn the patient_id_col_name values into columns
            .agg(
                # Assume they only have one patient id for each type; when that
                # assumption is violated, min() picks the same one every run
                # (F.first was order-nondeterministic, which would churn the
                # content-hash re-ingest gate)
                F.min("id_number")
            )
        )

        raise_if_cancelled()
        activity.logger.info("Building final report DataFrame")
        df = (
            df.select(
                # Assign human-readable names
                F.col("msh-10").alias("message_control_id"),
                F.col("msh-4").alias("sending_facility"),
                F.col("msh-12").alias("version_id"),
                F.when(F.col("pid-2") == "", None)
                .otherwise(F.col("pid-2"))
                .alias("mpi"),
                F.col("pid-8").alias("sex"),
                F.col("pid-10").alias("race"),
                F.col("pid-11-5").alias("zip_or_postal_code"),
                F.col("pid-11-6").alias("country"),
                F.col("pid-22").alias("ethnic_group"),
                F.col("pv1-2").alias("patient_class"),
                F.col("orc-2").alias("orc_2_placer_order_number"),
                F.col("obr-2").alias("obr_2_placer_order_number"),
                F.col("orc-3").alias("orc_3_filler_order_number"),
                F.col("obr-3").alias("obr_3_filler_order_number"),
                F.col("obr-4-1").alias("service_identifier"),
                F.col("obr-4-2").alias("service_name"),
                F.col("obr-4-3").alias("service_coding_system"),
                F.col("obr-24").alias("diagnostic_service_id"),
                F.col("zds-1").alias("study_instance_uid"),
                # Create date and time objects
                F.to_date(
                    F.substring(F.col("pid-7"), 1, 8),
                    "yyyyMMdd",
                ).alias("birth_date"),
                *[
                    F.to_timestamp(
                        F.when(
                            F.length(F.col(timestamp_col)) == 12,
                            F.concat(F.col(timestamp_col), F.lit("00")),
                        ).otherwise(F.col(timestamp_col)),
                        "yyyyMMddHHmmss",
                    ).alias(alias)
                    for timestamp_col, alias in (
                        ("msh-7", "message_dt"),
                        ("obr-6", "requested_dt"),
                        ("obr-7", "observation_dt"),
                        ("obr-8", "observation_end_dt"),
                        ("obr-22", "results_report_status_change_dt"),
                    )
                ],
                "source_file",
            )
            .join(report_df, "source_file", "left")
            .join(diagnosis_df, "source_file", "left")
            .join(patient_ids_df, "source_file", "left")
            .join(patient_id_df, "source_file", "left")
            .join(name_df, "source_file", "left")
            .join(modality_map, "service_identifier", "left")
            .withColumn("year", F.year("message_dt"))
        ).cache()

        modality_map.unpersist()

        raise_if_cancelled()
        activity.logger.info("Writing data to Delta Lake table %s", report_table_name)
        merged = merge_report_df_into_table(spark, df, report_table_name)
        if merged:
            activity.logger.info("Finished writing %s to delta lake", report_table_name)
        else:
            activity.logger.info(
                "All HL7 files already present in %s with unchanged content; "
                "skipped merge",
                report_table_name,
            )

        raise_if_cancelled()
        success_paths = [row.source_file for row in df.select("source_file").collect()]

        df.unpersist()
        process_derivative_data(
            spark,
            report_table_name,
            create_mapping=create_mapping,
            publish_app_views=publish_app_views,
        )

        # The status DB is never touched on a cancelled activity.
        raise_if_cancelled()
        write_successes(success_paths, workflow_id, activity_id)
        activity.logger.info("All done")

    return len(success_paths)
