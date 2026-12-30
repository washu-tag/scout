"""Unit tests for scout_report_viewer_tool: the auth path (forwarding the
caller's OWUI token, and renewing it when it is missing or rejected),
chart rendering, and per-turn embed accumulation.

Run with:
    cd helm/open-webui-bootstrap
    PYTHONPATH=files/payloads uvx --with pytest-asyncio --with httpx pytest tests/test_scout_report_viewer_tool.py -v
"""

import asyncio
import base64
import importlib.util
import json
import re
import sys
import types
from pathlib import Path

import httpx
import pytest

_MODULE_PATH = (
    Path(__file__).resolve().parents[1] / "files/payloads/scout_report_viewer_tool.py"
)
_spec = importlib.util.spec_from_file_location("scout_report_viewer_tool", _MODULE_PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

Tools = _mod.Tools
ReportViewerServiceError = _mod.ReportViewerServiceError
SessionExpiredError = _mod.SessionExpiredError
_SESSION_EXPIRED_MESSAGE = _mod._SESSION_EXPIRED_MESSAGE
_SESSION_EXPIRED_PATTERN = re.escape(_SESSION_EXPIRED_MESSAGE)


def _tool_with_transport(handler, monkeypatch):
    real_client = httpx.AsyncClient

    def _client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(_mod.httpx, "AsyncClient", _client)
    return Tools()


def _stub_owui_sessions(monkeypatch, tokens):
    """Stand in for OWUI's own token resolution, which `_Auth` imports at
    call time. Each entry in `tokens` answers one lookup."""
    pending = list(tokens)

    async def get_system_oauth_token(request, user):
        return pending.pop(0) if pending else None

    middleware = types.ModuleType("open_webui.utils.middleware")
    middleware.get_system_oauth_token = get_system_oauth_token
    for name, module in (
        ("open_webui", types.ModuleType("open_webui")),
        ("open_webui.utils", types.ModuleType("open_webui.utils")),
        ("open_webui.utils.middleware", middleware),
    ):
        monkeypatch.setitem(sys.modules, name, module)


class _Caller:
    """Records the events a tool sends to the browser."""

    def __init__(self, confirm=True):
        self.events = []
        self._confirm = confirm

    async def __call__(self, event):
        self.events.append(event)
        return self._confirm if event.get("type") == "confirmation" else True

    def types(self):
        return [e.get("type") for e in self.events]

    def code(self):
        return "".join(e.get("data", {}).get("code", "") for e in self.events)


def _auth(monkeypatch, *, oauth=None, tokens=(), caller=None):
    _stub_owui_sessions(monkeypatch, tokens)
    return _mod._Auth(oauth, caller, object(), {"id": "user-1"})


async def _drain_prompts():
    """Let the fire-and-forget sign-in prompt run to completion."""
    await asyncio.gather(*list(_mod._PENDING_PROMPTS))
    await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def _no_pending_prompts():
    _mod._PENDING_PROMPTS.clear()


@pytest.mark.parametrize(
    "oauth,expected",
    [("tok123", "Bearer tok123"), ({"access_token": "tok456"}, "Bearer tok456")],
)
@pytest.mark.asyncio
async def test_post_forwards_the_callers_token(oauth, expected, monkeypatch):
    seen = {}

    def handler(request):
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(monkeypatch, oauth=oauth)
    result = await tool._request(
        "POST", "/api/searches", auth, json={"sql": "SELECT 1"}
    )
    assert result == {"ok": True}
    assert seen["authorization"] == expected


@pytest.mark.parametrize(
    "oauth,expected",
    [("tok123", "Bearer tok123"), ({"access_token": "tok456"}, "Bearer tok456")],
)
@pytest.mark.asyncio
async def test_get_forwards_the_callers_token(oauth, expected, monkeypatch):
    seen = {}

    def handler(request):
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(monkeypatch, oauth=oauth)
    result = await tool._request("GET", "/api/plots/abc123", auth)
    assert result == {"ok": True}
    assert seen["authorization"] == expected


def _jwt(claims):
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part(claims)}.sig"


@pytest.mark.parametrize(
    "token,expected",
    [
        (_jwt({"preferred_username": "alice"}), "alice"),
        (_jwt({"sub": "123"}), None),
        ("not-a-jwt", None),
        ("a.!!!.c", None),
    ],
)
@pytest.mark.asyncio
async def test_requests_carry_the_callers_username_for_dev_routing(
    token, expected, monkeypatch
):
    seen = {}

    def handler(request):
        seen["authorization"] = request.headers.get("authorization")
        seen["username"] = request.headers.get("x-auth-request-preferred-username")
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(monkeypatch, oauth=token)
    assert await tool._request("GET", "/api/plots/abc123", auth) == {"ok": True}
    assert seen["authorization"] == f"Bearer {token}"
    assert seen["username"] == expected


