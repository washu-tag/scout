"""HTTP routes for `/api/plots`.

A chart is saved SQL plus a Vega-Lite spec. `GET /{id}` re-runs the SQL for
the iframe, so charts stay live and no result rows are stored, same bargain as
a saved search. `GET /api/plots` lists the caller's charts for the SPA
homepage, which shows them next to saved searches.

`POST /from-file` charts an uploaded CSV cohort; its ID list is stored with the
chart so every re-run binds the same rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import vl_convert
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)

from .. import cache, metrics, progress, trino_client
from ..auth import User, get_current_user
from ..config import settings
from ..csv_upload import (
    assert_cohort_placeholder,
    dedup_ids,
    guard_upload_size,
    quote_ident,
    resolve_upload,
    substitute_cohort,
)
from ..ids import new_plot_id
from ..models import (
    REPORT_BODY_COLUMNS,
    PlotDetail,
    PlotMeta,
    PlotRequest,
    PlotResponse,
)
from ..store import (
    ChatZoneStore,
    PlotStore,
    UploadChoiceStore,
    get_chat_zone_store,
    get_plot_store,
    get_upload_choice_store,
)
from ..zones import pin_zone, resolve_zone

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/plots", tags=["plots"])

# Must match the Vega-Lite version the frontend and vl-convert-python compile against.
VEGA_LITE_SCHEMA = "https://vega.github.io/schema/vega-lite/v6.json"

_HEAVY_COLS = REPORT_BODY_COLUMNS


# Viewer-owned keys; `usermeta` too since vega-embed lets a spec override
# our CSP-safe embed options (e.g. re-enable eval-based codegen) via it.
_COSMETIC_KEYS: frozenset[str] = frozenset(
    {"config", "background", "padding", "width", "height", "autosize", "usermeta"}
)


_SCALE_PALETTE_KEYS: frozenset[str] = frozenset({"scheme", "range"})


def _strip_nested(node: Any) -> Any:
    """Drops `data` and cosmetic/viewer-owned keys at any depth - a nested
    child spec could otherwise keep its own `data.values`, `width`, etc. -
    and palette keys from any `scale`."""
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key == "data" or key in _COSMETIC_KEYS:
                continue
            if key == "scale" and isinstance(value, dict):
                value = {k: v for k, v in value.items() if k not in _SCALE_PALETTE_KEYS}
            out[key] = _strip_nested(value)
        return out
    if isinstance(node, list):
        return [_strip_nested(item) for item in node]
    return node


# Clicking a legend entry isolates that series. Synthesised here rather than
# asked of the model: on a categorised spec the params/opacity pair is roughly
# a third of the characters and two extra levels of nesting, and every one of
# them is a chance to get it wrong.
_LEGEND_PARAM = "rv_legend"
_DIMMED = 0.2


def _binds_legend(node: Any) -> bool:
    if isinstance(node, dict):
        return node.get("bind") == "legend" or any(
            _binds_legend(value) for value in node.values()
        )
    if isinstance(node, list):
        return any(_binds_legend(item) for item in node)
    return False


def _add_legend_toggle(spec: dict[str, Any]) -> dict[str, Any]:
    """Bind a point selection on the `color` field to the legend.

    Single views only - a selection param belongs on the unit spec, not above a
    layer or facet. A spec that already binds something to its legend, or that
    uses `opacity` for something of its own, is left alone.
    """
    if "mark" not in spec:
        return spec
    encoding = spec.get("encoding")
    if not isinstance(encoding, dict):
        return spec
    color = encoding.get("color")
    if not isinstance(color, dict) or not isinstance(color.get("field"), str):
        return spec
    if "opacity" in encoding or _binds_legend(spec):
        return spec
    params = spec.get("params")
    params = list(params) if isinstance(params, list) else []
    return {
        **spec,
        "params": params
        + [
            {
                "name": _LEGEND_PARAM,
                "select": {"type": "point", "fields": [color["field"]]},
                "bind": "legend",
            }
        ],
        "encoding": {
            **encoding,
            "opacity": {
                "condition": {"param": _LEGEND_PARAM, "value": 1},
                "value": _DIMMED,
            },
        },
    }


def _wrap_sql(sql: str) -> str:
    """Strip a trailing `;` so the SQL can be nested as a subquery."""
    return sql.rstrip().rstrip(";")


def _progress_key(plot_id: str, user_sub: str, token: str) -> str:
    return f"plot:{plot_id}:{user_sub}:{token}"


def _clean_spec(raw_spec: Any) -> dict[str, Any]:
    """Strip viewer-owned/palette keys once, before validating, so the
    render check covers what actually gets persisted, not the raw input.
    Checks for a `url` on the raw spec first - stripping `data` would
    otherwise silently remove the evidence before it could be rejected."""
    if not isinstance(raw_spec, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="vega_lite_spec must be a JSON object",
        )
    _reject_foreign_urls(raw_spec)
    return _strip_nested(raw_spec)


def _reject_foreign_urls(node: Any) -> None:
    """`data.url` fetches off-origin; `encoding.href` navigates there on
    click (and could leak query-string data), calculate-derived or not."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("url", "href"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"spec must not set any '{key}'; omit `data` entirely and "
                        "the service attaches the rows it just queried"
                    ),
                )
            _reject_foreign_urls(value)
    elif isinstance(node, list):
        for item in node:
            _reject_foreign_urls(item)


