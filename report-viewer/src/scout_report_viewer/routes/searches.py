"""HTTP routes for `/api/searches`.

A search is a saved SQL query plus minimal metadata. Nothing about
which rows match is stored. Every read wraps `sql` and returns the full
cohort; sort/filter/paginate happen client-side in the SPA.

Endpoints:
  POST /api/searches                            - save SQL, return a sample
  POST /api/searches/from-file                  - upload CSV of IDs, save contains(?, col) SQL and bind the ID list on every read
  GET  /api/searches/{id}                       - metadata
  GET  /api/searches/{id}/rows                  - full cohort (lean cols) for client-side browsing
  GET  /api/searches/{id}/accessions            - DISTINCT accession_number list of those rows

Single-report reads go through POST /api/reports/read (see routes/reports.py).
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import sqlglot
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)

from .. import cache, kube, loads, metrics, progress, trino_client
from ..actions import (
    ActionDescriptor,
    current_catalog,
    is_safe_action_url,
    list_actions,
)
from ..evidence import EV_COLUMNS, with_evidence
from ..store import (
    ChatZoneStore,
    SearchStore,
    UploadChoiceStore,
    get_chat_zone_store,
    get_store,
    get_upload_choice_store,
)
from ..auth import User, get_current_user
from ..config import settings
from ..csv_upload import (
    DEFAULT_FROM_FILE_TABLE,
    ID_CHECK_TABLE,
    MATCH_CHECK_TIMEOUT_S,
    UNMATCHED_SAMPLE_CAP,
    assert_cohort_placeholder,
    dedup_ids,
    guard_upload_size,
    quote_ident,
    resolve_upload,
    run_in_chunks,
    substitute_cohort,
)
from ..ids import new_search_id
from ..logging_setup import scrub_for_log
from ..models import (
    FILTER_CUT_MARKER,
    MAX_FILTER_CHARS,
    MAX_FILTERS,
    REPORT_BODY_COLUMNS,
    SEARCH_REQUIRED_COLUMNS,
    ActionInvokeRequest,
    ActionInvokeResponse,
    CreateFromFileResponse,
    CreateSearchRequest,
    CreateSearchResponse,
    RowsResponse,
    SearchMeta,
)
from ..zones import pin_zone, resolve_zone

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/searches", tags=["searches"])


_LLM_SAMPLE_ROWS = 10


async def _run_with_fallback(
    run: Callable[[str], Awaitable[tuple[list[str], list[dict[str, Any]]]]],
    scored: str,
    original: str,
) -> tuple[list[str], list[dict[str, Any]], bool, Exception | None]:
    """Run `scored`, falling back to the sql the model wrote. Returns the rows,
    whether they carry evidence, and the rewrite's error when it fell back.

    Trino cannot say whether the splice or the model's sql failed, so most
    errors retry; `trino_client.is_retryable` lists the ones that do not.
    """
    try:
        columns, rows = await run(scored)
        return columns, rows, scored != original, None
    except trino_client.ClientDisconnected:
        raise
    except Exception as exc:
        if scored == original or not trino_client.is_retryable(exc):
            raise
        log.warning(
            "scored sql failed at trino; retrying without evidence", exc_info=True
        )
        try:
            columns, rows = await run(original)
        except trino_client.ClientDisconnected:
            raise
        except Exception:
            log.warning("the model's own sql failed too; the rewrite was not at fault")
            raise
        log.warning("the evidence rewrite was at fault; cohort loaded without it")
        return columns, rows, False, exc


_HEAVY_COLS = REPORT_BODY_COLUMNS


def _assert_required_projections(columns: list[str]) -> None:
    missing = [c for c in SEARCH_REQUIRED_COLUMNS if c not in columns]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"SELECT must project {list(SEARCH_REQUIRED_COLUMNS)}; "
                f"missing: {missing}. Got columns: {columns}"
            ),
        )


def _view_url(search_id: str) -> str:
    return f"{settings.external_url.rstrip('/')}/spa/searches/{search_id}"


def _wrap_sql(sql: str) -> str:
    """Strip trailing semicolons so the SQL can be nested as a subquery."""
    return sql.rstrip().rstrip(";")


def _sets_order(sql: str) -> bool:
    """Whether the outermost query has its own ORDER BY."""
    try:
        tree = sqlglot.parse_one(_wrap_sql(sql), read="trino")
    except sqlglot.errors.ParseError:
        return False
    return tree is not None and tree.args.get("order") is not None


def _meta_from_row(r: dict[str, Any], *, with_executed: bool = False) -> SearchMeta:
    # Off by default: the list view shows no sql, so parsing every row is waste.
    scored, rewritten = with_evidence(r["sql"]) if with_executed else ("", False)
    return SearchMeta(
        id=r["id"],
        sql=r["sql"],
        executed_sql=scored if rewritten else "",
        ordered=_sets_order(r["sql"]) if with_executed else False,
        owner_sub=r["owner_sub"],
        created_at=r["created_at"],
        match_terms=r.get("match_terms") or [],
        match_diagnoses=r.get("match_diagnoses") or [],
        sql_explanation=r.get("sql_explanation") or "",
        owui_chat_id=r.get("owui_chat_id") or "",
    )


@router.get("", response_model=list[SearchMeta])
async def list_searches(
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> list[SearchMeta]:
    """Caller's searches, newest first. Drives the SPA homepage.
    Owner-scoped - only the authenticated user's own."""
    rows = await store.list_searches(user.sub)
    return [_meta_from_row(r) for r in rows]