@pytest.mark.asyncio
async def test_token_that_expired_mid_turn_is_refreshed_without_the_browser(
    monkeypatch,
):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        if len(seen) == 1:
            return httpx.Response(401, json={"detail": "bearer token invalid"})
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    caller = _Caller()
    auth = _auth(
        monkeypatch,
        oauth="expired",
        tokens=[{"access_token": "refreshed"}],
        caller=caller,
    )

    assert await tool._request("GET", "/api/plots/abc123", auth) == {"ok": True}
    assert seen == ["Bearer expired", "Bearer refreshed"]
    assert caller.events == []


@pytest.mark.parametrize("oauth", [None, {"access_token": ""}])
@pytest.mark.asyncio
async def test_missing_token_renews_in_the_browser_then_retries(oauth, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    caller = _Caller()
    auth = _auth(
        monkeypatch,
        oauth=oauth,
        tokens=[None, {"access_token": "renewed"}],
        caller=caller,
    )

    assert await tool._request(
        "POST", "/api/searches", auth, json={"sql": "SELECT 1"}
    ) == {"ok": True}
    assert seen == ["Bearer renewed"]
    assert caller.types() == ["execute"]
    assert "/oauth/oidc/login" in caller.code()


@pytest.mark.asyncio
async def test_rejected_token_is_retried_with_a_renewed_one(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        if len(seen) == 1:
            return httpx.Response(401, json={"detail": "bearer token invalid"})
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(
        monkeypatch,
        oauth="stale",
        tokens=[None, {"access_token": "renewed"}],
        caller=_Caller(),
    )

    assert await tool._request(
        "POST", "/api/searches", auth, json={"sql": "SELECT 1"}
    ) == {"ok": True}
    assert seen == ["Bearer stale", "Bearer renewed"]


@pytest.mark.asyncio
async def test_session_renewed_by_an_earlier_call_skips_the_browser(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    caller = _Caller()
    auth = _auth(
        monkeypatch, oauth=None, tokens=[{"access_token": "renewed"}], caller=caller
    )

    await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    assert seen == ["Bearer renewed"]
    assert caller.events == []


@pytest.mark.asyncio
async def test_unrenewable_session_raises_and_offers_a_sign_in(monkeypatch):
    called = False

    def handler(request):
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    tool = _tool_with_transport(handler, monkeypatch)
    caller = _Caller(confirm=True)
    auth = _auth(monkeypatch, oauth=None, tokens=[None, None], caller=caller)

    with pytest.raises(SessionExpiredError, match=_SESSION_EXPIRED_PATTERN):
        await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    assert not called
    await _drain_prompts()
    assert caller.types() == ["execute", "confirmation", "execute"]
    assert "window.location.assign" in caller.code()
    prompt = next(e for e in caller.events if e["type"] == "confirmation")["data"]
    assert prompt["title"] == "Session ended"
    assert _SESSION_EXPIRED_MESSAGE.startswith("Your sign-in expired ")


@pytest.mark.asyncio
async def test_declining_the_sign_in_prompt_does_not_navigate(monkeypatch):
    tool = _tool_with_transport(lambda r: httpx.Response(200, json={}), monkeypatch)
    caller = _Caller(confirm=False)
    auth = _auth(monkeypatch, oauth=None, tokens=[None, None], caller=caller)

    with pytest.raises(SessionExpiredError):
        await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    await _drain_prompts()
    assert caller.types() == ["execute", "confirmation"]
    assert "window.location.assign" not in caller.code()


@pytest.mark.asyncio
async def test_an_event_call_error_is_not_consent(monkeypatch):
    tool = _tool_with_transport(lambda r: httpx.Response(200, json={}), monkeypatch)
    caller = _Caller(confirm={"error": "Event call timed out."})
    auth = _auth(monkeypatch, oauth=None, tokens=[None, None], caller=caller)

    with pytest.raises(SessionExpiredError):
        await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    await _drain_prompts()
    assert "window.location.assign" not in caller.code()


@pytest.mark.asyncio
async def test_each_failing_call_offers_its_own_sign_in(monkeypatch):
    """OWUI keeps one handler for its dialog, so a later call's renewal frame
    takes it over; that call's own prompt has to follow for Confirm to work."""
    tool = _tool_with_transport(lambda r: httpx.Response(200, json={}), monkeypatch)
    caller = _Caller(confirm=False)
    for _ in range(2):
        auth = _auth(monkeypatch, oauth=None, tokens=[None, None], caller=caller)
        with pytest.raises(SessionExpiredError):
            await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    await _drain_prompts()
    assert caller.types().count("confirmation") == 2
    assert not _mod._PENDING_PROMPTS


@pytest.mark.asyncio
async def test_unanswered_event_call_logs_without_a_traceback(monkeypatch, caplog):
    async def never_answers(event):
        await asyncio.sleep(1)

    auth = _auth(monkeypatch, caller=never_answers)
    with caplog.at_level("INFO"):
        assert await auth._call({"type": "confirmation"}, timeout=0.01) is None
    [record] = [r for r in caplog.records if "timed out" in r.getMessage()]
    assert record.levelname == "INFO"
    assert record.exc_info is None


def test_renewal_frame_gets_its_src_before_it_is_attached():
    js = _mod._RENEW_SESSION_JS
    assert js.index("frame.src") < js.index("appendChild")


@pytest.mark.asyncio
async def test_the_same_token_back_is_not_a_renewal(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(401, json={"detail": "bearer token invalid"})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(
        monkeypatch,
        oauth="stale",
        tokens=[{"access_token": "stale"}, {"access_token": "stale"}],
        caller=_Caller(),
    )

    with pytest.raises(SessionExpiredError, match=_SESSION_EXPIRED_PATTERN):
        await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    await _drain_prompts()
    assert seen == ["Bearer stale"]


@pytest.mark.asyncio
async def test_renewal_is_attempted_once_per_call(monkeypatch):
    auth = _auth(monkeypatch, oauth=None, tokens=[None, None], caller=_Caller())
    assert await auth.renew() is None
    assert await auth.renew() is None


@pytest.mark.asyncio
async def test_no_browser_channel_still_fails_cleanly(monkeypatch):
    called = False

    def handler(request):
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(monkeypatch, oauth=None, tokens=[None, None], caller=None)

    with pytest.raises(SessionExpiredError, match=_SESSION_EXPIRED_PATTERN):
        await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    assert not called


@pytest.mark.asyncio
async def test_multipart_renews_on_a_missing_token(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"ok": True})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(
        monkeypatch,
        oauth=None,
        tokens=[None, {"access_token": "renewed"}],
        caller=_Caller(),
    )

    result = await tool._request(
        "POST",
        "/api/reports/import",
        auth,
        files={"file": ("x.csv", b"a,b")},
        data={},
    )
    assert result == {"ok": True}
    assert seen == ["Bearer renewed"]


@pytest.mark.asyncio
async def test_non_401_errors_are_not_treated_as_expiry(monkeypatch):
    caller = _Caller()

    def handler(request):
        return httpx.Response(500, json={"detail": "trino unavailable"})

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(monkeypatch, oauth="valid-token", caller=caller)

    with pytest.raises(ReportViewerServiceError, match="trino unavailable"):
        await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})
    assert caller.events == []


@pytest.mark.asyncio
async def test_unreachable_service_is_not_treated_as_expiry(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("refused")

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(monkeypatch, oauth="valid-token", caller=_Caller())

    with pytest.raises(ReportViewerServiceError, match="temporarily unavailable"):
        await tool._request("POST", "/api/searches", auth, json={"sql": "SELECT 1"})


@pytest.mark.asyncio
async def test_timeout_is_not_retried_or_treated_as_expiry(monkeypatch):
    calls = []
    caller = _Caller()

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("slow")

    tool = _tool_with_transport(handler, monkeypatch)
    auth = _auth(monkeypatch, oauth="valid-token", caller=caller)

    with pytest.raises(_mod.ServiceTimeoutError):
        await tool._request("POST", "/api/plots", auth, json={"sql": "SELECT 1"})
    assert len(calls) == 1
    assert caller.events == []


def test_render_chart_data_includes_sql_explanation_and_rows():
    plot = {
        "sql": "SELECT modality, COUNT(*) AS n FROM reports_latest GROUP BY 1",
        "sql_explanation": "Report counts by modality.",
        "rows": [{"modality": "CT", "n": 3}, {"modality": "MRI", "n": 1}],
    }
    text = Tools._render_chart_data(plot)
    assert "Report counts by modality." in text
    assert "SELECT modality, COUNT(*)" in text
    assert "| modality | n |" in text
    assert "CT" in text and "MRI" in text
    assert "do not call" in text.lower()
    assert "Reply with your analysis" in text
    assert "Showing" not in text


def test_render_chart_data_handles_no_rows():
    plot = {"sql": "SELECT 1", "sql_explanation": "", "rows": []}
    text = Tools._render_chart_data(plot)
    assert "no rows" in text.lower()


def test_error_text_omits_prefix_for_session_expired():
    exc = SessionExpiredError(_SESSION_EXPIRED_MESSAGE)
    assert Tools._error_text(exc, "Failed") == _SESSION_EXPIRED_MESSAGE


def test_error_text_keeps_prefix_for_other_errors():
    exc = ReportViewerServiceError("report-viewer is temporarily unavailable")
    assert (
        Tools._error_text(exc, "Failed")
        == "Failed: report-viewer is temporarily unavailable"
    )


# --- per-turn embed accumulation ---------------------------------------------


@pytest.fixture(autouse=True)
def _clear_turn_embeds():
    _mod._TURN_EMBEDS.clear()
    yield
    _mod._TURN_EMBEDS.clear()


class _Emitter:
    """Records every event. `first_embed_delay` stalls the first embeds send
    so that a second one landing first is observable."""

    def __init__(self, first_embed_delay=0.0):
        self.events = []
        self._first_embed_delay = first_embed_delay
        self._embeds_seen = 0

    async def __call__(self, event):
        if event["type"] == "embeds":
            self._embeds_seen += 1
            if self._embeds_seen == 1 and self._first_embed_delay:
                await asyncio.sleep(self._first_embed_delay)
        self.events.append(event)

    @property
    def last_embeds(self):
        embeds = [e for e in self.events if e["type"] == "embeds"]
        return embeds[-1]["data"]["embeds"] if embeds else []


def _routing_handler():
    """Answers /api/searches and /api/plots with ids derived from a counter,
    so each call yields a distinguishable view_url."""
    counts = {"searches": 0, "plots": 0}

    def handler(request):
        if request.url.path.startswith("/api/plots"):
            counts["plots"] += 1
            n = counts["plots"]
            return httpx.Response(
                200,
                json={
                    "id": f"pl_{n}",
                    "view_url": f"https://rv/spa/plots/pl_{n}",
                    "columns": ["modality", "n"],
                },
            )
        counts["searches"] += 1
        n = counts["searches"]
        return httpx.Response(
            200,
            json={
                "id": f"ds_{n}",
                "view_url": f"https://rv/spa/searches/ds_{n}",
                "columns": ["primary_report_identifier"],
                "sample": [{"primary_report_identifier": "s3://bucket/1"}],
            },
        )

    return handler


async def _chart(tool, emitter, message_id="m1"):
    return await tool.scout_chart_sql(
        sql="SELECT modality, count(*) n FROM reports_latest GROUP BY modality",
        vega_lite_spec='{"mark": "bar"}',
        __event_emitter__=emitter,
        __oauth_token__="tok",
        __metadata__={"chat_id": "c1"},
        __message_id__=message_id,
    )


@pytest.mark.parametrize("spec", ['{"mark": "bar"}', {"mark": "bar"}])
@pytest.mark.asyncio
async def test_chart_posts_spec_as_object(spec, monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"id": "pl_1", "view_url": "https://rv/spa/plots/pl_1"}
        )

    tool = _tool_with_transport(handler, monkeypatch)
    await tool.scout_chart_sql(
        sql="SELECT 1 AS n", vega_lite_spec=spec, __oauth_token__="tok"
    )
    assert seen["body"]["vega_lite_spec"] == {"mark": "bar"}


@pytest.mark.parametrize(
    "spec,error",
    [
        ('{mark: "bar"}', "not valid JSON"),
        ('{"encoding": {"x": {"type": "quantitative}}}', "not valid JSON"),
        ('["bar"]', "must be a JSON object"),
    ],
)
@pytest.mark.asyncio
async def test_chart_bad_spec_returns_retryable_error(spec, error, monkeypatch):
    called = False

    def handler(request):
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    tool = _tool_with_transport(handler, monkeypatch)
    result = await tool.scout_chart_sql(
        sql="SELECT 1 AS n", vega_lite_spec=spec, __oauth_token__="tok"
    )
    assert error in result
    assert "call scout_chart_sql again" in result
    assert not called


async def _cohort(tool, emitter, message_id="m1"):
    return await tool.scout_find_reports(
        sql="SELECT primary_report_identifier, accession_number FROM reports_latest",
        __event_emitter__=emitter,
        __oauth_token__="tok",
        __metadata__={"chat_id": "c1"},
        __message_id__=message_id,
    )


@pytest.mark.asyncio
async def test_chart_then_cohort_in_one_turn_renders_both(monkeypatch):
    tool = _tool_with_transport(_routing_handler(), monkeypatch)
    emitter = _Emitter()
    await _chart(tool, emitter)
    await _cohort(tool, emitter)
    assert emitter.last_embeds == [
        "https://rv/spa/plots/pl_1",
        "https://rv/spa/searches/ds_1",
    ]


@pytest.mark.asyncio
async def test_second_cohort_in_one_turn_replaces_the_first(monkeypatch):
    tool = _tool_with_transport(_routing_handler(), monkeypatch)
    emitter = _Emitter()
    await _cohort(tool, emitter)
    await _cohort(tool, emitter)
    assert emitter.last_embeds == ["https://rv/spa/searches/ds_2"]


@pytest.mark.asyncio
async def test_superseded_cohort_keeps_charts_and_moves_last(monkeypatch):
    tool = _tool_with_transport(_routing_handler(), monkeypatch)
    emitter = _Emitter()
    await _chart(tool, emitter)
    await _cohort(tool, emitter)
    await _chart(tool, emitter)
    await _cohort(tool, emitter)
    assert emitter.last_embeds == [
        "https://rv/spa/plots/pl_1",
        "https://rv/spa/plots/pl_2",
        "https://rv/spa/searches/ds_2",
    ]


@pytest.mark.asyncio
async def test_charts_capped_per_turn_and_cohort_survives(monkeypatch):
    tool = _tool_with_transport(_routing_handler(), monkeypatch)
    emitter = _Emitter()
    for _ in range(_mod._MAX_CHARTS_PER_TURN + 1):
        await _chart(tool, emitter)
    await _cohort(tool, emitter)
    embeds = emitter.last_embeds
    assert len(embeds) == _mod._MAX_CHARTS_PER_TURN + 1
    assert "https://rv/spa/plots/pl_1" not in embeds
    assert embeds[-1] == "https://rv/spa/searches/ds_1"


@pytest.mark.asyncio
async def test_next_turn_does_not_inherit_previous_embeds(monkeypatch):
    tool = _tool_with_transport(_routing_handler(), monkeypatch)
    emitter = _Emitter()
    await _chart(tool, emitter, message_id="m1")
    await _cohort(tool, emitter, message_id="m2")
    assert emitter.last_embeds == ["https://rv/spa/searches/ds_1"]


@pytest.mark.asyncio
async def test_without_message_id_emits_single_embed_and_stores_nothing(monkeypatch):
    tool = _tool_with_transport(_routing_handler(), monkeypatch)
    emitter = _Emitter()
    await _chart(tool, emitter, message_id=None)
    await _cohort(tool, emitter, message_id=None)
    assert emitter.last_embeds == ["https://rv/spa/searches/ds_1"]
    assert _mod._TURN_EMBEDS == {}


@pytest.mark.asyncio
async def test_parallel_tool_calls_do_not_emit_out_of_order(monkeypatch):
    tool = _tool_with_transport(_routing_handler(), monkeypatch)
    emitter = _Emitter(first_embed_delay=0.05)
    await asyncio.gather(_chart(tool, emitter), _cohort(tool, emitter))
    assert sorted(emitter.last_embeds) == [
        "https://rv/spa/plots/pl_1",
        "https://rv/spa/searches/ds_1",
    ]


def test_cohort_source_for_an_inferred_column_says_not_to_repeat_it():
    text = Tools._cohort_source(
        {
            "id_column": "epic_mrn",
            "id_header": "Medical Record Number",
            "column_inferred": True,
            "notes": ["Read epic_mrn from the column 'X' and ignored ['Y']."],
        }
    )
    assert '"Medical Record Number"' in text
    assert "tell the user" in text
    assert "ignored ['Y']" in text
    assert "Leave id_column and id_header unset" in text
    assert 'id_column="' not in text


def test_cohort_source_for_a_chosen_column_says_what_to_pass_next():
    text = Tools._cohort_source(
        {
            "id_column": "epic_mrn",
            "id_header": "Patient Key",
            "column_inferred": False,
        }
    )
    assert "tell the user" not in text
    assert 'Pass id_column="epic_mrn" and id_header="Patient Key"' in text


def test_cohort_source_escapes_quotes_in_the_header():
    text = Tools._cohort_source(
        {
            "id_column": "epic_mrn",
            "id_header": 'Patient "Key"',
            "column_inferred": False,
        }
    )
    assert 'id_header="Patient \\"Key\\""' in text


def test_cohort_source_without_a_header_name_says_the_only_column():
    text = Tools._cohort_source({"id_column": "accession_number", "id_header": None})
    assert "the file's only column" in text
    assert "id_header" not in text


def test_cohort_source_is_empty_outside_file_mode():
    assert Tools._cohort_source({"columns": ["n"], "rows": []}) == ""


def test_from_file_summary_states_matched_of_total_ids():
    text = Tools._render_from_file_summary(
        {
            "id": "ds_1",
            "count": 15,
            "unmatched": ["ZZ1", "ZZ2"],
            "unmatched_count": 10,
            "id_count": 25,
            "matched_id_count": 15,
        },
        "cohort.csv",
    )
    assert "Imported 15 reports" in text
    assert "15 of the file's 25 unique IDs matched a report; 10 matched none." in text
    assert "ZZ1" not in text
    assert "weren't found" not in text


def test_from_file_summary_with_custom_sql_says_how_many_ids_are_in_scout():
    text = Tools._render_from_file_summary(
        {
            "id": "ds_1",
            "count": 12,
            "unmatched_count": 1,
            "unmatched": ["ZZ1"],
            "id_count": 4,
            "matched_id_count": 3,
        },
        "cohort.csv",
        custom_sql=True,
    )
    assert "3 of the file's 4 unique IDs are in Scout; 1 aren't." in text
    assert "matched a report" not in text
    assert "ZZ1" not in text


def test_from_file_summary_with_custom_sql_on_an_older_backend_gives_the_id_total():
    text = Tools._render_from_file_summary(
        {"id": "ds_1", "count": 12, "unmatched_count": 0, "id_count": 4},
        "cohort.csv",
        custom_sql=True,
    )
    assert "The file holds 4 unique IDs" in text
    assert "matched a report" not in text


def test_no_reports_with_ids_in_scout_points_at_the_table_or_conditions():
    text = Tools._render_no_reports(
        {
            "count": 0,
            "id_count": 20,
            "matched_id_count": 20,
            "id_column": "epic_mrn",
            "id_header": "Identifier",
            "column_inferred": False,
        }
    )
    assert "20 of the file's 20 unique IDs are in Scout's reports as epic_mrn" in text
    assert "the column is likely right" in text
    assert "epic view" in text
    assert "different ID column" not in text
    assert "id_column=" in text


def test_no_reports_with_no_ids_in_scout_suggests_another_column():
    text = Tools._render_no_reports(
        {"count": 0, "id_count": 20, "matched_id_count": 0, "id_column": "epic_mrn"}
    )
    assert "none of the file's 20 unique IDs are in Scout as epic_mrn" in text
    assert "Try a different ID column." in text


def test_no_reports_on_an_older_backend_keeps_the_old_wording():
    text = Tools._render_no_reports({"count": 0})
    assert text == "None of the IDs in your list matched. Try a different ID column."


def test_from_file_summary_without_id_counts_gives_only_the_unmatched_count():
    text = Tools._render_from_file_summary(
        {"id": "ds_1", "count": 15, "unmatched": ["ZZ1"], "unmatched_count": 1},
        "cohort.csv",
    )
    assert "unique IDs" not in text
    assert "1 ID wasn't found." in text
    assert "ZZ1" not in text


@pytest.mark.asyncio
async def test_file_mode_query_forwards_the_column_choice(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = request.content.decode()
        return httpx.Response(
            200,
            json={
                "columns": ["n"],
                "rows": [{"n": 3}],
                "id_column": "epic_mrn",
                "id_header": "Patient ID",
            },
        )

    tool = _tool_with_transport(handler, monkeypatch)

    async def fake_fetch(file_id):
        return b"Patient ID\nP1\n", "cohort.csv"

    monkeypatch.setattr(tool, "_fetch_owui_file", fake_fetch)
    out = await tool.scout_query_sql(
        sql="SELECT count(*) n FROM reports_latest WHERE {{cohort}}",
        file_id="f1",
        id_column="epic_mrn",
        id_header="Patient ID",
        __oauth_token__="tok",
        __metadata__={"chat_id": "chat-9"},
    )
    assert 'name="id_header"' in seen["body"]
    assert "Patient ID" in seen["body"]
    assert 'name="owui_chat_id"' in seen["body"]
    assert "chat-9" in seen["body"]
    assert 'the CSV column "Patient ID"' in out
    assert "| 3 |" in out


def _patient_rows(n):
    return [{"epic_mrn": f"M{i:07d}", "exams": 3} for i in range(n)]


def test_small_query_result_is_the_whole_table():
    out = Tools._format_aggregate(
        {"columns": ["epic_mrn", "exams"], "rows": _patient_rows(3)}
    )
    assert out.count("\n| M") == 3
    assert "Showing" not in out


def test_a_thousand_narrow_rows_fit_whole():
    out = Tools._format_aggregate(
        {"columns": ["epic_mrn", "exams"], "rows": _patient_rows(1000)}
    )
    assert out.count("\n| M") == 1000
    assert "Showing" not in out


def test_long_query_result_is_cut_at_the_character_budget_with_the_total():
    out = Tools._format_aggregate(
        {"columns": ["epic_mrn", "exams"], "rows": _patient_rows(5000)}
    )
    assert len(out) < _mod._TABLE_MAX_CHARS + 500
    shown = out.count("\n| M")
    assert 0 < shown < 5000
    assert out.startswith(f"Showing {shown} of 5000 rows. They're in the query's order")


def test_rows_the_service_cut_are_reported_as_more():
    out = Tools._format_aggregate(
        {
            "columns": ["epic_mrn", "exams"],
            "rows": _patient_rows(1000),
            "truncated": True,
        }
    )
    assert out.count("\n| M") == 1000
    assert "Showing 1000 of more than 1000 rows." in out
    assert "count(*) OVER ()" in out


def test_wide_query_result_is_cut_at_the_character_budget():
    rows = [{"text": "x" * 1000} for _ in range(150)]
    out = Tools._format_aggregate({"columns": ["text"], "rows": rows})
    assert len(out) < _mod._TABLE_MAX_CHARS + 500
    shown = out.count("\n| x")
    assert 0 < shown < 150
    assert f"Showing {shown} of 150 rows." in out


@pytest.mark.asyncio
async def test_query_sql_returns_the_cut_table(monkeypatch):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "columns": ["epic_mrn", "exams"],
                "rows": _patient_rows(1000),
                "truncated": True,
            },
        )

    tool = _tool_with_transport(handler, monkeypatch)
    out = await tool.scout_query_sql(
        sql="SELECT epic_mrn, count(*) exams FROM reports_latest GROUP BY 1",
        __oauth_token__="tok",
    )
    assert out.count("\n| M") == 1000
    assert "of more than 1000 rows" in out