def _reject_bad_legend_bind(node: Any) -> None:
    """Valid form is `"bind": "legend"`, not `{"legend": true}`."""
    if isinstance(node, dict):
        bind = node.get("bind")
        if isinstance(bind, dict) and bind.get("legend") is True:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    'bind must be the string "legend", not '
                    '{"legend": true} - use "bind": "legend" on the param'
                ),
            )
        for value in node.values():
            _reject_bad_legend_bind(value)
    elif isinstance(node, list):
        for item in node:
            _reject_bad_legend_bind(item)


# The type names Vega-Lite knows. A model that reaches for the shorthand writes
# one of these as the key instead of as the value of `type`.
_TYPE_NAMES: frozenset[str] = frozenset(
    {"quantitative", "ordinal", "nominal", "temporal", "geojson"}
)


def _reject_untyped_channels(node: Any) -> None:
    """An encoding channel with a `field` needs an explicit `"type"`.

    `{"field": "n", "quantitative": true}` is not Vega-Lite. The unknown key is
    ignored, the channel is left untyped, and the chart compiles and renders -
    wrongly, with counts drawn as a discrete axis - so neither the renderer nor
    `_reject_uncompilable_spec` catches it.
    """
    if isinstance(node, dict):
        encoding = node.get("encoding")
        if isinstance(encoding, dict):
            for channel, definition in encoding.items():
                entries = definition if isinstance(definition, list) else [definition]
                for entry in entries:
                    if not isinstance(entry, dict) or "type" in entry:
                        continue
                    if not isinstance(entry.get("field"), str):
                        continue
                    shorthand = sorted(_TYPE_NAMES & set(entry))
                    hint = (
                        f'; write "type": "{shorthand[0]}" rather than '
                        f'"{shorthand[0]}" as a key'
                        if shorthand
                        else ""
                    )
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"encoding channel {channel!r} names a field but has "
                            f'no "type"{hint}'
                        ),
                    )
        for value in node.values():
            _reject_untyped_channels(value)
    elif isinstance(node, list):
        for item in node:
            _reject_untyped_channels(item)


def _spec_transform_outputs(node: Any) -> set[str]:
    """Field names a `transform` introduces - not expected among SQL columns.
    `aggregate`/`joinaggregate`/`window` nest their `as` one level deeper,
    inside each op entry, rather than on the transform stage itself."""
    out: set[str] = set()
    if isinstance(node, dict):
        for t in node.get("transform") or []:
            if not isinstance(t, dict):
                continue
            as_ = t.get("as")
            if isinstance(as_, str):
                out.add(as_)
            elif isinstance(as_, list):
                out.update(a for a in as_ if isinstance(a, str))
            for key in ("aggregate", "joinaggregate", "window"):
                for op in t.get(key) or []:
                    if isinstance(op, dict) and isinstance(op.get("as"), str):
                        out.add(op["as"])
        for value in node.values():
            out |= _spec_transform_outputs(value)
    elif isinstance(node, list):
        for item in node:
            out |= _spec_transform_outputs(item)
    return out


