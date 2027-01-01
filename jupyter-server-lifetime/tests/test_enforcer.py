from datetime import timedelta

from conftest import NOW, Recorder, ago
from scout_jupyter_server_lifetime.enforcer import Enforcer


def run(enforcer, start, end, step=timedelta(minutes=1)):
    at = start
    while at <= end:
        enforcer.run_once(at)
        at += step


def test_each_notice_once_then_one_stop(hub):
    hub.add("alice", started=ago(hours=6), user_options={"stop_after": "8h"})
    hub.add("bob", started=ago(days=9))
    notices = Recorder()
    enforcer = Enforcer(hub.client(), notices)

    run(enforcer, NOW, NOW + timedelta(hours=2, minutes=5))

    assert notices.sent == [
        ("alice", "", "1h"),
        ("alice", "", "15m"),
        ("alice", "", "stop"),
    ]
    assert hub.deleted == ["alice/"]


def test_a_refused_notice_is_sent_on_a_later_pass(hub):
    hub.add("alice", started=ago(hours=7), user_options={"stop_after": "8h"})
    notices = Recorder(fail=True)
    enforcer = Enforcer(hub.client(), notices)
    enforcer.run_once(NOW)
    notices.fail = False
    enforcer.run_once(NOW + timedelta(minutes=1))
    enforcer.run_once(NOW + timedelta(minutes=2))
    assert notices.sent == [("alice", "", "1h")]


def test_a_restarted_server_is_a_new_session(hub):
    hub.add("alice", started=ago(hours=7), user_options={"stop_after": "8h"})
    notices = Recorder()
    enforcer = Enforcer(hub.client(), notices)
    enforcer.run_once(NOW)
    hub.add("alice", started=NOW, user_options={"stop_after": "8h"})
    enforcer.run_once(NOW + timedelta(hours=7))
    assert notices.sent == [("alice", "", "1h"), ("alice", "", "1h")]


def test_named_servers_on_every_page(hub):
    for user in ("ann", "ben", "cat"):
        hub.add(user, "gpu", started=ago(hours=9), user_options={"stop_after": "8h"})
    notices = Recorder()
    Enforcer(hub.client(), notices).run_once(NOW)
    assert hub.deleted == ["ann/gpu", "ben/gpu", "cat/gpu"]
    assert [kind for *_, kind in notices.sent] == ["stop"] * 3