def _daily_rows(n):
    return [{"day": f"D{i:05d}", "modality": "CT", "n": 12} for i in range(n)]


def test_chart_data_is_cut_at_the_character_budget():
    plot = {"sql": "SELECT 1", "sql_explanation": "", "rows": _daily_rows(50_000)}
    text = Tools._render_chart_data(plot)
    assert len(text) < _mod._TABLE_MAX_CHARS + 1000
    shown = text.count("\n| D")
    assert 0 < shown < 50_000
    assert f"Showing {shown} of 50000 rows. They're in no particular order." in text
    assert "only part of the data" in text
    assert "scout_query_sql aggregates over the chart's SQL" in text
    assert "Reply with your analysis" not in text
    assert "do not call" in text.lower()


def test_chart_data_says_when_the_service_cut_it():
    plot = {"sql": "SELECT 1", "rows": _daily_rows(3), "truncated": True}
    text = Tools._render_chart_data(plot)
    assert text.count("\n| D") == 3
    assert "Showing 3 of more than 3 rows" in text
    assert "only part of the data" in text


def _report_rows(n, text_len, fields=0):
    return [
        {
            "primary_report_identifier": f"R{i}",
            "report_text": "y" * text_len,
            **{f"field_{f}": f"value {f}" for f in range(fields)},
        }
        for i in range(n)
    ]