def _spec_fields(node: Any) -> set[str]:
    """Every `field` referenced anywhere in the spec's encodings."""
    out: set[str] = set()
    if isinstance(node, dict):
        field = node.get("field")
        if isinstance(field, str):
            out.add(field)
        for value in node.values():
            out |= _spec_fields(value)
    elif isinstance(node, list):
        for item in node:
            out |= _spec_fields(item)
    return out


def _reject_unknown_fields(spec: dict[str, Any], columns: list[str]) -> None:
    # _HEAVY_COLS never reach the renderer, so they aren't "known" either.
    available = [c for c in columns if c not in _HEAVY_COLS]
    known = set(available) | _spec_transform_outputs(spec)
    unknown = sorted(_spec_fields(spec) - known)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"vega_lite_spec references field(s) not in the query's "
                f"columns: {unknown}. SQL returns: {available}"
            ),
        )


_RENDER_TIMEOUT_SECONDS = 10
# Separate from the default executor so a stuck render can't starve Trino/auth.
_RENDER_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="vl-render")


async def _reject_uncompilable_spec(spec: dict[str, Any]) -> None:
    """Catch-all: actually render the spec rather than just inspecting it."""
    loop = asyncio.get_running_loop()
    try:
        await asyncio.wait_for(
            loop.run_in_executor(_RENDER_EXECUTOR, vl_convert.vegalite_to_svg, spec),
            timeout=_RENDER_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="vega_lite_spec took too long to render",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"vega_lite_spec failed to render: {exc}",
        )


def _parse_spec_form(raw: str) -> dict[str, Any]:
    """The spec rides as JSON text; a multipart body can't carry a JSON object."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"vega_lite_spec must be valid JSON: {exc}",
        )


async def _validate_spec(spec: dict[str, Any]) -> None:
    if not any(
        k in spec
        for k in ("mark", "layer", "facet", "hconcat", "vconcat", "concat", "repeat")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="vega_lite_spec needs a 'mark' (or layer/facet/concat/repeat)",
        )
    _reject_bad_legend_bind(spec)
    _reject_untyped_channels(spec)
    await _reject_uncompilable_spec(spec)


@router.get("", response_model=list[PlotMeta])
async def list_plots(
    user: User = Depends(get_current_user),
    store: PlotStore = Depends(get_plot_store),
) -> list[PlotMeta]:
    """Caller's charts, newest first. The SPA homepage lists these alongside
    saved searches. Owner-scoped - only the authenticated user's own."""
    rows = await store.list_plots(user.sub)
    return [
        PlotMeta(
            id=r["id"],
            sql=r["sql"],
            owner_sub=r["owner_sub"],
            created_at=r["created_at"],
            sql_explanation=r.get("sql_explanation") or "",
            owui_chat_id=r.get("owui_chat_id") or "",
        )
        for r in rows
    ]


async def _run_chart_query(
    sql: str,
    *,
    user_sub: str,
    op: str,
    zone: str,
    params: list | None = None,
    hint: str = "",
) -> list[str]:
    """Run it now so a broken query fails while the model can still fix it.
    `hint` is appended to that error. Probes with LIMIT 0: emptiness and
    truncation are reported by the view, which fetches the rows anyway."""
    probe_sql = f"SELECT s.* FROM ({sql}) s LIMIT 0"
    try:
        with metrics.time_trino(op):
            # safe: sql is LLM-authored, wrapped as subquery; OPA is the AuthZ boundary
            # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
            columns, _ = await trino_client.execute(
                probe_sql, user=user_sub, params=params, zone=zone
            )
    except Exception as exc:
        log.exception("trino plot query failed")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"trino query failed: {exc}{hint}",
        )
    return columns


