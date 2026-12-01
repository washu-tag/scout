import pytest

from scout_subject_broker.patient_ids import parse


@pytest.mark.parametrize(
    ("raw", "parsed"),
    [
        ("123", "123"),
        (" 123\t\n", "123"),
        ("12 3", "12 3"),
        ("x" * 64, "x" * 64),
        ("é1", "é1"),
    ],
)
def test_valid(raw, parsed):
    assert parse(raw) == parsed


@pytest.mark.parametrize(
    "raw",
    [
        "",
        " \n ",
        "x" * 65,
        "12\x003",
        "12\t3",
        "12\x1b3",
        "12\x7f3",
        "12\x853",
        "\ud800",
    ],
)
def test_invalid(raw):
    with pytest.raises(ValueError):
        parse(raw)