@router.post(
    "",
    response_model=CreateSearchResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_search(
    body: CreateSearchRequest,
    request: Request,
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
    chats: ChatZoneStore = Depends(get_chat_zone_store),
) -> CreateSearchResponse:
    """Save a SQL query as a search and return a small sample for the LLM.
    Per-row evidence rides along on that sample: the query is rewritten to
    project its own match evidence, so no extra read. An empty `sample` means
    an empty cohort; `GET /rows` reports the real total.

    With `defer_sample`, the SQL is only checked (a LIMIT 0 read, which plans
    but scans nothing) and saved, and with the cache on its cohort loads in the
    background (`loads`), so chat can show the viewer while Trino runs. The
    sample comes from `GET /{id}/sample`.

    Otherwise, with the cache on, the whole cohort is loaded here and cached
    for the viewer's `GET /rows`, so a search that has to scan every row to find
    its first ones (an ORDER BY) scans once, not twice.

    Refinement: when the LLM wants to narrow a search, it writes a new
    `POST /searches` call with the original conditions plus the new
    constraint. The saved SQL is standalone, no placeholder
    substitution, no parent reference required.
    """
    zone = await resolve_zone(chats, user, body.owui_chat_id, "clinical")
    sql = _wrap_sql(body.sql)
    search_id = new_search_id()
    id_column = "primary_report_identifier"

    # Checking or sampling the SQL doubles as validation: errors surface here
    # before anything is saved.
    try:
        if body.defer_sample:
            scored_sql, _ = with_evidence(sql)
            columns, sample_rows, _, _ = await _run_with_fallback(
                _sample_runner(request, user.sub),
                f"SELECT s.* FROM ({scored_sql}) s LIMIT 0",
                f"SELECT s.* FROM ({sql}) s LIMIT 0",
            )
        elif cache.enabled():
            # Always run: a cached result of the same SQL may predate rows that
            # match it now (a time-relative filter, say).
            found = await cache.lookup(
                "rows",
                user.sub,
                sql,
                None,
                settings.max_cohort_rows,
                item_id=search_id,
                fresh=True,
            )
            columns, rows, _, write = await _load_cohort(
                _sample_runner(request, user.sub), sql, found
            )
            # The viewer asks for these rows as soon as the search returns.
            if write is not None:
                await asyncio.gather(write, return_exceptions=True)
            sample_rows = rows[:_LLM_SAMPLE_ROWS]
        else:
            columns, sample_rows = await _sample(request, sql, user.sub)
    except trino_client.ClientDisconnected:
        raise HTTPException(status_code=499, detail="client disconnected")
    except Exception as exc:
        log.exception("trino sample query failed")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"trino query failed: {exc}",
        )
    _assert_required_projections(columns)

    await pin_zone(chats, user, body.owui_chat_id, zone)
    stored = await store.insert_search(
        search_id=search_id,
        sql=sql,
        owner_sub=user.sub,
        match_terms=[],
        match_diagnoses=[],
        sql_explanation=body.sql_explanation or "",
        owui_chat_id=body.owui_chat_id or "",
    )
    if body.defer_sample and loads.enabled():
        await loads.start(
            search_id,
            user.sub,
            functools.partial(_shared_load, search_id, sql, user.sub),
        )

    metrics.SEARCHES_CREATED.inc()
    log.info(
        "search created",
        extra={
            "search_id": stored["id"],
            "empty": None if body.defer_sample else not sample_rows,
            "id_column": id_column,
            "user_sub": user.sub,
        },
    )
    return _sample_response(
        stored["id"], id_column, columns, sample_rows, pending=body.defer_sample
    )


