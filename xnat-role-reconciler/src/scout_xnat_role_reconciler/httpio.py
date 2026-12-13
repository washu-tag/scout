"""What both clients share: status classification, JSON decoding, pacing, timing."""

import json
import urllib.parse
from collections.abc import Callable
from typing import Protocol

import httpx2 as httpx

from .errors import BadResponse, RequestFailed, Unavailable

UNAVAILABLE_STATUSES = frozenset({502, 503, 504})

Observe = Callable[[str, str, float], None]


class Clock(Protocol):
    def now(self) -> float: ...

    def wall(self) -> float: ...

    def sleep(self, seconds: float) -> bool: ...


def segment(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def no_observe(_service: str, _call: str, _seconds: float) -> None:
    return None


def send(
    http: httpx.Client,
    service: str,
    call: str,
    clock: Clock,
    observe: Observe,
    method: str,
    url: str,
    **kwargs: object,
) -> httpx.Response:
    started = clock.now()
    try:
        response = http.request(method, url, **kwargs)
    except httpx.HTTPError:
        raise Unavailable(service, call) from None
    finally:
        observe(service, call, clock.now() - started)
    if response.status_code in UNAVAILABLE_STATUSES:
        raise Unavailable(service, call, response.status_code)
    return response


def checked(response: httpx.Response, service: str, call: str) -> httpx.Response:
    if not 200 <= response.status_code < 300:
        raise RequestFailed(service, call, response.status_code)
    return response


def decoded(response: httpx.Response, service: str, call: str) -> object:
    try:
        return json.loads(response.content)
    except (ValueError, RecursionError):
        raise BadResponse(service, call, response.status_code) from None


def json_int(value: object) -> int | None:
    """A JSON integer; None for anything else, a boolean included."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def string_list(body: object, service: str, call: str) -> frozenset[str]:
    if not isinstance(body, list):
        raise BadResponse(service, call)
    items = [item for item in body if item is not None]
    if not all(isinstance(item, str) for item in items):
        raise BadResponse(service, call)
    return frozenset(items)
