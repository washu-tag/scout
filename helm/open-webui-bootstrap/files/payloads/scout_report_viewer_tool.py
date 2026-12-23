"""
title: Scout Report Viewer Tool
description: Save search SQL with the Scout report-viewer and surface
             the result in chat as a sample + evidence table for the
             LLM plus an iframe of the viewer for the user. Rows are
             evaluated on demand by the service (no materialization).
author: Scout Team
version: 0.1.0
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Literal, Optional

import httpx
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

_MAX_GET_IDS = 100
_MD_CELL_MAX = 400
_TABLE_MAX_CHARS = 40_000
_REPORTS_MAX_CHARS = 100_000
_REPORTS_MAX_LISTED = 100
_MAX_UPLOAD_BYTES = 32 * 1024 * 1024
EmbedKind = Literal["cohort", "chart"]
_EMBED_COHORT: EmbedKind = "cohort"
_EMBED_CHART: EmbedKind = "chart"
_MAX_CHARTS_PER_TURN = 4
_MAX_TURNS_TRACKED = 64
# turn key -> {"embeds": [(kind, url)], "lock": asyncio.Lock()}, LRU by write.
_TURN_EMBEDS: OrderedDict[str, dict[str, Any]] = OrderedDict()
_SESSION_EXPIRED_MESSAGE = (
    "Your sign-in expired and could not be renewed automatically. "
    "Sign in again, then regenerate this response."
)
_RENEW_EVENT_TIMEOUT = 20
_SIGN_IN_PROMPT_TIMEOUT = 900
# src must be set before appendChild: a src-less iframe fires load for
# about:blank on insertion, which would remove the frame before it navigates.
_RENEW_SESSION_JS = """
return await new Promise((resolve) => {
  const frame = document.createElement('iframe');
  frame.style.display = 'none';
  frame.src = '/oauth/oidc/login';
  const done = () => { clearTimeout(timer); frame.remove(); resolve(null); };
  const timer = setTimeout(done, 5000);
  frame.addEventListener('load', done);
  document.body.appendChild(frame);
});
"""
_SIGN_IN_JS = "window.location.assign('/oauth/oidc/login');"
# Same name and value oauth2-proxy sets on browser requests, so a dev
# intercept filtered on it catches the caller's chat traffic too.
_ROUTING_HEADER = "X-Auth-Request-Preferred-Username"
# Holds the un-awaited sign-in tasks so they aren't garbage-collected.
_PENDING_PROMPTS: set[asyncio.Task] = set()
_VIEWER_NOTE = (
    "The sample table above is a subset of results; an evidence table "
    "showing why each row matched is included alongside it. "
    "The full results are shown to the user in a search viewer above "
    "this message, alongside any charts you drew this turn, where they "
    "can sort, filter, and explore them. "
    "Call this tool at most once per turn; a second call replaces this "
    "viewer. "
    "Do not restate the tables or the SQL. Use the sample and evidence "
    "to confirm the query ran as intended, then reply with what the "
    "search includes and excludes, possible refinements, and "
    "clinically relevant follow-up questions, queries or charts worth "
    "running. "
    "A chart or aggregate you run next is about this cohort unless the "
    "user says otherwise: reuse this search's SQL rather than querying "
    "the whole table again."
)


class Tools:
    """Thin client over the Scout report-viewer service. Exposes
    LLM-callable methods: `scout_find_reports`, `scout_chart_sql`,
    `scout_query_sql`, `scout_get_reports`, `scout_get_chart_data`,
    all namespaced `scout_*` to disambiguate from OWUI built-ins
    (search_notes, view_note, etc.). See each method's docstring for
    its contract."""

    class Valves(BaseModel):
        report_viewer_internal_url: str = Field(
            default="http://report-viewer.scout-analytics:8000",
            description=(
                "In-cluster base URL of the report-viewer. The tool "
                "POSTs SQL here and embeds the public `view_url` it "
                "returns into the chat message."
            ),
        )
        request_timeout_seconds: int = Field(default=300, ge=10, le=600)

    def __init__(self) -> None:
        self.valves = self.Valves()

    async def scout_find_reports(
        self,
        sql: Optional[str] = None,
        sql_explanation: Optional[str] = None,
        file_id: Optional[str] = None,
        id_column: Optional[str] = None,
        id_header: Optional[str] = None,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        __oauth_token__: Any = None,
        __event_call__: Optional[Callable[[Any], Awaitable[Any]]] = None,
        __request__: Any = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __message_id__: Optional[str] = None,
    ) -> Any:
        """Save a SQL search over Scout's radiology reports and render
        the results in a viewer above your reply.

        Call this at most once per turn: a second call replaces the first
        viewer. Charts from `scout_chart_sql` in the same turn are
        unaffected and stay on screen next to it.

        Two modes:
        * SQL mode: pass `sql` (and optional `sql_explanation`).
          Every row must
          project `primary_report_identifier` and `accession_number`.
          Example:
              SELECT primary_report_identifier, accession_number,
                     epic_mrn, modality, service_name, message_dt,
                     patient_age, sex
              FROM reports_latest
              WHERE modality = 'CT'
        * File mode: pass `file_id` (uploaded CSV) and optionally
          `id_column` (one of `primary_report_identifier`,
          `accession_number`, `epic_mrn`, `patient_mpi`) and `id_header`
          (the CSV column holding the IDs). When omitted, the backend
          reuses the user's earlier choice for the file in this chat or
          infers the column from the header.
          Passing `sql` in file mode is optional: when set, it must
          include `{{cohort}}` exactly once and the backend substitutes
          the ID predicate. When omitted, a default projection is used.

        :param sql: SQL mode: full Trino query. File mode: optional
            custom SQL with `{{cohort}}` placeholder. To narrow an
            earlier search, paste its SQL verbatim and add clauses;
            do not rewrite its regex or negation blocks.
        :param sql_explanation: One- to three-sentence plain-language
            description of what the SQL matches. Surfaced in the
            "About this search" panel for the user.
        :param file_id: OWUI file id (file mode only).
        :param id_column: File mode only. See allowed values above.
        :param id_header: File mode only. The CSV column name holding the
            IDs, exactly as the user or an earlier result gave it.
        :return: Markdown sample + evidence tables for your reasoning,
            plus the full-result viewer rendered for the user.
        """
        auth = _Auth(__oauth_token__, __event_call__, __request__, __user__)
        # File mode: delegate to the file-import branch. The LLM passes
        # file_id from `__files__[0].id`; the tool reads file bytes
        # server-side and the LLM context never sees them.
        if file_id:
            return await self._import_from_file(
                file_id=file_id,
                id_column=id_column,
                id_header=id_header,
                sql=sql,
                sql_explanation=sql_explanation,
                __event_emitter__=__event_emitter__,
                auth=auth,
                __metadata__=__metadata__,
                __message_id__=__message_id__,
            )

        if not sql:
            return "Error: scout_find_reports requires either `sql` or `file_id`."

        # The viewer shows as soon as the search is saved, and its loading line
        # follows the search while this call waits for the sample.
        payload: dict[str, Any] = {"sql": sql, "defer_sample": True}
        if sql_explanation:
            payload["sql_explanation"] = sql_explanation
        chat_id = _chat_id(__metadata__)
        if chat_id:
            payload["owui_chat_id"] = chat_id

        await self._emit(__event_emitter__, "Searching reports…", done=False)
        try:
            created = await self._request("POST", "/api/searches", auth, json=payload)
        except ReportViewerServiceError as exc:
            await self._emit(
                __event_emitter__, self._status_error(exc, "Search failed"), done=True
            )
            return self._search_error(exc)

        if created.get("sample_pending"):
            await self._emit_embed(
                __event_emitter__,
                created["view_url"],
                kind=_EMBED_COHORT,
                message_id=__message_id__,
                metadata=__metadata__,
            )
            try:
                created = await self._request(
                    "GET", f"/api/searches/{created['id']}/sample", auth
                )
            except ServiceTimeoutError:
                await self._emit(
                    __event_emitter__, "Still searching, see the viewer", done=True
                )
                return (
                    "The search is still running. The viewer above shows its "
                    "progress and will show the reports when it finishes. You have "
                    "no rows from it: don't describe the results; tell the user the "
                    "viewer is still loading them."
                )
            except ReportViewerServiceError as exc:
                if exc.status == 409:
                    await self._emit(__event_emitter__, "Search cancelled", done=True)
                    return (
                        "The user cancelled this search in the viewer. Don't "
                        "describe results; ask what they would like instead."
                    )
                await self._emit(
                    __event_emitter__,
                    self._status_error(exc, "Search failed"),
                    done=True,
                )
                return self._search_error(exc)
            if not created.get("sample"):
                await self._emit(__event_emitter__, "No matching reports", done=True)
                return (
                    "No reports matched. Try scouting the data or broadening the "
                    "criteria."
                )
            await self._emit(__event_emitter__, "Found matching reports", done=True)
            return self._render_search_summary(created)

        if not created.get("sample"):
            await self._emit(__event_emitter__, "No matching reports", done=True)
            return (
                "No reports matched. Try scouting the data or broadening the criteria."
            )

        await self._emit(
            __event_emitter__, "Found matching reports, opening viewer", done=True
        )

        await self._emit_embed(
            __event_emitter__,
            created["view_url"],
            kind=_EMBED_COHORT,
            message_id=__message_id__,
            metadata=__metadata__,
        )

        return self._render_search_summary(created)

    async def scout_chart_sql(
        self,
        sql: str,
        vega_lite_spec: str,
        sql_explanation: Optional[str] = None,
        file_id: Optional[str] = None,
        id_column: Optional[str] = None,
        id_header: Optional[str] = None,
        zone: Optional[str] = None,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        __oauth_token__: Any = None,
        __event_call__: Optional[Callable[[Any], Awaitable[Any]]] = None,
        __request__: Any = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __message_id__: Optional[str] = None,
    ) -> str:
        """Chart a query's result for the user, one chart per call. Load the
        `scout-charting` skill for spec guidance first.

        Pass the SQL and the Vega-Lite spec together and omit `data`: the
        service runs the query and renders the chart, so neither the spec nor
        the rows come back to you. Aggregate in the SQL to one row per mark.
        Up to 4 charts per turn stay visible; past that the oldest drops.

        :param sql: Trino SQL for the chart's rows, already aggregated. In
            file mode, include `{{cohort}}` exactly once.
        :param vega_lite_spec: Vega-Lite spec as a JSON string, with no
            `data` key.
        :param sql_explanation: One to three plain sentences on the rows the
            SQL selects and what the chart does with them, shown to the user.
        :param file_id: Optional. OWUI file id of an uploaded ID CSV
            (`__files__[0].id`).
        :param id_column: Optional, file mode only: `primary_report_identifier`,
            `accession_number`, `epic_mrn` or `patient_mpi`. When omitted, the
            earlier choice for the file is reused, or it's inferred from the
            CSV header.
        :param id_header: Optional, file mode only. The CSV column holding the
            IDs.
        :param zone: Optional. `"clinical"` (default) for report tables,
            `"research"` for `research.*` and `access.*` tables. File mode
            is always clinical.
        :return: A one-line confirmation plus the chart's internal handle
            (keep it in mind for a later `scout_get_chart_data` call). The
            chart is rendered for the user above your message, next to
            anything else you rendered this turn; reply with
            interpretation only.
        """
        auth = _Auth(__oauth_token__, __event_call__, __request__, __user__)
        # Before the status emit, so a bad file reads as a file error.
        fetched: tuple[bytes, str] | None = None
        if file_id:
            got = await self._fetch_owui_file(file_id)
            if isinstance(got, str):
                return got
            fetched = got

        # str, not dict: Ollama silently drops gemma4 calls with malformed
        # object args, but a malformed string reaches here and can be retried.
        try:
            spec = (
                json.loads(vega_lite_spec)
                if isinstance(vega_lite_spec, str)
                else vega_lite_spec
            )
            json.dumps(spec)
        except (TypeError, ValueError, RecursionError) as exc:
            return (
                f"Error building chart: vega_lite_spec is not valid JSON ({exc}).\n\n"
                "Fix the spec and call scout_chart_sql again."
            )
        if not isinstance(spec, dict):
            return (
                "Error building chart: vega_lite_spec must be a JSON object.\n\n"
                "Fix the spec and call scout_chart_sql again."
            )

        await self._emit(__event_emitter__, "Building chart\u2026", done=False)
        try:
            if fetched:
                plot = await self._chart_from_file(
                    fetched=fetched,
                    sql=sql,
                    vega_lite_spec=spec,
                    sql_explanation=sql_explanation,
                    id_column=id_column,
                    id_header=id_header,
                    auth=auth,
                    metadata=__metadata__,
                )
            else:
                payload: dict[str, Any] = {
                    "sql": sql,
                    "vega_lite_spec": spec,
                    "sql_explanation": sql_explanation or "",
                    "owui_chat_id": _chat_id(__metadata__),
                }
                if zone:
                    payload["zone"] = zone
                plot = await self._request("POST", "/api/plots", auth, json=payload)
        except ServiceTimeoutError:
            await self._emit(__event_emitter__, "Chart timed out", done=True)
            return (
                f"Chart query timed out after "
                f"{self.valves.request_timeout_seconds}s. "
                "The SQL is valid, it just scans too much."
            )
        except ReportViewerServiceError as exc:
            await self._emit(
                __event_emitter__, self._status_error(exc, "Chart failed"), done=True
            )
            error = self._error_text(exc, "Error building chart")
            if isinstance(exc, SessionExpiredError) or exc.status == 409:
                return error
            return f"{error}\n\nFix the SQL or the spec and call scout_chart_sql again."
        await self._emit(__event_emitter__, "Chart created", done=True)
        evicted = await self._emit_embed(
            __event_emitter__,
            plot["view_url"],
            kind=_EMBED_CHART,
            message_id=__message_id__,
            metadata=__metadata__,
        )
        rendered = (
            f"An earlier chart from this turn was dropped (max "
            f"{_MAX_CHARTS_PER_TURN} per turn) - this chart rendered for the "
            "user above this message"
            if evicted
            else "Chart rendered for the user above this message"
        )
        return (
            f"{rendered} "
            f"(columns: {', '.join(plot.get('columns') or [])}). "
            "You cannot see the chart's rows/data or the Vega-Lite spec. "
            "Call scout_get_chart_data to read chart data for your reasoning. "
            "Otherwise do not assume the chart's values are what you expect. "
            "Describe what you plotted and anything about the query that may "
            "be relevant for a user to understand the chart. "
            "Do not add a data table or write a vega code fence.\n\n"
            + (f"{source}\n\n" if (source := self._cohort_source(plot)) else "")
            + f"Internal chart handle: {plot['id']}."
        )

    async def _chart_from_file(
        self,
        *,
        fetched: tuple[bytes, str],
        sql: str,
        vega_lite_spec: dict,
        sql_explanation: Optional[str],
        id_column: Optional[str],
        id_header: Optional[str],
        auth: Optional[_Auth],
        metadata: Optional[dict],
    ) -> dict:
        """Chart scoped to an uploaded CSV cohort. `sql` must include
        `{{cohort}}` exactly once."""
        contents, filename = fetched
        form: dict[str, str] = {
            "sql": sql,
            "vega_lite_spec": json.dumps(vega_lite_spec),
        }
        if sql_explanation:
            form["sql_explanation"] = sql_explanation
        if id_column:
            form["id_column"] = id_column
        if id_header:
            form["id_header"] = id_header
        chat_id = _chat_id(metadata)
        if chat_id:
            form["owui_chat_id"] = chat_id
        return await self._request(
            "POST",
            "/api/plots/from-file",
            auth,
            files={"file": (filename, contents, "text/csv")},
            data=form,
        )

    async def scout_get_chart_data(
        self,
        chart_id: str,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        __oauth_token__: Any = None,
        __event_call__: Optional[Callable[[Any], Awaitable[Any]]] = None,
        __request__: Any = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
    ) -> Any:
        """Fetch the SQL, explanation and rows behind a chart already in this
        conversation, to analyse it. Use the handle the user names, or your
        most recent chart's.

        :param chart_id: The chart's internal handle: the one the
            user named, or your most recent chart's if they didn't.
        :return: The chart's SQL, explanation, and rows as a markdown
            table, for you to interpret, not to restate as JSON or a
            fence.
        """
        auth = _Auth(__oauth_token__, __event_call__, __request__, __user__)
        await self._emit(__event_emitter__, "Reading chart data…", done=False)
        try:
            chat_id = _chat_id(__metadata__)
            plot = await self._request(
                "GET",
                f"/api/plots/{chart_id}",
                auth,
                params={"owui_chat_id": chat_id} if chat_id else None,
            )
        except ReportViewerServiceError as exc:
            await self._emit(
                __event_emitter__,
                self._status_error(exc, "Could not read the chart"),
                done=True,
            )
            return self._error_text(exc, "Error reading chart")
        await self._emit(__event_emitter__, "Chart data ready", done=True)
        return self._render_chart_data(plot)

    async def scout_query_sql(
        self,
        sql: str,
        file_id: Optional[str] = None,
        id_column: Optional[str] = None,
        id_header: Optional[str] = None,
        zone: Optional[str] = None,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        __oauth_token__: Any = None,
        __event_call__: Optional[Callable[[Any], Awaitable[Any]]] = None,
        __request__: Any = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
    ) -> Any:
        """Run an ad-hoc SQL query and return rows inline.

        No search is persisted; no iframe is rendered.

        :param sql: Trino SQL. Default to `reports_latest`
            (`reports_curated` for report history); use an `_epic_view`
            only for patient-across-reports questions. When `file_id`
            is set, include `{{cohort}}` exactly once and the backend
            substitutes the CSV cohort predicate.
        :param file_id: Optional. OWUI file id for a cohort CSV.
        :param id_column: Optional (file mode only).
        :param id_header: Optional (file mode only). The CSV column name
            holding the IDs.
        :param zone: Optional. `"clinical"` (default) for report tables,
            `"research"` for `research.*` and `access.*` tables. File mode
            is always clinical.
        :return: Markdown table of rows for direct inclusion in your
            prose reply.
        """
        auth = _Auth(__oauth_token__, __event_call__, __request__, __user__)
        if file_id:
            return await self._query_from_file(
                file_id=file_id,
                sql=sql,
                id_column=id_column,
                id_header=id_header,
                __event_emitter__=__event_emitter__,
                auth=auth,
                metadata=__metadata__,
            )
        payload: dict[str, Any] = {"sql": sql}
        if zone:
            payload["zone"] = zone
        chat_id = _chat_id(__metadata__)
        if chat_id:
            payload["owui_chat_id"] = chat_id
        await self._emit(__event_emitter__, "Running query…", done=False)
        try:
            agg = await self._request("POST", "/api/reports/query", auth, json=payload)
        except ReportViewerServiceError as exc:
            await self._emit(
                __event_emitter__, self._status_error(exc, "Query failed"), done=True
            )
            return self._error_text(exc, "Error running query")
        await self._emit(__event_emitter__, "Query complete", done=True)
        return self._format_aggregate(agg)

    async def _fetch_owui_file(self, file_id: str) -> tuple[bytes, str] | str:
        """Read an OWUI-uploaded file. Returns (contents, filename) or
        an error string suitable for the LLM."""
        try:
            from open_webui.models.files import Files
            from open_webui.storage.provider import Storage
        except Exception as exc:
            return f"Error: could not import OWUI file modules: {exc}"

        # OWUI 0.9.6 made get_file_by_id async; earlier versions were
        # sync. Await if we got a coroutine so this works on both.
        file_model = Files.get_file_by_id(file_id)
        if inspect.iscoroutine(file_model):
            file_model = await file_model
        if not file_model:
            return f"Error: file {file_id} not found in OWUI"
        file_path = getattr(file_model, "path", None)
        filename = getattr(file_model, "filename", None) or file_id
        if not file_path:
            return f"Error: file {file_id} has no readable path"
        # OWUI 0.9.6 returns a filesystem path; earlier versions returned
        # bytes or a file-like. Handle all three.
        try:
            got = Storage.get_file(file_path)
            if inspect.iscoroutine(got):
                got = await got
            if isinstance(got, str) and os.path.exists(got):
                if os.path.getsize(got) > _MAX_UPLOAD_BYTES:
                    return (
                        f"Error: {filename} exceeds "
                        f"{_MAX_UPLOAD_BYTES // (1024 * 1024)} MiB upload cap"
                    )
                with open(got, "rb") as _fh:
                    contents = _fh.read()
            elif hasattr(got, "read"):
                contents = got.read()
            else:
                contents = got
        except Exception as exc:
            return f"Error: could not read file {file_id}: {exc}"
        if not isinstance(contents, bytes):
            contents = str(contents).encode("utf-8")
        if len(contents) > _MAX_UPLOAD_BYTES:
            return (
                f"Error: {filename} exceeds "
                f"{_MAX_UPLOAD_BYTES // (1024 * 1024)} MiB upload cap"
            )
        return contents, filename

    async def _import_from_file(
        self,
        file_id: str,
        id_column: Optional[str] = None,
        id_header: Optional[str] = None,
        sql: Optional[str] = None,
        sql_explanation: Optional[str] = None,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        auth: Optional[_Auth] = None,
        __metadata__: Optional[dict] = None,
        __message_id__: Optional[str] = None,
    ) -> Any:
        """Forward an OWUI-uploaded CSV to the report-viewer service,
        which parses, dedups, validates, and saves the search.

        :param file_id: OWUI file id (typically `__files__[0].id`).
        :param id_column: Optional. Backend infers from CSV header when
            omitted.
        :param sql: Optional custom SQL with `{{cohort}}` placeholder.
        :param sql_explanation: Optional. Surfaced in the SPA "About
            this search" panel.
        """
        fetched = await self._fetch_owui_file(file_id)
        if isinstance(fetched, str):
            return fetched
        contents, filename = fetched

        await self._emit(
            __event_emitter__,
            f"Uploading {filename}…",
            done=False,
        )
        form: dict[str, str] = {}
        if id_column:
            form["id_column"] = id_column
        if id_header:
            form["id_header"] = id_header
        if sql:
            form["sql"] = sql
        if sql_explanation:
            form["sql_explanation"] = sql_explanation
        chat_id = _chat_id(__metadata__)
        if chat_id:
            form["owui_chat_id"] = chat_id
        try:
            created = await self._request(
                "POST",
                "/api/searches/from-file",
                auth,
                files={"file": (filename, contents, "text/csv")},
                data=form,
            )
        except ReportViewerServiceError as exc:
            await self._emit(
                __event_emitter__, self._status_error(exc, "Import failed"), done=True
            )
            return self._error_text(exc, "Error")
        count = created.get("count")
        if count == 0:
            await self._emit(__event_emitter__, "No matching reports", done=True)
            return self._render_no_reports(created)

        matched = (
            f"Matched {count:,} reports from your list"
            if count is not None
            else "Matched reports from your list"
        )
        await self._emit(__event_emitter__, matched, done=True)
        await self._emit_embed(
            __event_emitter__,
            created["view_url"],
            kind=_EMBED_COHORT,
            message_id=__message_id__,
            metadata=__metadata__,
        )
        return self._render_from_file_summary(created, filename, custom_sql=bool(sql))

    async def _query_from_file(
        self,
        file_id: str,
        sql: str,
        id_column: Optional[str] = None,
        id_header: Optional[str] = None,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        auth: Optional[_Auth] = None,
        metadata: Optional[dict] = None,
    ) -> Any:
        """One-shot cohort-scoped query. `sql` must include `{{cohort}}`
        exactly once."""
        fetched = await self._fetch_owui_file(file_id)
        if isinstance(fetched, str):
            return fetched
        contents, filename = fetched

        await self._emit(__event_emitter__, f"Querying {filename}…", done=False)
        form: dict[str, str] = {"sql": sql}
        if id_column:
            form["id_column"] = id_column
        if id_header:
            form["id_header"] = id_header
        chat_id = _chat_id(metadata)
        if chat_id:
            form["owui_chat_id"] = chat_id
        try:
            agg = await self._request(
                "POST",
                "/api/reports/query/from-file",
                auth,
                files={"file": (filename, contents, "text/csv")},
                data=form,
            )
        except ReportViewerServiceError as exc:
            await self._emit(
                __event_emitter__, self._status_error(exc, "Query failed"), done=True
            )
            return self._error_text(exc, "Error running query")
        await self._emit(__event_emitter__, "Query complete", done=True)
        return f"{self._cohort_source(agg)}\n\n{self._format_aggregate(agg)}".lstrip()

    async def scout_get_reports(
        self,
        ids: list[str],
        id_column: str = "primary_report_identifier",
        table: Optional[str] = None,
        __oauth_token__: Any = None,
        __event_call__: Optional[Callable[[Any], Awaitable[Any]]] = None,
        __request__: Any = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
    ) -> Any:
        """Fetch full report content (text, sections, diagnoses,
        metadata) by identifier.

        :param ids: Identifier list (max 100).
        :param id_column: Report-scoped (1 row each):
            `primary_report_identifier` (default), `accession_number`.
            Patient-scoped (all reports for that patient):
            `epic_mrn`, `patient_mpi`, `scout_patient_id`.
        :param table: Optional source table. Default `reports_curated`
            (all report versions, all patients). Pass an epic view
            (`reports_curated_epic_view` / `reports_latest_epic_view`)
            to resolve patient identity across HL7 versions; required
            for `id_column=scout_patient_id`. Epic views omit reports
            with an inconsistent patient graph.
        """
        auth = _Auth(__oauth_token__, __event_call__, __request__, __user__)
        if not ids:
            return "Error: ids must be a non-empty list."
        if len(ids) > _MAX_GET_IDS:
            return f"Error: at most {_MAX_GET_IDS} ids per call."
        payload: dict[str, Any] = {"ids": ids, "id_column": id_column}
        if table:
            payload["table"] = table
        chat_id = _chat_id(__metadata__)
        if chat_id:
            payload["owui_chat_id"] = chat_id
        try:
            result = await self._request(
                "POST", "/api/reports/read", auth, json=payload
            )
        except ReportViewerServiceError as exc:
            return self._error_text(exc, "Error reading reports")
        return _fit_reports(result)

    @staticmethod
    def _token_from_owui(oauth: Any) -> Optional[str]:
        """OWUI passes `__oauth_token__` as either a string access_token
        or a dict like `{access_token, refresh_token, ...}`. Normalize."""
        if not oauth:
            return None
        if isinstance(oauth, dict):
            return oauth.get("access_token") or None
        if isinstance(oauth, str):
            return oauth
        return None

    async def _request(
        self, method: str, path: str, auth: Optional[_Auth], **kwargs: Any
    ) -> dict:
        """Call report-viewer with the caller's OWUI token, renewing it once
        when missing or rejected. Safe to retry: report-viewer rejects a bad
        bearer before doing any work."""
        url = f"{self.valves.report_viewer_internal_url.rstrip('/')}{path}"

        async def attempt(bearer: Optional[str]) -> Optional[httpx.Response]:
            if not bearer:
                return None
            headers = {"Authorization": f"Bearer {bearer}"}
            username = _routing_username(bearer)
            if username:
                headers[_ROUTING_HEADER] = username
            try:
                async with httpx.AsyncClient(
                    timeout=self.valves.request_timeout_seconds
                ) as c:
                    return await c.request(method, url, headers=headers, **kwargs)
            except httpx.TimeoutException:
                raise ServiceTimeoutError("timed out")
            except httpx.RequestError:
                raise ReportViewerServiceError(
                    "report-viewer is temporarily unavailable"
                )

        r = await attempt(auth.bearer if auth else None)
        if r is None or r.status_code == 401:
            renewed = await auth.renew() if auth else None
            if not renewed:
                if auth:
                    auth.prompt_signin()
                raise SessionExpiredError(_SESSION_EXPIRED_MESSAGE)
            r = await attempt(renewed)
            if r.status_code == 401:
                raise SessionExpiredError(_SESSION_EXPIRED_MESSAGE)
        if r.status_code >= 400:
            raise _service_error(r)
        return r.json()

    @staticmethod
    def _render_search_summary(created: dict) -> str:
        """Sample table and per-row match evidence, both keyed by
        id_column so they align visually."""
        columns: list[str] = created.get("columns") or []
        sample: list[dict] = created.get("sample") or []
        evidence: list[dict] = created.get("evidence") or []
        sid = created.get("id") or ""
        id_column = created.get("id_column") or ""

        parts = [
            f"SQL ran across {len(columns)} columns. The viewer holds the full "
            f"result. Below is a sample of {len(sample)} rows in scan order, so you "
            "know the result's shape: not a random sample and not a summary of the "
            "cohort. You do not have a row count, do not state one."
        ]

        if sample and columns:
            parts.append("")
            parts.extend(_md_table(columns, sample))

        ev_cols = [
            id_column,
            "matched on",
            "positive evidence",
            "negative evidence",
            "matched diagnoses",
        ]
        ev_rows = [
            {
                id_column: ev.get(id_column, ""),
                "matched on": ev.get("matched_on") or "",
                "positive evidence": ev.get("positive_evidence") or "",
                "negative evidence": ev.get("negative_evidence") or "",
                "matched diagnoses": "; ".join(ev.get("matched_diagnoses") or []),
            }
            for ev in evidence
            if ev.get("matched_on")
            or ev.get("positive_evidence")
            or ev.get("matched_diagnoses")
        ]
        if ev_rows:
            parts.append("")
            parts.extend(_md_table(ev_cols, ev_rows))

        parts.append("")
        parts.append(_VIEWER_NOTE)
        parts.append("")
        parts.append(f"Internal search handle: {sid}.")
        return "\n".join(parts)

    @staticmethod
    def _render_no_reports(created: dict) -> str:
        """An empty file-mode search, saying whether the file's IDs are in
        Scout at all."""
        id_count = created.get("id_count")
        matched = created.get("matched_id_count")
        column = created.get("id_column") or "the chosen column"
        if isinstance(id_count, int) and isinstance(matched, int) and matched:
            text = (
                f"No reports matched. {matched:,} of the file's {id_count:,} "
                f"unique IDs are in Scout's reports as {column}, so the column "
                "is likely right. If the SQL reads another table, such as an "
                "epic view (which leaves some reports out), check that table; "
                "otherwise the query's other conditions matched nothing, so "
                "loosen them."
            )
        elif isinstance(id_count, int) and isinstance(matched, int):
            text = (
                f"No reports matched: none of the file's {id_count:,} unique IDs "
                f"are in Scout as {column}. Try a different ID column."
            )
        else:
            text = "None of the IDs in your list matched. Try a different ID column."
        source = Tools._cohort_source(created)
        return f"{text}\n\n{source}" if source else text

    @staticmethod
    def _render_from_file_summary(
        created: dict, filename: str, custom_sql: bool = False
    ) -> str:
        count = created.get("count")
        columns: list[str] = created.get("columns") or []
        sample: list[dict] = created.get("sample") or []
        unmatched_count = int(created.get("unmatched_count") or 0)
        sid = created.get("id") or ""

        cnt = f"{count:,}" if isinstance(count, int) else "an unknown number of"
        rows_word = "report" if count == 1 else "reports"
        parts = [f"Imported {cnt} {rows_word} from {filename}."]
        source = Tools._cohort_source(created)
        if source:
            parts.append(source)
        id_count = created.get("id_count")
        matched = created.get("matched_id_count")
        if isinstance(id_count, int) and isinstance(matched, int) and custom_sql:
            parts.append(
                f"{matched:,} of the file's {id_count:,} unique IDs are in Scout; "
                f"{unmatched_count:,} aren't."
            )
        elif isinstance(id_count, int) and isinstance(matched, int):
            parts.append(
                f"{matched:,} of the file's {id_count:,} unique IDs matched a "
                f"report; {unmatched_count:,} matched none."
            )
        elif isinstance(id_count, int):
            parts.append(
                f"The file holds {id_count:,} unique IDs; they weren't checked "
                "against Scout one by one."
            )
        # Older backends only (no matched_id_count). Counts, never the IDs.
        if unmatched_count and not isinstance(matched, int):
            parts.append(
                "1 ID wasn't found."
                if unmatched_count == 1
                else f"{unmatched_count:,} IDs weren't found."
            )
        if sample and columns:
            parts.append("")
            parts.extend(_md_table(columns, sample))
        parts.append("")
        parts.append(_VIEWER_NOTE)
        parts.append("")
        parts.append(f"Internal search handle: {sid}.")
        return "\n".join(parts)

    @staticmethod
    def _cohort_source(resp: dict) -> str:
        """Which CSV column a file-mode call read, and what to pass on later
        calls with the same file. Only a column the user chose is repeated."""
        column = resp.get("id_column")
        if not column:
            return ""
        header = resp.get("id_header")
        quoted = json.dumps(header, ensure_ascii=False) if header else ""
        where = f"the CSV column {quoted}" if header else "the file's only column"
        parts = [f"Cohort IDs were read from {where} and matched on {column}."]
        if resp.get("column_inferred"):
            parts.append("The column was inferred; tell the user which one was used.")
        parts.extend(resp.get("notes") or [])
        if resp.get("column_inferred"):
            parts.append(
                "Leave id_column and id_header unset on later calls with this "
                "file unless the user picks a different column."
            )
        else:
            repeat = f'id_column="{column}"'
            if header:
                repeat += f" and id_header={quoted}"
            parts.append(
                f"Pass {repeat} on later calls with this file unless the user "
                "picks a different column."
            )
        return " ".join(parts)

    @staticmethod
    def _format_aggregate(agg: dict) -> str:
        """Render an aggregate result as a small markdown table so the
        LLM can drop it straight into its prose reply. Service returns
        `{columns, rows, truncated}`. Empty result → a literal "no rows"
        marker the LLM can phrase around."""
        cols: list[str] = agg.get("columns") or []
        rows: list[dict] = agg.get("rows") or []
        if not rows:
            return "Aggregate query returned no rows."
        lines, _ = _fit_table(
            cols,
            rows,
            bool(agg.get("truncated")),
            "They're in the query's order, which is arbitrary without ORDER "
            "BY. To summarise, aggregate further; for the top rows, ORDER BY "
            "and LIMIT; for a list of reports the user can browse, use "
            "scout_find_reports.",
        )
        return "\n".join(lines)

    @staticmethod
    def _render_chart_data(plot: dict) -> str:
        """SQL + explanation + rows for a chart the user is already
        looking at, so the LLM can interpret it rather than re-render
        or restate it."""
        sql = plot.get("sql") or ""
        explanation = plot.get("sql_explanation") or ""
        rows: list[dict] = plot.get("rows") or []
        parts: list[str] = []
        if explanation:
            parts.append(explanation)
            parts.append("")
        parts.append(f"SQL:\n```sql\n{sql}\n```")
        whole = True
        if rows:
            parts.append("")
            table, whole = _fit_table(
                list(rows[0].keys()),
                rows,
                bool(plot.get("truncated")),
                "They're in no particular order.",
            )
            parts.extend(table)
        else:
            parts.append("")
            parts.append("Query returned no rows.")
        parts.append("")
        if whole:
            parts.append(
                "This is the data behind the chart the user is already looking "
                "at. Do not restate it as a table or JSON, and do not call "
                "scout_chart_sql again unless the user asks for a new or "
                "revised chart. Reply with your analysis: patterns, outliers, "
                "anything worth flagging."
            )
        else:
            parts.append(
                "This is only part of the data behind the chart the user is "
                "already looking at, so it can't show totals, extremes or "
                "trends. Get those with scout_query_sql aggregates over the "
                "chart's SQL before you describe them. Do not restate these "
                "rows as a table or JSON, and do not call scout_chart_sql "
                "again unless the user asks for a new or revised chart."
            )
        return "\n".join(parts)

    @staticmethod
    def _error_text(exc: ReportViewerServiceError, prefix: str) -> str:
        """A SessionExpiredError message, or a 409's (the chat works in the
        other zone), is already complete and user-facing; other failures get
        the caller's context prefix."""
        if isinstance(exc, SessionExpiredError):
            return str(exc)
        if exc.status == 409 and exc.detail:
            return exc.detail
        return f"{prefix}: {exc}"

    @classmethod
    def _search_error(cls, exc: ReportViewerServiceError) -> str:
        error = cls._error_text(exc, "Error fetching reports")
        if exc.status == 400:
            return f"{error}\n\nFix the SQL and call scout_find_reports again."
        return error

    @staticmethod
    def _status_error(exc: ReportViewerServiceError, what: str) -> str:
        """Status-pill text. `what` is the fallback for failures only the
        model can act on; the full message still goes to it via the return."""
        if isinstance(exc, SessionExpiredError):
            return str(exc)
        if isinstance(exc, ServiceTimeoutError):
            return "Timed out, try a narrower query"
        if exc.status in (409, 413) and exc.detail:
            return exc.detail  # already written for the user
        if exc.status == 404:
            return "Not found"
        if exc.status == 0 or exc.status >= 500:
            return "Scout is temporarily unavailable, try again in a moment"
        return what

    @staticmethod
    async def _emit(
        emitter: Optional[Callable[[Any], Awaitable[None]]],
        text: str,
        *,
        done: bool,
    ) -> None:
        if emitter is None:
            return
        try:
            await emitter(
                {
                    "type": "status",
                    "data": {"description": text, "done": done},
                }
            )
        except Exception:
            log.debug("status emit failed (non-fatal)", exc_info=True)

    @staticmethod
    async def _emit_embed(
        emitter: Optional[Callable[[Any], Awaitable[None]]],
        url: str,
        *,
        kind: EmbedKind,
        message_id: Any = None,
        metadata: Optional[dict] = None,
    ) -> bool:
        """Render this turn's viewers and charts in `message.embeds`. Returns
        whether an older chart was evicted to make room for this one.

        OWUI assigns `message.embeds = data.embeds` outright, so a bare
        single-URL emit wipes whatever an earlier tool call in the same turn
        rendered. The emitter is write-only, so the turn's list is tracked
        here and replayed whole on every call: charts accumulate, and a
        second cohort viewer supersedes the first.

        Without a message id one turn cannot be told from the next, so the
        URL is emitted alone and nothing is stored.
        """
        if emitter is None:
            return False
        key = _turn_key(message_id, metadata)
        if not key:
            await Tools._send_embeds(emitter, [url])
            return False
        entry, evicted = _record_embed(key, kind, url)
        # Held across the send so parallel tool calls in one turn cannot land
        # their snapshots out of order.
        async with entry["lock"]:
            await Tools._send_embeds(emitter, [u for _, u in entry["embeds"]])
        return evicted

    @staticmethod
    async def _send_embeds(
        emitter: Callable[[Any], Awaitable[None]], urls: list[str]
    ) -> None:
        """`replace` is inert in OWUI 0.11 (it always assigns) but states the
        intent if append semantics ever land."""
        try:
            await emitter(
                {
                    "type": "embeds",
                    "data": {"embeds": urls, "replace": True},
                }
            )
        except Exception:
            log.debug("embeds emit failed (non-fatal)", exc_info=True)