def _sample_runner(
    request: Request, user_sub: str
) -> Callable[[str], Awaitable[tuple[list[str], list[dict[str, Any]]]]]:
    async def run(query: str) -> tuple[list[str], list[dict[str, Any]]]:
        # A fresh handle per attempt; a retry cannot reuse a cancelled one.
        handle = trino_client.QueryHandle()
        with metrics.time_trino("create_sample_query"):
            # safe: LLM-authored SQL wrapped as subquery, OPA is the AuthZ boundary
            return await trino_client.cancel_on_disconnect(
                request.receive,
                # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                trino_client.execute(query, user=user_sub, handle=handle),
                handle,
            )

    return run


async def _sample(
    request: Request, sql: str, user_sub: str
) -> tuple[list[str], list[dict[str, Any]]]:
    """The first rows of `sql` with their evidence, read on their own. The
    LIMIT lives outside the saved sql so the LLM's own LIMIT is respected on
    later /rows reads."""
    scored_sql, _ = with_evidence(sql)
    limit = f" s LIMIT {_LLM_SAMPLE_ROWS}"
    columns, rows, _, _ = await _run_with_fallback(
        _sample_runner(request, user_sub),
        f"SELECT s.* FROM ({scored_sql}){limit}",
        f"SELECT s.* FROM ({sql}){limit}",
    )
    return columns, rows


def _sample_response(
    search_id: str,
    id_column: str,
    columns: list[str],
    sample_rows: list[dict[str, Any]],
    *,
    pending: bool = False,
) -> CreateSearchResponse:
    """Chat's sample, with per-row evidence from the query's own predicates,
    evaluated by Trino in the same read, so no extra read and no count."""
    drop = _HEAVY_COLS | set(EV_COLUMNS)
    sample: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    for r in sample_rows:
        sample.append({k: v for k, v in r.items() if k not in drop})
        codes = r.get("ev_dx_codes")
        evidence.append(
            {
                id_column: r.get(id_column),
                "matched_on": r.get("ev_source"),
                "positive_evidence": r.get("ev_positive_span"),
                "negative_evidence": r.get("ev_negative_span"),
                "matched_diagnoses": (
                    [c.strip() for c in codes.split(",")] if codes else []
                ),
            }
        )
    return CreateSearchResponse(
        id=search_id,
        id_column=id_column,
        view_url=_view_url(search_id),
        columns=[c for c in columns if c not in drop],
        sample=sample,
        evidence=evidence,
        sample_pending=pending,
    )


async def _shared_load(
    search_id: str, sql: str, user_sub: str, progress_key: str, attempt: loads.Attempt
) -> tuple[list[str], list[dict[str, Any]], bool, str | None]:
    """A new search's cohort, loaded once in the background for chat's sample
    and the viewer (`loads`)."""
    found = await cache.lookup(
        "rows",
        user_sub,
        sql,
        None,
        settings.max_cohort_rows,
        item_id=search_id,
        fresh=True,
    )
    # Shared only under the rule that lets the cache store a result.
    attempt.fingerprint = found.fingerprint if found.settled else None

    async def run(query: str) -> tuple[list[str], list[dict[str, Any]]]:
        handle = attempt.new_handle()
        # An earlier attempt's first rows aren't this attempt's.
        progress.drop_first(progress_key)
        with metrics.time_trino("load_query"):
            # safe: LLM-authored SQL wrapped as subquery, OPA is the AuthZ boundary
            # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
            return await trino_client.execute(
                query,
                user=user_sub,
                progress_key=progress_key,
                handle=handle,
                first_rows=loads.FIRST_ROWS,
            )

    columns, rows, truncated, write = await _load_cohort(run, sql, found)
    if write is not None:
        await asyncio.gather(write, return_exceptions=True)
    return columns, rows, truncated, attempt.fingerprint