def test_reports_that_fit_are_returned_as_is():
    result = {"columns": ["report_text"], "rows": _report_rows(3, 100)}
    assert _mod._fit_reports(result) == json.dumps(result, default=str, indent=2)


def test_one_oversized_report_is_still_returned():
    result = {"columns": ["report_text"], "rows": _report_rows(1, 200_000)}
    assert "Showing" not in _mod._fit_reports(result)


@pytest.mark.asyncio
async def test_get_reports_is_cut_at_the_character_budget(monkeypatch):
    rows = _report_rows(60, 5000, fields=55)

    def handler(request):
        return httpx.Response(
            200,
            json={
                "columns": list(rows[0].keys()),
                "rows": rows,
                "highlights": [[] for _ in rows],
            },
        )

    tool = _tool_with_transport(handler, monkeypatch)
    out = await tool.scout_get_reports(
        ids=["M1"], id_column="epic_mrn", __oauth_token__="tok"
    )
    body, note = out.rsplit("\n\n", 1)
    parsed = json.loads(body)
    kept = len(parsed["rows"])
    assert 0 < kept < 60
    assert len(parsed["highlights"]) == kept
    assert len(body) <= _mod._REPORTS_MAX_CHARS
    assert note.startswith(f"Showing {kept} of 60 reports. The other")
    rest = [r["primary_report_identifier"] for r in rows[kept:]]
    assert (
        f"The other {60 - kept}, by primary_report_identifier: {json.dumps(rest)}"
        in note
    )
    assert f"Read them {kept} at a time" in note


