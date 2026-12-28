import functools
import os

import botocore.session
import psycopg
from temporalio import activity

FILE_STATUSES_COLS = (
    "file_path",
    "type",
    "status",
    "error_message",
    "workflow_id",
    "activity_id",
)
FILE_STATUSES_COPY_SQL = f"""
COPY file_statuses ({", ".join(FILE_STATUSES_COLS)}) FROM STDIN (FORMAT BINARY)
"""


@functools.cache
def _rds_client(region):
    return botocore.session.get_session().create_client("rds", region_name=region)


def get_db_connection_args():
    """psycopg connect kwargs; with DB_IAM_USER, a new RDS IAM token as password."""
    args = {
        "host": os.getenv("DB_HOST"),
        "port": os.getenv("DB_PORT") or "5432",
        "dbname": os.getenv("DB_NAME"),
    }
    iam_user = os.getenv("DB_IAM_USER")
    if not iam_user:
        return {
            **args,
            "user": os.getenv("DB_USER"),
            "password": os.getenv("DB_PASSWORD"),
        }
    # botocore falls back to AWS_DEFAULT_REGION but doesn't read AWS_REGION.
    token = _rds_client(os.getenv("AWS_REGION")).generate_db_auth_token(
        DBHostname=args["host"], Port=int(args["port"]), DBUsername=iam_user
    )
    return {
        **args,
        "user": iam_user,
        "password": token,
        "sslmode": "verify-full",
        "sslrootcert": os.getenv("PGSSLROOTCERT") or "/etc/rds/global-bundle.pem",
    }


def write_errors(
    hl7_files: list[str], error_message: str, workflow_id: str, activity_id: str
) -> None:
    """Write an error message to the database for a list of HL7 files."""
    write_status_to_db(hl7_files, "failed", error_message, workflow_id, activity_id)


def write_successes(hl7_files: list[str], workflow_id: str, activity_id: str) -> None:
    """Write a success status to the database for a list of HL7 files."""
    write_status_to_db(hl7_files, "success", None, workflow_id, activity_id)


def write_status_to_db(
    hl7_files: list[str],
    status: str,
    error_message: str | None,
    workflow_id: str,
    activity_id: str,
) -> None:
    """Write status to the database for a list of HL7 files (use COPY for improved performance)."""
    activity.logger.info(
        "Writing '%s' status to database for %d HL7 files", status, len(hl7_files)
    )

    with psycopg.connect(**get_db_connection_args()) as conn, conn.cursor() as cursor:
        with cursor.copy(FILE_STATUSES_COPY_SQL) as copy:
            for hl7_file in hl7_files:
                copy.write_row(
                    [
                        hl7_file,
                        "HL7",
                        status,
                        error_message,
                        workflow_id,
                        activity_id,
                    ]
                )