@router.get("/{search_id}/sample", response_model=CreateSearchResponse)
async def get_search_sample(
    search_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> CreateSearchResponse:
    """Chat's sample of a search created with `defer_sample`: its first rows
    and their match evidence, as soon as they exist. Waits on the search's
    shared load; with none, reads just those rows itself."""
    ds = await store.get_search(search_id, owner_sub=user.sub)
    if ds is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="search not found"
        )
    try:
        first = None
        if loads.enabled():
            first = await loads.wait_first(search_id, user.sub, request.receive)
        if first is not None:
            columns, sample_rows = first["columns"], first["rows"][:_LLM_SAMPLE_ROWS]
        else:
            columns, sample_rows = await _sample(request, ds["sql"], user.sub)
    except loads.LoadCancelled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="the search was cancelled in the viewer",
        )
    except trino_client.ClientDisconnected:
        raise HTTPException(status_code=499, detail="client disconnected")
    except Exception as exc:
        log.warning("search sample failed", exc_info=True)
        sql_error = isinstance(exc, loads.LoadFailed) or trino_client.is_user_error(exc)
        raise HTTPException(
            status_code=(
                status.HTTP_400_BAD_REQUEST
                if sql_error
                else status.HTTP_502_BAD_GATEWAY
            ),
            detail=f"trino query failed: {exc}",
        )
    return _sample_response(
        search_id, "primary_report_identifier", columns, sample_rows
    )


# Default projection when a CSV upload has no custom SQL.
_DEFAULT_FROM_FILE_SQL = (
    "SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi, "
    "sending_facility, modality, service_name, "
    "message_dt, patient_age, sex "
    "FROM reports_latest "
    "WHERE {{cohort}}"
)


async def _ids_in_scout(
    ids: list[str], col_q: str, user_sub: str, table: str, timeout_s: float | None
) -> set[str]:
    view = f"{settings.trino_catalog}.{settings.trino_schema}.{table}"
    validate_sql = (
        f"SELECT DISTINCT {col_q} AS id FROM {view} WHERE contains(?, {col_q})"
    )
    found: set[str] = set()
    async for rows in run_in_chunks(
        validate_sql, ids, user_sub, "from_file_validate", timeout_s
    ):
        found.update(str(r["id"]) for r in rows if r.get("id") is not None)
    return found