def test_the_suggested_batch_of_reports_comes_back_whole():
    small = _report_rows(30, 2000, fields=55)
    large = [dict(r, report_text="z" * 9000) for r in _report_rows(30, 0, fields=55)]
    for i, r in enumerate(large):
        r["primary_report_identifier"] = f"L{i}"
    out = _mod._fit_reports({"columns": [], "rows": small + large})
    body, note = out.rsplit("\n\n", 1)
    kept = len(json.loads(body)["rows"])
    batch = int(note.split("Read them ", 1)[1].split(" ", 1)[0])
    assert 0 < batch < kept
    rest = (small + large)[kept:]
    for start in range(0, len(rest), batch):
        follow_up = _mod._fit_reports(
            {"columns": [], "rows": rest[start : start + batch]}
        )
        assert "Showing" not in follow_up


def test_a_long_remainder_lists_only_the_first_ids():
    rows = _report_rows(400, 5000, fields=55)
    out = _mod._fit_reports({"columns": [], "rows": rows})
    body, note = out.rsplit("\n\n", 1)
    kept = len(json.loads(body)["rows"])
    listed = json.loads(note.split(": ", 1)[1].split("]", 1)[0] + "]")
    assert f"The other {400 - kept}, first {_mod._REPORTS_MAX_LISTED} listed" in note
    assert (
        listed
        == [r["primary_report_identifier"] for r in rows[kept:]][
            : _mod._REPORTS_MAX_LISTED
        ]
    )


