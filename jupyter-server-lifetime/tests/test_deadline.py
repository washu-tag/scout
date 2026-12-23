from datetime import timedelta

import pytest

from conftest import NOW
from scout_jupyter_server_lifetime.deadline import STOP, Server, due


def server(stop_after="48h", started=NOW, pending=None) -> Server:
    options = {} if stop_after is None else {"stop_after": stop_after}
    return Server("alice", "", started, ready=True, pending=pending, options=options)


@pytest.mark.parametrize(
    ("stop_after", "lifetime"),
    [
        ("5m", timedelta(minutes=5)),
        ("8h", timedelta(hours=8)),
        ("48h", timedelta(hours=48)),
        ("7d", timedelta(days=7)),
    ],
)
def test_stop_at_is_start_plus_the_choice(stop_after, lifetime):
    assert server(stop_after).stop_at == NOW + lifetime


@pytest.mark.parametrize("stop_after", [None, "0h", "3x", "48", 48, "-1h", " 8h"])
def test_no_valid_choice_leaves_the_server_to_the_culler(stop_after):
    s = server(stop_after)
    assert s.stop_at is None
    assert s.stop_after is None
    assert due(s, NOW + timedelta(days=30)) is None


@pytest.mark.parametrize(
    ("left", "expected"),
    [
        (timedelta(hours=1, seconds=1), None),
        (timedelta(hours=1), "1h"),
        (timedelta(minutes=51), "1h"),
        (timedelta(minutes=50), None),
        (timedelta(minutes=16), None),
        (timedelta(minutes=15), "15m"),
        (timedelta(minutes=6), "15m"),
        (timedelta(minutes=5), None),
        (timedelta(seconds=1), None),
        (timedelta(0), STOP),
        (-timedelta(hours=3), STOP),
    ],
)
def test_what_is_due_as_the_stop_time_nears(left, expected):
    s = server("48h")
    assert due(s, s.stop_at - left) == expected


def test_a_stopping_server_needs_nothing():
    s = server("8h", pending="stop")
    assert due(s, s.stop_at + timedelta(minutes=1)) is None


def test_no_warning_at_or_beyond_the_whole_lifetime():
    s = server("1h")
    assert due(s, NOW) is None
    assert due(s, s.stop_at - timedelta(minutes=10)) == "15m"