async def _save_chart(
    store: PlotStore,
    *,
    sql: str,
    raw_spec: dict[str, Any],
    columns: list[str],
    user_sub: str,
    zone: str,
    sql_explanation: str | None,
    owui_chat_id: str | None,
    uploaded_ids: list[str] | None = None,
) -> PlotResponse:
    """Persist the already-cleaned spec, return the view URL."""
    spec = dict(raw_spec)
    spec["$schema"] = VEGA_LITE_SCHEMA

    plot_id = new_plot_id()
    await store.insert_plot(
        plot_id=plot_id,
        sql=sql,
        spec=spec,
        owner_sub=user_sub,
        zone=zone,
        sql_explanation=sql_explanation,
        owui_chat_id=owui_chat_id,
        uploaded_ids=uploaded_ids,
    )
    return PlotResponse(
        id=plot_id,
        view_url=f"{settings.external_url.rstrip('/')}/spa/plots/{plot_id}",
        columns=[c for c in columns if c not in _HEAVY_COLS],
    )


@router.post("", response_model=PlotResponse, status_code=status.HTTP_200_OK)
async def create_plot(
    body: PlotRequest,
    user: User = Depends(get_current_user),
    store: PlotStore = Depends(get_plot_store),
    chats: ChatZoneStore = Depends(get_chat_zone_store),
) -> PlotResponse:
    spec = _add_legend_toggle(_clean_spec(body.vega_lite_spec))
    await _validate_spec(spec)
    zone = await resolve_zone(chats, user, body.owui_chat_id, body.zone)
    sql = _wrap_sql(body.sql)
    columns = await _run_chart_query(sql, user_sub=user.sub, op="plot_query", zone=zone)
    _reject_unknown_fields(spec, columns)
    await pin_zone(chats, user, body.owui_chat_id, zone)
    return await _save_chart(
        store,
        sql=sql,
        raw_spec=spec,
        columns=columns,
        user_sub=user.sub,
        zone=zone,
        sql_explanation=body.sql_explanation,
        owui_chat_id=body.owui_chat_id,
    )


@router.post("/from-file", response_model=PlotResponse, status_code=status.HTTP_200_OK)
async def create_plot_from_file(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    sql: str = Form(...),
    vega_lite_spec: str = Form(...),
    sql_explanation: str | None = Form(default=None),
    id_column: str | None = Form(default=None),
    id_header: str | None = Form(default=None),
    owui_chat_id: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    store: PlotStore = Depends(get_plot_store),
    choices: UploadChoiceStore = Depends(get_upload_choice_store),
    chats: ChatZoneStore = Depends(get_chat_zone_store),
) -> PlotResponse:
    """Chart a cohort uploaded as a CSV of identifiers. Backs `scout_chart_sql`
    in file mode.

    `sql` must include `{{cohort}}` exactly once, and unlike
    `/api/searches/from-file` it is required: a chart has no default aggregate.
    The deduped ID list is stored with the chart, so later views re-run against
    the same cohort.
    """
    spec = _add_legend_toggle(_clean_spec(_parse_spec_form(vega_lite_spec)))
    await _validate_spec(spec)
    try:
        raw = await file.read()
    finally:
        await file.close()
    guard_upload_size(raw)
    sql = _wrap_sql(sql)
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
    cleaned = dedup_ids(parsed.ids, parsed.id_column)

    predicate = f"contains(?, {quote_ident(parsed.id_column)})"
    chart_sql = substitute_cohort(sql, predicate)
    columns = await _run_chart_query(
        chart_sql,
        user_sub=user.sub,
        op="plot_query_from_file",
        zone=zone,
        params=[cleaned],
        hint=f". Your SQL (before {{{{cohort}}}} substitution): {sql}",
    )
    _reject_unknown_fields(spec, columns)
    await pin_zone(chats, user, owui_chat_id, zone)
    saved = await _save_chart(
        store,
        sql=chart_sql,
        raw_spec=spec,
        columns=columns,
        user_sub=user.sub,
        zone=zone,
        sql_explanation=sql_explanation,
        owui_chat_id=owui_chat_id,
        uploaded_ids=cleaned,
    )
    background_tasks.add_task(save_choice, cleaned)
    return saved.model_copy(
        update={
            "id_column": parsed.id_column,
            "id_header": parsed.id_header,
            "column_inferred": parsed.column_inferred,
            "notes": parsed.notes,
        }
    )