def _deferred_handler(sample_response, log):
    """Answers a deferred search: POST saves it with the sample pending, and
    GET .../sample answers with `sample_response`."""

    def handler(request):
        log.append((request.method, request.url.path))
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["defer_sample"] is True
            return httpx.Response(
                201,
                json={
                    "id": "ds_1",
                    "view_url": "https://rv/spa/searches/ds_1",
                    "columns": ["primary_report_identifier"],
                    "sample": [],
                    "evidence": [],
                    "sample_pending": True,
                },
            )
        if isinstance(sample_response, Exception):
            raise sample_response
        return sample_response

    return handler


class _OrderedEmitter(_Emitter):
    def __init__(self, log):
        super().__init__()
        self._log = log

    async def __call__(self, event):
        if event["type"] == "embeds":
            self._log.append(("embed",))
        await super().__call__(event)


@pytest.mark.asyncio
async def test_a_deferred_search_shows_the_viewer_before_its_sample(monkeypatch):
    log = []
    sample = httpx.Response(
        200,
        json={
            "id": "ds_1",
            "id_column": "primary_report_identifier",
            "columns": ["primary_report_identifier"],
            "sample": [{"primary_report_identifier": "s3://bucket/1"}],
            "evidence": [],
        },
    )
    tool = _tool_with_transport(_deferred_handler(sample, log), monkeypatch)

    result = await _cohort(tool, _OrderedEmitter(log))

    assert log == [
        ("POST", "/api/searches"),
        ("embed",),
        ("GET", "/api/searches/ds_1/sample"),
    ]
    assert "s3://bucket/1" in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response,expected",
    [
        (httpx.Response(409, json={"detail": "cancelled"}), "cancelled this search"),
        (
            httpx.Response(
                400,
                json={"detail": "trino query failed: unmatched close parenthesis"},
            ),
            "unmatched close parenthesis\n\nFix the SQL and call scout_find_reports again.",
        ),
        (httpx.ReadTimeout("slow"), "still running"),
        (
            httpx.Response(200, json={"id": "ds_1", "columns": [], "sample": []}),
            "No reports matched",
        ),
    ],
)
async def test_a_deferred_search_keeps_its_viewer_when_the_sample_does_not_come(
    monkeypatch, response, expected
):
    log = []
    tool = _tool_with_transport(_deferred_handler(response, log), monkeypatch)
    emitter = _Emitter()

    result = await _cohort(tool, emitter)

    assert expected in result
    assert emitter.last_embeds == ["https://rv/spa/searches/ds_1"]


