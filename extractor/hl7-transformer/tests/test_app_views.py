"""The app views Pluggable Apps are granted (ADR 0048). Their names and columns are a
contract with apps, so these tests pin them."""

from unittest import mock

import pytest
from temporalio.testing import ActivityEnvironment

from hl7scout.activities import ingesthl7
from hl7scout.hl7extractor import dataextraction
from hl7scout.hl7extractor.mappingtableextractor import MappingTableExtractor


def test_contract():
    assert dataextraction.APP_VIEW_SCHEMA == "app_views"
    assert dataextraction.APP_VIEW_COLUMNS == {
        "patient_id_links": ("scout_patient_id", "consistent", "mpi", "epic_mrn"),
    }


def test_patient_id_links_reads_the_mapping_table(spark):
    table = "mapping_for_app_view"
    batch = spark.createDataFrame(
        [("R1", "2.7", None, "M1", "E1", None, "insert", 1)],
        "primary_report_identifier string, version_id string, mpi string, "
        "empi_mr string, epic_mrn string, bjh_ee string, _change_type string, "
        "_commit_version long",
    )
    MappingTableExtractor(spark, table).extract(batch)

    view = spark.sql(dataextraction.app_view_query("patient_id_links", table))

    assert [(f.name, f.dataType.simpleString()) for f in view.schema.fields] == [
        ("scout_patient_id", "string"),
        ("consistent", "boolean"),
        ("mpi", "string"),
        ("epic_mrn", "string"),
    ]
    [row] = view.collect()
    assert (row.mpi, row.epic_mrn, row.consistent) == ("M1", "E1", True)


@pytest.fixture
def trino_env(monkeypatch):
    for name, value in {
        "TRINO_VIEW_ENABLED": "true",
        "TRINO_HOST": "trino-rw",
        "TRINO_PORT": "8080",
        "TRINO_USER": "trino",
        "TRINO_CATALOG": "delta",
        "TRINO_SCHEME": "http",
    }.items():
        monkeypatch.setenv(name, value)
    with mock.patch.object(dataextraction.trino.dbapi, "connect") as connect:
        yield connect.return_value.__enter__.return_value.cursor.return_value


def test_views_are_security_definer_in_their_own_schema(trino_env):
    dataextraction.add_app_views("reports_report_patient_mapping")

    statements = [call.args[0] for call in trino_env.execute.call_args_list]
    assert statements == [
        "CREATE SCHEMA IF NOT EXISTS app_views",
        "CREATE OR REPLACE VIEW app_views.patient_id_links SECURITY DEFINER AS "
        "SELECT scout_patient_id, consistent, mpi, epic_mrn "
        "FROM delta.default.reports_report_patient_mapping",
    ]


def test_no_views_without_trino(monkeypatch):
    monkeypatch.setenv("TRINO_VIEW_ENABLED", "false")
    with mock.patch.object(dataextraction.trino.dbapi, "connect") as connect:
        dataextraction.add_app_views("reports_report_patient_mapping")
    connect.assert_not_called()


@pytest.mark.parametrize(
    ("requested", "published"), [(None, True), ("reports", True), ("scratch", False)]
)
def test_only_the_sites_report_table_publishes_app_views(requested, published):
    activity = ingesthl7.IngestHl7FilesActivity(
        default_report_table_name="reports",
        health_file=mock.MagicMock(),
        on_spark_failure=None,
    )
    with mock.patch.object(
        ingesthl7, "import_hl7_files_to_deltalake", return_value=0
    ) as ingest:
        ActivityEnvironment().run(
            activity.ingest_hl7_files_to_delta_lake,
            ingesthl7.IngestHl7FilesToDeltaLakeActivityInput(
                hl7ManifestFilePath="manifest.txt", reportTableName=requested
            ),
        )
    assert ingest.call_args.kwargs["publish_app_views"] is published
