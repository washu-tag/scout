"""Derive match evidence from a saved cohort query.

Parses the saved SQL, finds the `REGEXP_LIKE` predicates testing a report-body
column, and splices `ev_source` / `ev_positive_span` /
`ev_negative_span` onto its SELECT list.

The model projects only display columns, so the body columns are in scope in
the original SELECT and nowhere else. Each pattern is tested once there, in a
helper column; an outer SELECT builds the evidence columns from the helpers and
passes the original columns through by name. A SELECT the outer one cannot name
(`*`, an unaliased expression) gets the evidence columns on the original SELECT
instead, testing each pattern wherever it is read. Spliced by token offset rather
than regenerated from the AST, so everything from FROM onward survives byte for
byte and the rewrite cannot change which rows come back.

Every failure path returns the original SQL.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

log = logging.getLogger(__name__)

DIALECT = "trino"

# A REGEXP_LIKE on anything else -- `service_name`, say -- filters the cohort
# but describes no part of the report body.
TEXT_COLUMNS = frozenset(
    {
        "report_text",
        "report_section_impression",
        "report_section_findings",
        "report_section_addendum",
        "report_section_technician_note",
    }
)

# Which source wins when several matched.
SOURCE_ORDER = (
    "report_section_impression",
    "report_section_findings",
    "report_section_addendum",
    "report_section_technician_note",
    "report_text",
)

# Section parsing is heuristic, so which one matched is not published.
# SOURCE_ORDER still decides which column the span is read from.
TEXT_LABEL = "text"

EV_COLUMNS = (
    "ev_source",
    "ev_positive_span",
    "ev_negative_span",
    "ev_dx_codes",
    "ev_dx_text",
)

MAX_TEXT_LEAVES = 24


@dataclass(frozen=True)
class TextLeaf:
    #: the representative body column, for ordering and highlight placement
    column: str
    pattern: str
    negated: bool
    #: the subject the query tests, which may wrap or span columns
    subject: str = ""

    @property
    def tested(self) -> str:
        return self.subject or f"COALESCE({self.column}, '')"


@dataclass
class EvidencePlan:
    positives: list[TextLeaf] = field(default_factory=list)
    vetoes: list[TextLeaf] = field(default_factory=list)
    veto_for: dict[TextLeaf, list[TextLeaf]] = field(default_factory=dict)
    #: blank-section tests the query conjoins with a report_text leaf, one set
    #: per arm it appears under
    guard_for: dict[TextLeaf, list[frozenset[str]]] = field(default_factory=dict)
    #: the query's own `any_match(diagnoses, ...)` tests, verbatim
    dx_tests: list[str] = field(default_factory=list)
    #: their lambdas, for listing which codes matched
    dx_lambdas: list[str] = field(default_factory=list)

    @property
    def has_dx_axis(self) -> bool:
        return bool(self.dx_tests)


def _names_in(node: exp.Expression) -> set[str]:
    """Every column name referenced, qualified or not.

    A qualified reference like `d.diagnosis_code` parses as a Dot of
    Identifiers rather than a Column, so both node types have to be read.
    """
    names = {c.name for c in node.find_all(exp.Column)}
    names |= {i.name for i in node.find_all(exp.Identifier)}
    return names


def _text_column_of(node: exp.Expression) -> str | None:
    # The subject is usually wrapped, e.g. COALESCE(report_section_impression, '').
    hit = _names_in(node) & TEXT_COLUMNS
    return (
        min(hit, key=lambda n: SOURCE_ORDER.index(n) if n in SOURCE_ORDER else 99)
        if hit
        else None
    )


def _blank_sections_in(node: exp.Expression) -> set[str]:
    """Blank-section tests in `node`, as written, descending conjunctions only.

    Kept verbatim rather than rebuilt from the column: `IS NULL` and
    `TRIM(col) = ''` disagree on a whitespace-only section.
    """
    if isinstance(node, exp.Paren):
        return _blank_sections_in(node.this)
    if isinstance(node, exp.And):
        return _blank_sections_in(node.this) | _blank_sections_in(node.expression)
    if isinstance(node, exp.EQ):
        right = node.expression
        if isinstance(right, exp.Literal) and right.is_string and right.this == "":
            if _names_in(node.this) & TEXT_COLUMNS:
                return {node.sql(dialect=DIALECT)}
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        if _names_in(node.this) & TEXT_COLUMNS:
            return {node.sql(dialect=DIALECT)}
    return set()


def _blank_section_guard(node: exp.Expression) -> set[str]:
    """Blank-section tests the query conjoins with `node`, never synthesised."""
    found: set[str] = set()
    child = node
    ancestor = node.parent
    # A veto sits under its negation, in the same conjunction as its positive.
    while isinstance(ancestor, (exp.Paren, exp.And, exp.Not)) or (
        ancestor is not None and _compares_false(ancestor, child)
    ):
        if isinstance(ancestor, exp.And):
            found |= _blank_sections_in(ancestor)
        child, ancestor = ancestor, ancestor.parent
    return found


def _is_negated(node: exp.Expression) -> bool:
    """Whether an odd number of NOTs encloses `node`.

    `NOT (A AND B)` negates both, so reading only the immediate parent would
    report A as the reason for a row the query admitted for lacking B.
    """
    negated = False
    child: exp.Expression = node
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Not) or _compares_false(parent, child):
            negated = not negated
        child, parent = parent, parent.parent
    return negated


def _compares_false(parent: exp.Expression, child: exp.Expression) -> bool:
    """Whether `parent` negates `child` without a NOT, as `x IS FALSE` does."""
    if not isinstance(
        parent, (exp.EQ, exp.Is, exp.NullSafeEQ, exp.NEQ, exp.NullSafeNEQ)
    ):
        return False
    other = parent.expression if parent.this is child else parent.this
    if not isinstance(other, exp.Boolean):
        return False
    return other.this is isinstance(parent, (exp.NEQ, exp.NullSafeNEQ))


#: an inline flag group at the start that already sets case-insensitivity
_LEADING_I = re.compile(r"\(\?[a-zA-Z]*i[a-zA-Z]*\)")


def _regexp_like_parts(node: exp.Expression) -> tuple[str, str, str] | None:
    """(column, pattern, subject) when `node` is a REGEXP_LIKE over body text."""
    if isinstance(node, exp.RegexpLike):
        subject, pattern_node = node.this, node.expression
    elif isinstance(node, exp.Anonymous) and node.name.lower() == "regexp_like":
        args = node.expressions
        if len(args) < 2:
            return None
        subject, pattern_node = args[0], args[1]
    else:
        return None

    if not isinstance(pattern_node, exp.Literal) or not pattern_node.is_string:
        return None
    column = _text_column_of(subject)
    if column is None:
        return None
    # Tested verbatim, so a wrapper or a second column cannot be lost. The
    # highlight reads the raw column, so LOWER() has to fold into the pattern.
    pattern = pattern_node.this
    if any(subject.find_all(exp.Lower, exp.Upper)) and not _LEADING_I.match(pattern):
        pattern = "(?i)" + pattern
    return column, pattern, subject.sql(dialect=DIALECT)


def _dx_axis(
    where: exp.Expression, select: exp.Expression
) -> tuple[list[str], list[str]]:
    """The query's `any_match(diagnoses, ...)` tests and their lambdas.

    Reused verbatim: an axis may test `diagnosis_code_text` or several
    columns, which rebuilding from the LIKE patterns silently dropped.
    """
    tests: list[str] = []
    lambdas: list[str] = []
    for call in where.find_all(exp.Anonymous):
        if call.name.lower() != "any_match" or len(call.expressions) != 2:
            continue
        # Only the outer query's own predicates, as for the text leaves: a
        # subquery alias copied into this SELECT is not in scope there.
        if _enclosing_select(call) is not select:
            continue
        subject, body = call.expressions
        if "diagnoses" not in _names_in(subject):
            continue
        # An excluded code set admits nothing, so it must not claim a row or
        # supply the lambda that lists which codes matched.
        if _is_negated(call):
            continue
        tests.append(call.sql(dialect=DIALECT))
        if isinstance(body, exp.Lambda):
            lambdas.append(body.sql(dialect=DIALECT))
    return tests, lambdas


def _unsupported(select: exp.Select) -> str | None:
    # DISTINCT is the one that can move the row count: extra columns change
    # what counts as a duplicate.
    if select.args.get("distinct"):
        return "SELECT DISTINCT"
    if select.args.get("group"):
        return "GROUP BY"
    if any(e.alias_or_name in EV_COLUMNS for e in select.expressions):
        return "already has evidence columns"
    return None


def _enclosing_select(node: exp.Expression) -> exp.Expression | None:
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Select):
            return parent
        parent = parent.parent
    return None


def _conjoined_ids(node: exp.Expression) -> set[int]:
    """Nodes reachable from `node` without crossing a disjunction."""
    if isinstance(node, exp.Paren):
        return _conjoined_ids(node.this)
    if isinstance(node, exp.And):
        return _conjoined_ids(node.this) | _conjoined_ids(node.expression)
    if isinstance(node, exp.Or):
        return set()
    return {id(n) for n in node.find_all(exp.Expression)}


def _simple_negation(node: exp.Expression) -> bool:
    """Whether `node` is vetoed outright, not as part of a compound NOT.

    `NOT (v1 OR v2)` rules out each of them. `NOT (x AND v)` does not: the row
    can be admitted with v present, so treating v as a veto hides evidence the
    query allowed. Only brackets and disjunctions may sit in between.
    """
    child = node
    ancestor = node.parent
    while ancestor is not None:
        if isinstance(ancestor, exp.Not) or _compares_false(ancestor, child):
            return True
        if not isinstance(ancestor, (exp.Paren, exp.Or, exp.Is)):
            return False
        child, ancestor = ancestor, ancestor.parent
    return False


def _sibling_vetoes(
    node: exp.Expression,
    nodes: list[tuple[exp.Expression, TextLeaf]],
) -> list[TextLeaf]:
    """Every veto ANDed with this positive, whatever column it reads.

    A disjunction passed through on the way up is transparent: a veto ANDed
    onto the whole group still has to be false. Its own other arms are not,
    since they never appear in a sibling branch.
    """
    found: list[TextLeaf] = []
    child = node
    ancestor = node.parent
    while ancestor is not None:
        if isinstance(ancestor, exp.And):
            for side in (ancestor.this, ancestor.expression):
                if side is child:
                    continue
                within = _conjoined_ids(side)
                found.extend(
                    leaf
                    for other, leaf in nodes
                    if leaf.negated and id(other) in within
                )
        child = ancestor
        ancestor = ancestor.parent
    return list(dict.fromkeys(found))


def build_plan(sql: str) -> EvidencePlan | None:
    """Classify the WHERE predicates worth surfacing, or None to leave the SQL alone."""
    lowered = sql.lower() if sql else ""
    if "regexp_like" not in lowered and "any_match" not in lowered:
        return None
    try:
        tree = sqlglot.parse_one(sql, dialect=DIALECT)
    except Exception:
        log.warning(
            "evidence: could not parse saved sql; skipping rewrite", exc_info=True
        )
        return None
    if not isinstance(tree, exp.Select):
        return None

    reason = _unsupported(tree)
    if reason is not None:
        log.debug("evidence: skipping rewrite (%s)", reason)
        return None

    where = tree.args.get("where")
    if where is None:
        return None

    dx_tests, dx_lambdas = _dx_axis(where, tree)
    plan = EvidencePlan(dx_tests=dx_tests, dx_lambdas=dx_lambdas)
    seen: set[TextLeaf] = set()
    nodes: list[tuple[exp.Expression, TextLeaf]] = []
    # find_all, not walk: walk's yield shape changed between sqlglot majors.
    for node in where.find_all(exp.RegexpLike, exp.Anonymous):
        # Only the outer query's own predicates. A column referenced inside a
        # subquery is in scope there, not in the SELECT we splice into.
        if _enclosing_select(node) is not tree:
            continue
        parts = _regexp_like_parts(node)
        if parts is None:
            continue
        leaf = TextLeaf(
            column=parts[0],
            pattern=parts[1],
            negated=_is_negated(node),
            subject=parts[2],
        )
        if leaf.negated and not _simple_negation(node):
            continue
        nodes.append((node, leaf))
        # Before the dedupe: the same leaf can appear under different guards.
        if leaf.column == "report_text":
            guard = frozenset(_blank_section_guard(node))
            arms = plan.guard_for.setdefault(leaf, [])
            if guard not in arms:
                arms.append(guard)
        if leaf in seen:
            continue
        seen.add(leaf)
        (plan.vetoes if leaf.negated else plan.positives).append(leaf)

    if not plan.positives and not plan.has_dx_axis:
        return None
    if len(seen) > MAX_TEXT_LEAVES:
        log.info("evidence: %d text predicates exceeds cap; skipping", len(seen))
        return None

    # A veto applies only if every occurrence of the positive carries it.
    for node, leaf in nodes:
        if leaf.negated:
            continue
        vetoes = _sibling_vetoes(node, nodes)
        if leaf in plan.veto_for:
            vetoes = [v for v in plan.veto_for[leaf] if v in vetoes]
        plan.veto_for[leaf] = vetoes
    plan.veto_for = {leaf: vetoes for leaf, vetoes in plan.veto_for.items() if vetoes}

    def source_rank(leaf: TextLeaf) -> int:
        return (
            SOURCE_ORDER.index(leaf.column)
            if leaf.column in SOURCE_ORDER
            else len(SOURCE_ORDER)
        )

    plan.positives.sort(key=source_rank)
    plan.vetoes.sort(key=source_rank)
    return plan


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _guard_parts(plan: EvidencePlan, leaf: TextLeaf) -> list[str]:
    """The blank-section conditions the query conjoins with `leaf`.

    Without them a HISTORY mention reads as the reason for a row admitted on
    its impression. One arm is enough, so several are ORed.
    """
    arms = plan.guard_for.get(leaf, [])
    # An unguarded occurrence admits on its own, so no arm may be required.
    if not arms or any(not arm for arm in arms):
        return []
    rendered = [" AND ".join(sorted(arm)) for arm in arms]
    return [rendered[0]] if len(rendered) == 1 else ["(" + " OR ".join(rendered) + ")"]


def _has_code(plan: EvidencePlan) -> str:
    return " OR ".join(f"({t})" for t in plan.dx_tests) or "false"


def _matched_codes(plan: EvidencePlan) -> str | None:
    if not plan.dx_lambdas:
        return None
    matched = " || ".join(f"FILTER(diagnoses, {lam})" for lam in plan.dx_lambdas)
    return f"ARRAY_DISTINCT({matched})" if len(plan.dx_lambdas) > 1 else matched


@dataclass(frozen=True)
class _Reader:
    """How the evidence columns read a pattern, a guard and the code axis."""

    match: Callable[[TextLeaf], str]
    #: must not be true when `match` is NULL, as `NOT REGEXP_LIKE` is not
    miss: Callable[[TextLeaf], str]
    span: Callable[[TextLeaf], str]
    guard: Callable[[str], str]
    has_code: str
    codes: str | None


def _inline_reader(plan: EvidencePlan) -> _Reader:
    def match(leaf: TextLeaf) -> str:
        return f"REGEXP_LIKE({leaf.tested}, {_lit(leaf.pattern)})"

    return _Reader(
        match=match,
        miss=lambda leaf: f"NOT {match(leaf)}",
        span=lambda leaf: f"REGEXP_EXTRACT({leaf.tested}, {_lit(leaf.pattern)})",
        guard=lambda guard: guard,
        has_code=_has_code(plan),
        codes=_matched_codes(plan),
    )


# Prefix of the helper columns, and the alias of the query that holds them.
_HELPER = "_ev"


def _never_null(tested: str) -> bool:
    node = sqlglot.parse_one(tested, dialect=DIALECT)
    return isinstance(node, exp.Coalesce) and any(
        isinstance(arg, exp.Literal) for arg in node.expressions
    )


def _shared_reader(plan: EvidencePlan) -> tuple[str, _Reader]:
    """Helper columns that test each pattern once, and a reader over them."""
    names: dict[tuple[str, str], str] = {}
    needed_under: dict[str, list[str | None]] = {}

    def register(leaf: TextLeaf, read_for: TextLeaf) -> None:
        key = (leaf.tested, leaf.pattern)
        name = names.setdefault(key, f"{_HELPER}_m{len(names)}")
        guard = _guard_parts(plan, read_for)
        needed_under.setdefault(name, []).append(guard[0] if guard else None)

    for pos in plan.positives:
        register(pos, pos)
        for veto in plan.veto_for.get(pos, ()):
            register(veto, pos)
    for veto in plan.vetoes:
        register(veto, veto)

    guards: dict[str, str] = {}
    for leaf in (*plan.positives, *plan.vetoes):
        for guard in _guard_parts(plan, leaf):
            guards.setdefault(guard, f"{_HELPER}_g{len(guards)}")

    nullable: dict[str, str] = {}
    for leaf in (*plan.vetoes, *(v for vs in plan.veto_for.values() for v in vs)):
        if not _never_null(leaf.tested):
            nullable.setdefault(leaf.tested, f"{_HELPER}_s{len(nullable)}")

    columns = []
    for (tested, pattern), name in names.items():
        extract = f"REGEXP_EXTRACT({tested}, {_lit(pattern)})"
        under = list(dict.fromkeys(needed_under[name]))
        # Every read is guarded, so a report no guard admits skips the scan.
        if None not in under:
            when = under[0] if len(under) == 1 else " OR ".join(f"({g})" for g in under)
            extract = f"CASE WHEN {when} THEN {extract} END"
        columns.append(f"{extract} AS {name}")
    columns += [f"{guard} AS {name}" for guard, name in guards.items()]
    columns += [f"{tested} IS NOT NULL AS {name}" for tested, name in nullable.items()]
    codes = _matched_codes(plan)
    if plan.dx_tests:
        columns.append(f"{_has_code(plan)} AS {_HELPER}_code")
    if codes:
        columns.append(f"{codes} AS {_HELPER}_dx")

    def helper(leaf: TextLeaf) -> str:
        return names[(leaf.tested, leaf.pattern)]

    def miss(leaf: TextLeaf) -> str:
        if leaf.tested in nullable:
            return f"({helper(leaf)} IS NULL AND {nullable[leaf.tested]})"
        return f"{helper(leaf)} IS NULL"

    reader = _Reader(
        match=lambda leaf: f"{helper(leaf)} IS NOT NULL",
        miss=miss,
        span=helper,
        guard=lambda guard: guards[guard],
        has_code=f"{_HELPER}_code" if plan.dx_tests else "false",
        codes=f"{_HELPER}_dx" if codes else None,
    )
    return "".join(f"  , {c}\n" for c in columns), reader


def _fires(plan: EvidencePlan, veto: TextLeaf, read: _Reader) -> str:
    guard = [read.guard(g) for g in _guard_parts(plan, veto)]
    return "(" + " AND ".join([read.match(veto), *guard]) + ")"


def _admitted(plan: EvidencePlan, pos: TextLeaf, read: _Reader) -> str:
    parts = [read.match(pos)]
    parts.extend(read.miss(v) for v in plan.veto_for.get(pos, ()))
    parts.extend(read.guard(g) for g in _guard_parts(plan, pos))
    return "(" + " AND ".join(parts) + ")"


def build_evidence_columns(plan: EvidencePlan, read: _Reader) -> str:
    admitted = [f"({_admitted(plan, p, read)})" for p in plan.positives]
    any_text = " OR ".join(admitted)
    has_code = read.has_code
    if read.codes:
        dx_codes = f"ARRAY_JOIN(TRANSFORM({read.codes}, x -> x.diagnosis_code), ', ')"
        # A code can be admitted by its text, so the code alone is not why.
        dx_text = (
            f"ARRAY_JOIN(TRANSFORM({read.codes}, x -> x.diagnosis_code_text), '; ')"
        )
    else:
        dx_codes = "CAST(NULL AS VARCHAR)"
        dx_text = "CAST(NULL AS VARCHAR)"

    # text_and_code must precede text, which would otherwise swallow it.
    # NULL means nothing we modelled matched, rather than blaming a code.
    arms = []
    if plan.dx_tests and any_text:
        arms.append(f"WHEN ({any_text}) AND ({has_code}) THEN {_lit('text_and_code')}")
    if any_text:
        arms.append(f"WHEN ({any_text}) THEN {_lit('text')}")
    if plan.dx_tests:
        arms.append(f"WHEN ({has_code}) THEN {_lit('diagnosis_code')}")
    source = "CASE\n    " + "\n    ".join(arms) + "\n    ELSE NULL\n  END"

    if plan.positives:
        include_arms = "\n    ".join(
            f"WHEN {_admitted(plan, p, read)} THEN {read.span(p)}"
            for p in plan.positives
        )
        include = f"CASE\n    {include_arms}\n    ELSE NULL\n  END"
    else:
        include = "CAST(NULL AS VARCHAR)"
    if plan.vetoes:
        exclude_arms = "\n    ".join(
            f"WHEN {_fires(plan, v, read)} THEN {read.span(v)}" for v in plan.vetoes
        )
        exclude = f"CASE\n    {exclude_arms}\n    ELSE NULL\n  END"
    else:
        exclude = "CAST(NULL AS VARCHAR)"

    return (
        f"  , {source} AS ev_source\n"
        f"  , {include} AS ev_positive_span\n"
        f"  , {exclude} AS ev_negative_span\n"
        f"  , {dx_codes} AS ev_dx_codes\n"
        f"  , {dx_text} AS ev_dx_text\n"
    )


def _outer_from_offset(sql: str) -> int | None:
    """Offset of the outer query's FROM.

    Tokenised so a FROM inside a string literal, CTE or subquery cannot be
    mistaken for it.
    """
    try:
        tokens = sqlglot.tokenize(sql, dialect=DIALECT)
    except Exception:
        return None
    depth = 0
    for token in tokens:
        if token.token_type == TokenType.L_PAREN:
            depth += 1
        elif token.token_type == TokenType.R_PAREN:
            depth -= 1
        elif token.token_type == TokenType.FROM and depth == 0:
            return token.start
    return None


def _passed_through(select: exp.Expression) -> list[str] | None:
    """The original columns as the outer SELECT reads them, or None if it can't."""
    if not isinstance(select, exp.Select):
        return None
    # A name the query already uses would be read as the helper's, or the other
    # way round (an ORDER BY on an input column of the same name).
    if any(i.name.lower().startswith(_HELPER) for i in select.find_all(exp.Identifier)):
        return None
    names = []
    for e in select.expressions:
        if isinstance(e, exp.Alias):
            ident = e.args.get("alias")
        elif isinstance(e, exp.Column) and not isinstance(e.this, exp.Star):
            ident = e.this
        else:
            return None
        if not isinstance(ident, exp.Identifier):
            return None
        names.append(ident)
    lowered = [ident.name.lower() for ident in names]
    if len(set(lowered)) != len(lowered):
        return None
    table = exp.to_identifier(_HELPER)
    return [
        exp.Column(this=ident.copy(), table=table.copy()).sql(dialect=DIALECT)
        for ident in names
    ]


