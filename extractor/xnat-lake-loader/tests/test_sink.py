import pyarrow as pa

from conftest import ITEMS, stored, version
from xnatlake.sink import with_hash
from xnatlake.tables import TableSpec


def rows(*items):
    return pa.table(
        {
            "unit": pa.array([i[0] for i in items], pa.string()),
            "item_key": pa.array([i[1] for i in items], pa.string()),
            "value": pa.array([i[2] for i in items], pa.string()),
        }
    )


def test_hash_ignores_column_order_and_bookkeeping():
    a = with_hash(rows(("u1", "a", "x")))
    b = with_hash(
        with_hash(rows(("u1", "a", "x")).select(["value", "unit", "item_key"]))
    )
    assert a.column("content_hash").to_pylist() == b.column("content_hash").to_pylist()
    assert (
        a.column("content_hash").to_pylist()
        != with_hash(rows(("u1", "a", "y"))).column("content_hash").to_pylist()
    )


def test_replace_units_inserts_updates_and_deletes_within_the_units(sink):
    sink.replace_units(
        ITEMS, ["u1", "u2"], rows(("u1", "a", "1"), ("u1", "b", "1"), ("u2", "c", "1"))
    )
    out = sink.replace_units(ITEMS, ["u1"], rows(("u1", "a", "2"), ("u1", "d", "1")))
    assert (out["inserted"], out["updated"], out["deleted"]) == (1, 1, 1)
    assert stored(sink, ITEMS, "item_key", "value") == [
        ("a", "2"),
        ("c", "1"),
        ("d", "1"),
    ]


def test_a_unit_with_no_rows_is_deleted(sink):
    sink.replace_units(ITEMS, ["u1", "u2"], rows(("u1", "a", "1"), ("u2", "c", "1")))
    out = sink.replace_units(ITEMS, ["u1"], rows())
    assert out["deleted"] == 1
    assert stored(sink, ITEMS, "item_key") == [("c",)]


def test_unchanged_rows_are_not_rewritten_and_nothing_is_committed(sink):
    sink.replace_units(ITEMS, ["u1"], rows(("u1", "a", "1")))
    before = version(sink, ITEMS), stored(sink, ITEMS, "item_key", "loaded_at")
    out = sink.replace_units(ITEMS, ["u1"], rows(("u1", "a", "1")))
    assert (out["inserted"], out["updated"], out["deleted"]) == (0, 0, 0)
    assert (
        version(sink, ITEMS),
        stored(sink, ITEMS, "item_key", "loaded_at"),
    ) == before


def test_only_changed_rows_get_a_new_loaded_at(sink):
    sink.replace_units(ITEMS, ["u1"], rows(("u1", "a", "1"), ("u1", "b", "1")))
    before = dict(stored(sink, ITEMS, "item_key", "loaded_at"))
    sink.replace_units(ITEMS, ["u1"], rows(("u1", "a", "1"), ("u1", "b", "2")))
    after = dict(stored(sink, ITEMS, "item_key", "loaded_at"))
    assert after["a"] == before["a"] and after["b"] > before["b"]


def test_rewrite_is_repeatable_and_leaves_other_units(sink):
    sink.replace_units(
        ITEMS, ["u1", "u2"], rows(("u1", "a", "1"), ("u2", "c", "1")), rewrite=True
    )
    for _ in range(2):
        sink.replace_units(
            ITEMS, ["u1"], rows(("u1", "a", "2"), ("u1", "b", "2")), rewrite=True
        )
    assert stored(sink, ITEMS, "item_key", "value") == [
        ("a", "2"),
        ("b", "2"),
        ("c", "1"),
    ]
    sink.replace_units(ITEMS, ["u1"], rows(), rewrite=True)
    assert stored(sink, ITEMS, "item_key") == [("c",)]


def test_no_units_only_creates_the_table(sink):
    sink.replace_units(ITEMS, [], rows())
    assert stored(sink, ITEMS, "item_key") == []
    assert sink.table(ITEMS).schema().to_arrow().names == [
        "unit",
        "item_key",
        "value",
        "content_hash",
        "loaded_at",
    ]


def test_keys_with_quotes_are_handled(sink):
    sink.replace_units(ITEMS, ["o'brien"], rows(("o'brien", "a", "1")))
    sink.replace_units(ITEMS, ["o'brien"], rows())
    assert stored(sink, ITEMS, "item_key") == []


def test_writers_sharing_a_table_touch_only_their_slice(sink):
    studies = TableSpec("t/shared", ("item_key",), "unit", owner=("kind", "study"))
    subjects = TableSpec("t/shared", ("item_key",), "unit", owner=("kind", "subject"))

    def kind_rows(kind, *items):
        return rows(*items).append_column(
            "kind", pa.array([kind] * len(items), pa.string())
        )

    sink.replace_units(studies, ["u1"], kind_rows("study", ("u1", "a", "1")))
    sink.replace_units(subjects, ["u1"], kind_rows("subject", ("u1", "b", "1")))
    sink.replace_units(studies, ["u1"], kind_rows("study"))
    assert stored(sink, studies, "kind", "item_key") == [("subject", "b")]
    assert sink.units(subjects).column("unit").to_pylist() == ["u1"]
    assert sink.units(studies).column("unit").to_pylist() == []
    assert (
        sink.read(subjects, ["u1"]).num_rows == 1
        and sink.read(studies, ["u1"]).num_rows == 0
    )


def test_overwrite_makes_the_table_equal_the_rows_and_skips_when_equal(sink):
    spec = TableSpec("t/snapshot", ("item_key",))
    sink.overwrite(spec, rows(("u", "a", "1"), ("u", "b", "1")))
    out = sink.overwrite(spec, rows(("u", "b", "2"), ("u", "c", "1")))
    assert (out["inserted"], out["updated"], out["deleted"]) == (1, 1, 1)
    before = version(sink, spec)
    sink.overwrite(spec, rows(("u", "b", "2"), ("u", "c", "1")))
    assert version(sink, spec) == before
    assert stored(sink, spec, "item_key", "value") == [("b", "2"), ("c", "1")]


def test_maintain_compacts_and_keeps_the_rows(sink):
    for i in range(5):
        sink.replace_units(ITEMS, [f"u{i}"], rows((f"u{i}", f"k{i}", "1")))
    out = sink.maintain(ITEMS, retention_hours=0)
    assert out["files_compacted"] == 5 and out["files_added"] == 1
    assert len(stored(sink, ITEMS, "item_key")) == 5
    assert len(sink.table(ITEMS).file_uris()) == 1