# --- zones ---------------------------------------------------------------------

_OTHER_ZONE = (
    "This conversation works with clinical data. Start a new conversation to "
    "work with research data."
)


def _recording_handler(seen, response):
    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return response

    return handler


@pytest.mark.asyncio
async def test_query_sends_the_zone_and_the_chat(monkeypatch):
    seen = {}
    ok = httpx.Response(200, json={"columns": ["n"], "rows": [{"n": 3}]})
    tool = _tool_with_transport(_recording_handler(seen, ok), monkeypatch)
    out = await tool.scout_query_sql(
        sql="SELECT count(*) n FROM research.studies",
        zone="research",
        __oauth_token__="tok",
        __metadata__={"chat_id": "chat-9"},
    )
    assert seen["body"] == {
        "sql": "SELECT count(*) n FROM research.studies",
        "zone": "research",
        "owui_chat_id": "chat-9",
    }
    assert "| 3 |" in out


@pytest.mark.asyncio
async def test_query_without_a_zone_leaves_the_default_to_the_service(monkeypatch):
    seen = {}
    ok = httpx.Response(200, json={"columns": ["n"], "rows": [{"n": 3}]})
    tool = _tool_with_transport(_recording_handler(seen, ok), monkeypatch)
    await tool.scout_query_sql(sql="SELECT 1 AS n", __oauth_token__="tok")
    assert seen["body"] == {"sql": "SELECT 1 AS n"}