@router.get("/{plot_id}", response_model=PlotDetail)
async def get_plot(
    plot_id: str,
    request: Request,
    progress_id: str | None = Query(default=None),
    owui_chat_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    store: PlotStore = Depends(get_plot_store),
    chats: ChatZoneStore = Depends(get_chat_zone_store),
) -> PlotDetail:
    """Spec, freshly-evaluated rows, and the SQL behind them, for the SPA's
    chart route and for a chat reading a chart back."""
    plot = await store.get_plot(plot_id, user.sub)
    if plot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="chart not found"
        )
    await resolve_zone(chats, user, owui_chat_id, plot["zone"])
    uploaded_ids = plot.get("uploaded_ids")
    cap = settings.max_cohort_rows
    # Fetch cap+1 so we can flag truncation without a separate COUNT.
    all_sql = f"SELECT s.* FROM ({plot['sql']}) s LIMIT {cap + 1}"
    found = await cache.lookup(
        "plot", user.sub, all_sql, uploaded_ids, item_id=plot_id, zone=plot["zone"]
    )
    if found.value is not None:
        cached = found.value
        return PlotDetail(
            id=plot["id"],
            spec=plot["spec"],
            truncated=cached["truncated"],
            rows=cache.unpack_rows(cached["columns"], cached["rows"]),
            sql=plot["sql"],
            sql_explanation=plot["sql_explanation"],
        )
    token = progress.valid_token(progress_id)
    progress_key = _progress_key(plot_id, user.sub, token) if token else None
    handle = trino_client.QueryHandle()
    try:
        with metrics.time_trino("plot_rows"):
            # safe: plot["sql"] is persisted validated SQL; ids bind via ?
            cols, rows = await trino_client.cancel_on_disconnect(
                request.receive,
                # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                trino_client.execute(
                    all_sql,
                    user=user.sub,
                    params=[uploaded_ids] if uploaded_ids else None,
                    progress_key=progress_key,
                    handle=handle,
                    zone=plot["zone"],
                ),
                handle,
            )
    except trino_client.ClientDisconnected:
        raise HTTPException(status_code=499, detail="client disconnected")
    except Exception as exc:
        log.exception("trino plot rows failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"could not re-run this chart's query: {exc}",
        )
    truncated = len(rows) > cap
    lean_rows = [
        {k: v for k, v in r.items() if k not in _HEAVY_COLS} for r in rows[:cap]
    ]
    metrics.RESULT_ROWS.labels(op="plot_rows").observe(len(lean_rows))
    lean_columns = [c for c in cols if c not in _HEAVY_COLS]
    cache.remember(
        found,
        {
            "columns": lean_columns,
            "rows": cache.pack_rows(lean_columns, lean_rows),
            "truncated": truncated,
        },
    )
    return PlotDetail(
        id=plot["id"],
        spec=plot["spec"],
        truncated=truncated,
        rows=lean_rows,
        sql=plot["sql"],
        sql_explanation=plot["sql_explanation"],
    )


@router.get("/{plot_id}/meta", response_model=PlotMeta)
async def get_plot_meta(
    plot_id: str,
    user: User = Depends(get_current_user),
    store: PlotStore = Depends(get_plot_store),
) -> PlotMeta:
    """Postgres-only metadata, so the SPA can render the chart's chrome and
    Explain panel without waiting on `GET /{plot_id}`'s Trino query."""
    plot = await store.get_plot(plot_id, user.sub)
    if plot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="chart not found"
        )
    return PlotMeta(
        id=plot["id"],
        sql=plot["sql"],
        owner_sub=plot["owner_sub"],
        created_at=plot["created_at"],
        sql_explanation=plot.get("sql_explanation") or "",
        owui_chat_id=plot.get("owui_chat_id") or "",
    )


@router.get("/{plot_id}/progress")
async def get_plot_progress(
    plot_id: str,
    progress_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Live Trino stats for the chart query started with the same
    `progress_id`, polled by the SPA's loading indicator. Empty when that
    query is not running."""
    token = progress.valid_token(progress_id)
    if token is None:
        return {}
    return progress.get(_progress_key(plot_id, user.sub, token)) or {}
