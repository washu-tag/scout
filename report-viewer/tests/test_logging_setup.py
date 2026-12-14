"""Log fields built from request values can't start a new line."""

from scout_report_viewer.logging_setup import scrub_for_log


def test_scrub_for_log_strips_line_breaks():
    assert scrub_for_log("s_abc\r\nforged line\n") == "s_abcforged line"


def test_scrub_for_log_leaves_ordinary_values_alone():
    assert scrub_for_log("alice") == "alice"
    assert scrub_for_log(42) == "42"