def rewrite(sql: str, plan: EvidencePlan) -> str | None:
    try:
        offset = _outer_from_offset(sql)
        if offset is None:
            return None
        head, tail = sql[:offset].rstrip(), sql[offset:]
        columns = _passed_through(sqlglot.parse_one(sql, dialect=DIALECT))
        if columns is None:
            evidence = build_evidence_columns(plan, _inline_reader(plan))
            out = f"{head}\n{evidence}{tail}"
        else:
            helpers, read = _shared_reader(plan)
            out = (
                f"SELECT {', '.join(columns)}\n"
                f"{build_evidence_columns(plan, read)}"
                f"FROM (\n{head}\n{helpers}{tail.rstrip().rstrip(';')}\n) {_HELPER}"
            )
        # Re-parse so a splice landing in the wrong place fails here, not at Trino.
        sqlglot.parse_one(out, dialect=DIALECT)
        return out
    except Exception:
        log.warning("evidence: rewrite failed; using original sql", exc_info=True)
        return None


def with_evidence(sql: str) -> tuple[str, bool]:
    """`(sql_to_run, has_evidence)`. Always returns runnable SQL.

    The plan reads SQL a language model wrote, so the shapes it has to survive
    are open ended. Anything unhandled costs the evidence, never the cohort.
    """
    try:
        plan = build_plan(sql)
        if plan is None:
            return sql, False
        rewritten = rewrite(sql, plan)
        if rewritten is None:
            return sql, False
        return rewritten, True
    except Exception as exc:
        # No traceback: a RecursionError here is a thousand frames, written
        # again on every open, and the evidence is best effort anyway.
        log.warning("evidence: rewrite failed (%r); running the original sql", exc)
        return sql, False