class ReportViewerServiceError(RuntimeError):
    def __init__(self, message: str, *, status: int = 0, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


class SessionExpiredError(ReportViewerServiceError):
    """No usable OWUI token, even after trying to renew it."""


class ServiceTimeoutError(ReportViewerServiceError):
    """The request outlived `request_timeout_seconds`. The query is valid, so
    this is a cost signal, not something to fix in the SQL."""


class _Auth:
    """The caller's token for one tool call, and the means to renew it.
    `__oauth_token__` is resolved once per turn, so it can expire mid-turn or
    belong to an SSO session that has since ended (issue #655)."""

    def __init__(self, oauth: Any, caller: Any, request: Any, user: Any) -> None:
        self.bearer = Tools._token_from_owui(oauth)
        self._caller = caller
        self._request = request
        self._user_id = user.get("id") if isinstance(user, dict) else None
        self._renew_attempted = False

    async def renew(self) -> Optional[str]:
        """A new bearer, or None when only an interactive sign-in will do."""
        bearer = await self._session_bearer()
        if bearer and bearer != self.bearer:
            return bearer
        if self._renew_attempted:
            return None
        self._renew_attempted = True
        log.info("Scout session renewal: re-authenticating in the browser")
        await self._call({"type": "execute", "data": {"code": _RENEW_SESSION_JS}})
        bearer = await self._session_bearer()
        return bearer if bearer and bearer != self.bearer else None

    def prompt_signin(self) -> None:
        """Not awaited, so the turn ends with an explanation instead of
        waiting on the modal."""
        if not callable(self._caller):
            return
        task = asyncio.create_task(self._signin_flow())
        _PENDING_PROMPTS.add(task)
        task.add_done_callback(_PENDING_PROMPTS.discard)

    async def _signin_flow(self) -> None:
        confirmed = await self._call(
            {
                "type": "confirmation",
                "data": {
                    "title": "Session ended",
                    "message": (
                        "Your sign-in expired. Sign in again to keep working "
                        "- this chat is saved."
                    ),
                },
            },
            timeout=_SIGN_IN_PROMPT_TIMEOUT,
        )
        # OWUI reports a timeout or a closed tab as a truthy {"error": ...}.
        if confirmed is True:
            await self._call({"type": "execute", "data": {"code": _SIGN_IN_JS}})

    async def _session_bearer(self) -> Optional[str]:
        """OWUI's own token resolution, which refreshes an expired token.
        Reaches into OWUI internals, so failure costs the retry, not the tool."""
        if self._request is None or not self._user_id:
            return None
        try:
            from open_webui.utils.middleware import get_system_oauth_token

            token = await get_system_oauth_token(
                self._request, SimpleNamespace(id=self._user_id)
            )
        except Exception:
            log.exception("Could not read the OWUI OAuth session")
            return None
        return Tools._token_from_owui(token)

    async def _call(self, event: dict, timeout: int = _RENEW_EVENT_TIMEOUT) -> Any:
        """Round-trip an event through the user's browser. OWUI's own call has
        no timeout by default."""
        if not callable(self._caller):
            return None
        try:
            return await asyncio.wait_for(self._caller(event), timeout=timeout)
        except asyncio.TimeoutError:
            log.info(
                "OWUI event call timed out after %ss: %s", timeout, event.get("type")
            )
            return None
        except Exception:
            log.exception("OWUI event call failed: %s", event.get("type"))
            return None


def _routing_username(bearer: str) -> str:
    """`preferred_username` from the bearer, unverified. Routing only:
    report-viewer authenticates on the bearer itself."""
    try:
        payload = bearer.split(".")[1]
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
        return str(claims.get("preferred_username") or "")
    except (IndexError, ValueError, AttributeError):
        return ""


def _chat_id(meta: Any) -> str:
    """Pull `chat_id` out of OWUI's `__metadata__` so the SPA can group
    searches by conversation. Falls back to empty string if absent."""
    if isinstance(meta, dict):
        return str(meta.get("chat_id") or "")
    return ""


def _turn_key(message_id: Any, meta: Any) -> str:
    """Identity of the assistant message being built. OWUI injects
    `__message_id__` flat; older builds carry it only in `__metadata__`.
    `chat_id` namespaces it so ids cannot collide across chats. Empty means
    no turn identity: keying on chat_id or session_id alone would replay one
    turn's embeds into the next."""
    mid = str(message_id or "")
    if not mid and isinstance(meta, dict):
        mid = str(meta.get("message_id") or meta.get("assistant_message_id") or "")
    return f"{_chat_id(meta)}:{mid}" if mid else ""


def _next_embeds(
    prev: list[tuple[str, str]], kind: str, url: str
) -> tuple[list[tuple[str, str]], bool]:
    """Fold one embed into a turn's list. Charts accumulate in emission
    order; at most one cohort viewer survives, and a newer one lands last.
    Over the cap the oldest chart is dropped, never the cohort."""
    out = [
        e
        for e in prev
        if e != (kind, url) and not (kind == _EMBED_COHORT and e[0] == _EMBED_COHORT)
    ]
    out.append((kind, url))
    charts = [i for i, e in enumerate(out) if e[0] == _EMBED_CHART]
    dropped = charts[: max(0, len(charts) - _MAX_CHARTS_PER_TURN)]
    for i in reversed(dropped):
        del out[i]
    return out, bool(dropped)


def _record_embed(key: str, kind: str, url: str) -> tuple[dict[str, Any], bool]:
    """Fold `url` into the turn's entry, LRU-evicting stale turns so a
    long-lived process cannot accumulate one entry per message."""
    entry = _TURN_EMBEDS.get(key)
    if entry is None:
        entry = {"embeds": [], "lock": asyncio.Lock()}
        _TURN_EMBEDS[key] = entry
    entry["embeds"], evicted = _next_embeds(entry["embeds"], kind, url)
    _TURN_EMBEDS.move_to_end(key)
    while len(_TURN_EMBEDS) > _MAX_TURNS_TRACKED:
        _TURN_EMBEDS.popitem(last=False)
    return entry, evicted


def _md_table(columns: list[str], rows: list[dict]) -> list[str]:
    """Markdown table lines. Cells truncate at _MD_CELL_MAX to bound
    chat context against a runaway projection; under typical use the
    excerpt + projection columns are well under the cap."""
    header = "| " + " | ".join(columns) + " |"
    sep = "|" + "|".join("---" for _ in columns) + "|"
    out = [header, sep]
    for r in rows:
        cells = []
        for c in columns:
            raw = r.get(c)
            v = "" if raw is None else str(raw)
            v = v.replace("|", "\\|").replace("\n", " ")
            if len(v) > _MD_CELL_MAX:
                v = v[: _MD_CELL_MAX - 1] + "…"
            cells.append(v)
        out.append("| " + " | ".join(cells) + " |")
    return out


def _fit_table(
    columns: list[str], rows: list[dict], truncated: bool, hint: str
) -> tuple[list[str], bool]:
    """`_md_table` of the rows that fit in _TABLE_MAX_CHARS, and whether
    that is the whole result. If not, a line above the table gives the
    total, then `hint`."""
    lines = _md_table(columns, rows)
    size = len(lines[0]) + len(lines[1]) + 2
    shown = 0
    for line in lines[2:]:
        size += len(line) + 1
        if size > _TABLE_MAX_CHARS:
            break
        shown += 1
    if shown == len(rows) and not truncated:
        return lines, True
    total = f"more than {len(rows)}" if truncated else str(len(rows))
    note = f"Showing {shown} of {total} rows. {hint}"
    if truncated:
        note += " For the exact total, use count(*) OVER ()."
    return [note, ""] + lines[: shown + 2], False


def _fit_reports(result: dict) -> str:
    """`result` as JSON, keeping the reports that fit in _REPORTS_MAX_CHARS
    (at least one), with a closing line when any are left out. The line's
    batch size fits even the largest report, so a follow-up read comes back
    whole."""
    rows: list[dict] = result.get("rows") or []
    base = len(json.dumps(dict(result, rows=[], highlights=[]), default=str, indent=2))
    sizes = [len(json.dumps({"rows": [row]}, default=str, indent=2)) for row in rows]
    size = base
    kept = 0
    for row_size in sizes:
        size += row_size
        if kept and size > _REPORTS_MAX_CHARS:
            break
        kept += 1
    if kept == len(rows):
        return json.dumps(result, default=str, indent=2)
    cut = dict(
        result,
        rows=rows[:kept],
        highlights=(result.get("highlights") or [])[:kept],
    )
    rest = [r.get("primary_report_identifier") for r in rows[kept:]]
    listed = (
        f", first {_REPORTS_MAX_LISTED} listed"
        if len(rest) > _REPORTS_MAX_LISTED
        else ""
    )
    batch = max(1, (_REPORTS_MAX_CHARS - base) // max(sizes))
    return (
        json.dumps(cut, default=str, indent=2)
        + f"\n\nShowing {kept} of {len(rows)} reports. The other "
        f"{len(rest)}{listed}, by primary_report_identifier: "
        f"{json.dumps(rest[:_REPORTS_MAX_LISTED])}. Read them {batch} at a time "
        'with id_column="primary_report_identifier", and don\'t ask for the '
        "reports above again."
    )


def _service_error(resp: httpx.Response) -> ReportViewerServiceError:
    """Message for the model; status and detail kept for the status pill."""
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict) and body.get("detail"):
            detail = str(body["detail"])
    except Exception:
        pass
    return ReportViewerServiceError(
        f"{resp.status_code}: {detail or resp.text[:200]}",
        status=resp.status_code,
        detail=detail,
    )