@router.post(
    "/from-file",
    response_model=CreateFromFileResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_search_from_file(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    id_column: str | None = Form(default=None),
    id_header: str | None = Form(default=None),
    sql: str | None = Form(default=None),
    sql_explanation: str | None = Form(default=None),
    owui_chat_id: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
    choices: UploadChoiceStore = Depends(get_upload_choice_store),
    chats: ChatZoneStore = Depends(get_chat_zone_store),
) -> CreateFromFileResponse:
    """Materialize a search from a researcher-supplied CSV of IDs.

    `id_column` (one of FILE_UPLOAD_ID_COLUMNS) and `id_header` (the CSV
    column holding the IDs) are sent explicitly, reused from an earlier
    explicit choice for the same file in the same chat, or inferred from the
    header via FILE_UPLOAD_HEADER_ALIASES.

    If `sql` is provided it must include `{{cohort}}` exactly once; the
    backend substitutes a `contains(?, col)` predicate and stores the ID
    list separately so every read binds it as a param. When omitted, a
    default projection over reports_latest is used (consistent with the
    chat cohort default), matching the raw id columns. A user wanting report
    history or resolved cross-version patient IDs passes explicit SQL over
    reports_curated / an epic view."""
    try:
        raw = await file.read()
    finally:
        await file.close()
    guard_upload_size(raw)
    if sql:
        assert_cohort_placeholder(sql)
    zone = await resolve_zone(chats, user, owui_chat_id, "clinical")
    parsed, save_choice = await resolve_upload(
        raw,
        id_column,
        id_header,
        owner_sub=user.sub,
        chat_id=owui_chat_id,
        choices=choices,
    )
    resolved_id_column = parsed.id_column
    cleaned = dedup_ids(parsed.ids, resolved_id_column)

    col_q = quote_ident(resolved_id_column)

    # Custom SQL runs the ID check alongside its own queries, and goes without
    # the counts if the check fails or is slow.
    check = asyncio.ensure_future(
        _ids_in_scout(
            cleaned,
            col_q,
            user.sub,
            ID_CHECK_TABLE if sql else DEFAULT_FROM_FILE_TABLE,
            MATCH_CHECK_TIMEOUT_S if sql else None,
        )
    )
    check.add_done_callback(lambda t: t.cancelled() or t.exception())
    matched: set[str] | None = None
    try:
        if not sql:
            try:
                matched = await check
            except Exception as exc:
                log.exception("trino id-list validation failed")
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"trino validation failed: {exc}",
                )
            if not matched:
                source = (
                    f"the column {parsed.id_header!r}"
                    if parsed.id_header
                    else "the file"
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"none of the {len(cleaned)} IDs read from {source} matched "
                        f"{resolved_id_column} in {DEFAULT_FROM_FILE_TABLE}"
                    ),
                )

        predicate = f"contains(?, {col_q})"
        template = _wrap_sql(sql) if sql else _DEFAULT_FROM_FILE_SQL
        saved_sql = substitute_cohort(template, predicate)

        sample_sql = f"SELECT s.* FROM ({saved_sql}) s LIMIT {_LLM_SAMPLE_ROWS}"
        try:
            with metrics.time_trino("from_file_sample"):
                # safe: saved_sql uses contains(?, col); IDs bind at execute
                # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                columns, sample_rows = await trino_client.execute(
                    sample_sql, user=user.sub, params=[cleaned]
                )
        except Exception as exc:
            log.exception("trino from-file sample failed")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"trino query failed: {exc}. Your SQL (before "
                    f"{{{{cohort}}}} substitution): {sql or '<default template>'}"
                ),
            )
        if sql:
            _assert_required_projections(columns)

        count_sql = f"SELECT COUNT(*) AS n FROM ({saved_sql}) s"
        try:
            with metrics.time_trino("from_file_count"):
                # safe: saved_sql uses contains(?, col); IDs bind at execute
                # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                _cols, count_rows = await trino_client.execute(
                    count_sql, user=user.sub, params=[cleaned]
                )
            row_count = int(count_rows[0]["n"]) if count_rows else 0
        except Exception:
            log.exception("trino from-file count failed")
            row_count = None

        if sql:
            try:
                matched = await check
            except Exception:
                log.exception("trino id-list validation failed")
    finally:
        check.cancel()
    unmatched = [i for i in cleaned if i not in matched] if matched is not None else []
    matched_count = len(cleaned) - len(unmatched) if matched is not None else None

    await pin_zone(chats, user, owui_chat_id, zone)
    search_id = new_search_id()
    stored = await store.insert_search(
        search_id=search_id,
        sql=saved_sql,
        owner_sub=user.sub,
        uploaded_ids=cleaned,
        sql_explanation=sql_explanation or "",
        owui_chat_id=owui_chat_id or "",
    )

    metrics.SEARCHES_CREATED.inc()
    if row_count is not None:
        metrics.SEARCH_SIZE.observe(row_count)
    log.info(
        "search imported from file",
        extra={
            "search_id": stored["id"],
            "id_column": scrub_for_log(resolved_id_column),
            "column_inferred": parsed.column_inferred,
            "unique_ids": len(cleaned),
            "matched_ids": matched_count,
            "unmatched_ids": len(unmatched) if matched is not None else None,
            "report_count": row_count,
            "custom_sql": bool(sql),
        },
    )

    background_tasks.add_task(
        save_choice,
        cleaned,
        matched=None if matched_count is None else matched_count > 0,
    )
    return CreateFromFileResponse(
        id=stored["id"],
        id_column=resolved_id_column,
        id_header=parsed.id_header,
        column_inferred=parsed.column_inferred,
        notes=parsed.notes,
        count=row_count,
        columns=columns,
        sample=sample_rows,
        unmatched=unmatched[:UNMATCHED_SAMPLE_CAP],
        unmatched_count=len(unmatched),
        id_count=len(cleaned),
        matched_id_count=matched_count,
        view_url=_view_url(search_id),
    )


@router.get("/{search_id}", response_model=SearchMeta)
async def get_search_meta(
    search_id: str,
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> SearchMeta:
    ds = await store.get_search(search_id, user.sub)
    if ds is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="search not found",
        )
    return _meta_from_row(ds, with_executed=True)


