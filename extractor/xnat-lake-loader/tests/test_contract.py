from xnatlake import contract


class FakeConnection:
    """Answers the two queries `check` runs."""

    def __init__(self, version, readable):
        self.version, self.readable, self.params = version, readable, None

    def execute(self, sql, params=None):
        self.params = params or self.params
        rows = (
            [(self.version,)]
            if "contract_version" in sql
            else [(r,) for r in self.readable]
        )
        return type(
            "Cursor", (), {"fetchone": lambda s: rows[0], "fetchall": lambda s: rows}
        )()


def test_check_passes_when_only_the_contract_is_readable():
    con = FakeConnection("2.1", [])
    contract.check(con)
    assert con.params == (["xdat_searches"],)


def test_check_fails_and_names_any_xnat_table_the_reader_can_read():
    try:
        contract.check(
            FakeConnection("2.1", ["public.xdat_user", "public.xnat_projectdata"])
        )
    except SystemExit as e:
        assert (
            "2 of XNAT's own tables (public.xdat_user, public.xnat_projectdata)"
            in str(e)
        )
    else:
        raise AssertionError("check passed")


def test_check_fails_on_another_contract_version():
    try:
        contract.check(FakeConnection("3.0", []))
    except SystemExit as e:
        assert "contract version 3.0, expected 2.1" in str(e)
    else:
        raise AssertionError("check passed")


def test_the_packaged_contract_creates_no_role_and_holds_no_password():
    from importlib import resources

    sql = (
        resources.files("xnatlake")
        .joinpath("contract/xnat_contract.sql")
        .read_text()
        .lower()
    )
    assert (
        "create role" not in sql and "password" not in sql and "alter role" not in sql
    )
    assert "create or replace view scout.contract_version" in sql
