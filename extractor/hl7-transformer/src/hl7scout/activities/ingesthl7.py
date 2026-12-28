from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from temporalio import activity

from hl7scout.hl7extractor.deltalake import import_hl7_files_to_deltalake

TASK_QUEUE_NAME = "ingest-hl7-delta-lake"
ACTIVITY_NAME = "ingest_hl7_files_to_delta_lake"
MODALITY_MAP_PATH = "/config/modality_mapping_codes.csv"


@dataclass(frozen=True)
class IngestHl7FilesToDeltaLakeActivityInput:
    hl7ManifestFilePath: str
    reportTableName: Optional[str] = None
    # When False, skip the report-patient mapping table derivation and the
    # epic views that depend on it. Defaults to True (production behavior).
    createMapping: Optional[bool] = None


@dataclass(frozen=True)
class IngestHl7FilesToDeltaLakeActivityOutput:
    numHl7Ingested: int


class IngestHl7FilesActivity:
    """Create an ingest HL7 files to Delta Lake activity.

    By wrapping the activity in a function, several default values can be
    provided once at startup, not for each activity invocation.
    Though they can be overridden for individual invocations if needed.
    """

    default_report_table_name: str
    health_file: Path
    on_spark_failure: Optional[Callable[[], None]]

    def __init__(
        self,
        default_report_table_name: str,
        health_file: Path,
        on_spark_failure: Optional[Callable[[], None]] = None,
    ):
        self.default_report_table_name = default_report_table_name
        self.health_file = health_file
        self.on_spark_failure = on_spark_failure

    @activity.defn(name=ACTIVITY_NAME, no_thread_cancel_exception=True)
    def ingest_hl7_files_to_delta_lake(
        self,
        activity_input: IngestHl7FilesToDeltaLakeActivityInput,
    ) -> IngestHl7FilesToDeltaLakeActivityOutput:
        """Ingest HL7 files to Delta Lake."""
        report_table_name = (
            activity_input.reportTableName or self.default_report_table_name
        )
        # Default null/unset to True; explicit False skips mapping derivation.
        create_mapping = (
            True
            if activity_input.createMapping is None
            else activity_input.createMapping
        )
        activity.logger.info("Ingesting HL7 files to Delta Lake: %s", report_table_name)
        num_hl7_ingested = import_hl7_files_to_deltalake(
            activity_input.hl7ManifestFilePath,
            MODALITY_MAP_PATH,
            report_table_name,
            self.health_file,
            create_mapping=create_mapping,
            on_spark_failure=self.on_spark_failure,
            # Only the site's own report table backs the app views, so a test
            # ingest into another table can't repoint them.
            publish_app_views=report_table_name == self.default_report_table_name,
        )

        return IngestHl7FilesToDeltaLakeActivityOutput(num_hl7_ingested)