@router.get("/{search_id}/actions", response_model=list[ActionDescriptor])
async def get_search_actions(
    search_id: str,
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> list[ActionDescriptor]:
    """Role-filtered toolbar actions for this search.

    Owner-scoped like the sibling endpoints even though the static catalog
    doesn't yet key off search content - a real action (e.g. a future
    cohort export) will need the search to exist and be owned by the
    caller before doing anything with it, so this establishes that shape
    now.
    """
    ds = await store.get_search(search_id, owner_sub=user.sub)
    if ds is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return await list_actions(user.roles)


@router.post(
    "/{search_id}/actions/{action_id}/invoke", response_model=ActionInvokeResponse
)
async def invoke_search_action(
    search_id: str,
    action_id: str,
    request: Request,
    body: ActionInvokeRequest | None = None,
    progress_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> ActionInvokeResponse:
    """Generic proxy for `backend-call` actions.

    report-viewer never needs to know anything about what a given plugin
    does - it forwards the search's context to the action's own
    endpoint_url (a separately deployed service, e.g. xnat-explore-poc)
    and relays back whatever result URL it returns. Looked up through
    Catalog.visible(user.roles), not the raw catalog, so a role-gated
    action the caller can't even see can't be invoked either - visibility
    is UX, but the boundary is still enforced here too.

    `body.visible_report_ids`, if given, narrows the forwarded cohort to
    that subset - the SPA sends its currently client-side-filtered rows
    (the same set Download CSV already exports), so a filtered view and
    a backend-call action agree on what "these studies" means instead of
    the action silently reaching past an active filter to the whole
    saved search. Optional and defaulted to None so an older caller
    sending no body still gets the full cohort, unchanged.
    """
    ds = await store.get_search(search_id, owner_sub=user.sub)
    if ds is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    catalog = await current_catalog()
    action = next((a for a in catalog.visible(user.roles) if a.id == action_id), None)
    if (
        action is None
        or action.action_type != "backend-call"
        or not action.endpoint_url
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    try:
        invoke_token = await catalog.invoke_token(action.id)
    except kube.KubeError:
        log.exception("action %s invoke token unavailable", scrub_for_log(action.id))
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="action invoke failed: its token is unavailable",
        )

    # Resolve the cohort to concrete per-report identifiers rather than
    # handing the target the raw sql - a real App shouldn't need Trino
    # access (or report-viewer's own OPA-authorized query path, ADR 0020)
    # just to find out what it was invoked for. primary_report_identifier
    # is the unique per-report key (one row per ingested HL7 message,
    # required on every saved search); accession_number rides along as a
    # secondary, nullable, non-unique correlation field - it can repeat
    # across reports (a study read in parts) or be absent, so it can't
    # stand in as the identifier. The same cohort GET /rows serves, so the
    # click acts on the rows the page showed.
    _cols, rows, cohort_truncated = await _cohort(
        request, search_id, ds, user, progress_id
    )
    reports = [
        {
            "primary_report_identifier": r["primary_report_identifier"],
            "accession_number": r.get("accession_number"),
        }
        for r in rows
    ]

    dropped = 0
    if body is not None and body.visible_report_ids is not None:
        # Never trust the submitted ids on their own. Those in the resolved,
        # Trino-authorized cohort are forwarded; the rest (the data changed
        # since the page loaded, a non-repeatable search re-ran) are looked
        # up directly as the user, so OPA decides. Only ids the user can't
        # read, or that no longer exist, are dropped, and the caller is told
        # how many.
        visible = set(body.visible_report_ids)
        reports = [r for r in reports if r["primary_report_identifier"] in visible]
        missing = sorted(visible - {r["primary_report_identifier"] for r in reports})
        if missing:
            try:
                reports += await _readable_reports(user.sub, missing)
            except Exception:
                log.warning(
                    "action %s: checking reports outside the cohort failed",
                    scrub_for_log(action_id),
                    exc_info=True,
                )
        dropped = len(visible - {r["primary_report_identifier"] for r in reports})

    filters = [
        _cut_filter(f)
        for f in (body.filters if body is not None and body.filters else [])[
            :MAX_FILTERS
        ]
    ]

    headers = {}
    if invoke_token:
        headers["X-Report-Viewer-Action-Token"] = invoke_token
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                action.endpoint_url,
                json={
                    "search_id": search_id,
                    "sql": ds["sql"],
                    "username": user.sub,
                    "reports": reports,
                    "cohort_truncated": cohort_truncated,
                    "filters": filters,
                    "dropped_report_count": dropped,
                },
                headers=headers,
            )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        log.exception("action %s invoke failed", scrub_for_log(action_id))
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"action invoke failed: {exc}",
        )
    payload = resp.json()
    url = payload.get("url")
    if not isinstance(url, str) or not is_safe_action_url(url):
        log.error("action %s returned an unsafe url", scrub_for_log(action_id))
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="action returned an unsafe url",
        )
    return ActionInvokeResponse(url=url, dropped_report_count=dropped)