_HIT_ROW = "ROW(field VARCHAR, pos INTEGER, len INTEGER, polarity VARCHAR)"


def _hits_for_leaf(leaf: TextLeaf) -> str:
    """Every match of one pattern as ROWs of (field, 1-based pos, length)."""
    col = f"COALESCE({leaf.column}, '')"
    all_matches = f"REGEXP_EXTRACT_ALL({col}, {_lit(leaf.pattern)})"
    polarity = "negative" if leaf.negated else "positive"
    element = (
        f"CAST(ROW({_lit(leaf.column)}, "
        f"REGEXP_POSITION({col}, {_lit(leaf.pattern)}, 1, CAST(i AS INTEGER)), "
        f"LENGTH({all_matches}[i]), {_lit(polarity)}) AS {_HIT_ROW})"
    )
    # Offsets into the string the panel renders, so no blank-section guard:
    # the section arms reuse report_text to place their own marks there.
    empty = f"CAST(ARRAY[] AS ARRAY({_HIT_ROW}))"
    # sequence(1, 0) counts *down* in Trino, so the empty case needs its own arm.
    return (
        f"IF(CARDINALITY({all_matches}) = 0, {empty},"
        f" TRANSFORM(SEQUENCE(1, CARDINALITY({all_matches})), i -> {element}))"
    )


def highlight_hits_expression(sql: str) -> str | None:
    """A JSON array of every pattern match, or None if there is nothing to mark.

    Trino does the matching, so the offsets come from the same engine that
    selected the rows. Meant for a single-report read, where one extra pass per
    pattern is free; it would be wasteful across a whole cohort.

    Emitted for every text column the viewer renders, not just the one a
    predicate named: an offset into a section means nothing in `report_text`.
    """
    try:
        plan = build_plan(sql)
    except Exception as exc:
        log.warning("evidence: highlight plan failed (%r); marking nothing", exc)
        return None
    if plan is None:
        return None
    leaves: list[TextLeaf] = []
    for leaf in (*plan.positives, *plan.vetoes):
        for column in dict.fromkeys((leaf.column, "report_text")):
            candidate = TextLeaf(
                column=column, pattern=leaf.pattern, negated=leaf.negated
            )
            if candidate not in leaves:
                leaves.append(candidate)
    if not leaves:
        return None
    arrays = " || ".join(_hits_for_leaf(leaf) for leaf in leaves)
    return f"CAST({arrays} AS JSON)"