@pytest.mark.asyncio
async def test_chart_sends_the_zone(monkeypatch):
    seen = {}
    ok = httpx.Response(
        200, json={"id": "pl_1", "view_url": "https://rv/spa/plots/pl_1"}
    )
    tool = _tool_with_transport(_recording_handler(seen, ok), monkeypatch)
    await tool.scout_chart_sql(
        sql="SELECT modality, count(*) n FROM research.series GROUP BY 1",
        vega_lite_spec='{"mark": "bar"}',
        zone="research",
        __oauth_token__="tok",
        __metadata__={"chat_id": "chat-9"},
    )
    assert seen["body"]["zone"] == "research"
    assert seen["body"]["owui_chat_id"] == "chat-9"


@pytest.mark.asyncio
async def test_get_reports_sends_the_chat(monkeypatch):
    seen = {}
    ok = httpx.Response(200, json={"columns": [], "rows": []})
    tool = _tool_with_transport(_recording_handler(seen, ok), monkeypatch)
    await tool.scout_get_reports(
        ids=["A1"], __oauth_token__="tok", __metadata__={"chat_id": "chat-9"}
    )
    assert seen["path"] == "/api/reports/read"
    assert seen["body"]["owui_chat_id"] == "chat-9"


@pytest.mark.asyncio
async def test_a_chat_in_the_other_zone_gets_the_services_message(monkeypatch):
    refused = httpx.Response(409, json={"detail": _OTHER_ZONE})
    tool = _tool_with_transport(_recording_handler({}, refused), monkeypatch)
    emitter = _Emitter()
    args = {
        "zone": "research",
        "__event_emitter__": emitter,
        "__oauth_token__": "tok",
        "__metadata__": {"chat_id": "chat-9"},
    }
    queried = await tool.scout_query_sql(sql="SELECT 1 AS n", **args)
    charted = await tool.scout_chart_sql(
        sql="SELECT 1 AS n", vega_lite_spec='{"mark": "bar"}', **args
    )
    assert queried == _OTHER_ZONE
    assert charted == _OTHER_ZONE
    statuses = [e["data"]["description"] for e in emitter.events if e["data"]["done"]]
    assert statuses == [_OTHER_ZONE, _OTHER_ZONE]