@router.delete("/{search_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_search(
    search_id: str,
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> Response:
    """Delete a search by id. Owner-scoped - a delete against a search
    you don't own returns 404 (same shape as GET, so we don't leak the
    existence of other users' rows)."""
    deleted = await store.delete_search(search_id, user.sub)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="search not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _cut_filter(f: str) -> str:
    if len(f) <= MAX_FILTER_CHARS:
        return f
    return f[: MAX_FILTER_CHARS - len(FILTER_CUT_MARKER)] + FILTER_CUT_MARKER


# Every report version, so any id a search showed maps to a row.
async def _readable_reports(user_sub: str, ids: list[str]) -> list[dict[str, Any]]:
    """The reports among `ids` that this user can read, looked up as them."""
    table = f"{settings.trino_catalog}.{settings.trino_schema}.{ID_CHECK_TABLE}"
    found: list[dict[str, Any]] = []
    async for rows in run_in_chunks(
        f"SELECT DISTINCT primary_report_identifier, accession_number "
        f"FROM {table} WHERE contains(?, primary_report_identifier)",
        ids,
        user_sub,
        "invoke_recheck_ids",
    ):
        found += [
            {
                "primary_report_identifier": r["primary_report_identifier"],
                "accession_number": r.get("accession_number"),
            }
            for r in rows
        ]
    return found


def _progress_key(search_id: str, user_sub: str, token: str) -> str:
    return f"search:{search_id}:{user_sub}:{token}"


def _rows_query_error(exc: Exception, stage: str) -> HTTPException:
    log.exception("trino %s query failed", stage)
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail=f"trino {stage} query failed: {exc}",
    )


async def _cohort(
    request: Request,
    search_id: str,
    ds: dict[str, Any],
    user: User,
    progress_id: str | None,
) -> tuple[list[str], list[dict[str, Any]], bool]:
    """The search's cohort as `GET /rows` serves it: columns, rows without report
    bodies, and whether it was truncated at the cap. An action's click reads the
    same cache entry, so it acts on the rows the page showed."""
    source_sql = ds["sql"]
    uploaded_ids = ds.get("uploaded_ids")
    cap = settings.max_cohort_rows
    token = progress.valid_token(progress_id)
    progress_key = _progress_key(search_id, user.sub, token) if token else None
    # A search's own load is newer than any cached result of the same SQL.
    if loads.enabled() and not uploaded_ids:
        try:
            shared = await loads.wait_rows(search_id, user.sub, request.receive)
        except trino_client.ClientDisconnected:
            raise HTTPException(status_code=499, detail="client disconnected")
        except loads.LoadFailed as exc:
            raise _rows_query_error(exc, "rows")
        if shared is not None:
            rows = await asyncio.to_thread(
                cache.unpack_rows, shared["columns"], shared["rows"]
            )
            return shared["columns"], rows, shared["truncated"]
    found = await cache.lookup(
        "rows", user.sub, source_sql, uploaded_ids, cap, item_id=search_id
    )
    if found.value is not None:
        cached = found.value
        with metrics.time_step("cache_unpack"):
            rows = await asyncio.to_thread(
                cache.unpack_rows, cached["columns"], cached["rows"]
            )
        if progress_key:
            progress.report(progress_key, {"state": "FINISHED"})
            progress.fetched(progress_key, len(rows))
            progress.finish(progress_key)
        return cached["columns"], rows, cached["truncated"]

    async def run(query: str) -> tuple[list[str], list[dict[str, Any]]]:
        # A fresh handle per attempt; a retry cannot reuse a cancelled one.
        handle = trino_client.QueryHandle()
        with metrics.time_trino("rows_query"):
            # safe: source_sql is persisted validated SQL; ids bind via ?
            return await trino_client.cancel_on_disconnect(
                request.receive,
                # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                trino_client.execute(
                    query,
                    user=user.sub,
                    params=[uploaded_ids] if uploaded_ids else None,
                    progress_key=progress_key,
                    handle=handle,
                ),
                handle,
            )

    try:
        columns, rows, truncated, _ = await _load_cohort(run, source_sql, found)
    except trino_client.ClientDisconnected:
        raise HTTPException(status_code=499, detail="client disconnected")
    except Exception as exc:
        raise _rows_query_error(exc, "rows")
    return columns, rows, truncated


async def _load_cohort(
    run: Callable[[str], Awaitable[tuple[list[str], list[dict[str, Any]]]]],
    source_sql: str,
    found: cache.Lookup,
) -> tuple[list[str], list[dict[str, Any]], bool, asyncio.Task | None]:
    """Run a search's cohort query and cache it under `found`: columns, rows
    without report bodies, whether it was truncated at the cap, and the cache
    write."""
    cap = settings.max_cohort_rows
    # Derived per read, not stored, so the saved search stays a verbatim record
    # of what the model wrote. Falls back to the original sql for any shape it
    # cannot rewrite.
    scored_sql, _ = with_evidence(source_sql)
    # Fetch cap+1 so we can flag truncation without a separate COUNT.
    limit = f" s LIMIT {cap + 1}"
    columns, rows, _, rewrite_error = await _run_with_fallback(
        run,
        f"SELECT s.* FROM ({scored_sql}){limit}",
        f"SELECT s.* FROM ({source_sql}){limit}",
    )
    truncated = len(rows) > cap
    if truncated:
        rows = rows[:cap]
    metrics.RESULT_ROWS.labels(op="rows_query").observe(len(rows))
    lean_columns = [c for c in columns if c not in _HEAVY_COLS]
    lean_rows = [{k: v for k, v in r.items() if k not in _HEAVY_COLS} for r in rows]
    write = None
    # A transient failure of the rewrite must not hide the evidence for the whole
    # TTL; only a rewrite Trino rejects as invalid is worth remembering.
    if rewrite_error is None or trino_client.is_user_error(rewrite_error):
        write = cache.remember(
            found,
            {
                "columns": lean_columns,
                "rows": cache.pack_rows(lean_columns, lean_rows),
                "truncated": truncated,
            },
        )
    return lean_columns, lean_rows, truncated, write


@router.get("/{search_id}/rows", response_model=RowsResponse)
async def get_search_rows(
    search_id: str,
    request: Request,
    progress_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> RowsResponse:
    """The full cohort in one response, for client-side browsing.

    Runs the saved sql once and returns every matched row (up to
    settings.max_cohort_rows), with report-body columns stripped - the SPA
    holds the set in memory and does sort/filter/paginate client-side, and
    fetches report text per-row via /reports/read on expand. A cohort larger
    than the cap is truncated with `truncated=true`. One Trino scan; no
    sort/filter/pagination params."""
    with metrics.time_step("rows_handler"):
        ds = await store.get_search(search_id, owner_sub=user.sub)
        if ds is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="search not found",
            )
        columns, rows, truncated = await _cohort(
            request, search_id, ds, user, progress_id
        )
    return RowsResponse(
        id=search_id,
        columns=columns,
        rows=rows,
        total=len(rows),
        truncated=truncated,
    )


@router.get("/{search_id}/progress")
async def get_search_progress(
    search_id: str,
    progress_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Live Trino stats for the `/rows` query started with the same
    `progress_id`, polled by the SPA's loading indicator, or for the search's
    shared load that `/rows` is waiting on. Empty when neither is running."""
    token = progress.valid_token(progress_id)
    if token is not None:
        own = progress.get(_progress_key(search_id, user.sub, token))
        if own:
            return own
    if loads.enabled():
        return await loads.get_progress(search_id, user.sub) or {}
    return {}


@router.get("/{search_id}/accessions")
async def get_search_accessions(
    search_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    store: SearchStore = Depends(get_store),
) -> dict[str, Any]:
    """The accession numbers of the rows `GET /rows` serves."""
    ds = await store.get_search(search_id, owner_sub=user.sub)
    if ds is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="search not found",
        )
    _cols, rows, _truncated = await _cohort(request, search_id, ds, user, None)
    accessions = sorted(
        {str(r["accession_number"]) for r in rows if r.get("accession_number")}
    )
    return {"search_id": search_id, "accessions": accessions}
