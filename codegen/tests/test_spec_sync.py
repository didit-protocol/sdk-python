"""The spec sync's commit type, breaking-change detection and release notes
(docs/DESIGN.md sections 3.1 and 13). They never touch the network.

The fixtures are ``openapi/verification.json`` as this repository committed it at the
commit in each file name: public, pinned copies, so that all seven SDKs test the same
upstream changes and report the same results.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import textwrap
from typing import Any

import pytest

CODEGEN = pathlib.Path(__file__).resolve().parents[1]
REPO = CODEGEN.parent
FIXTURES = CODEGEN / "tests" / "fixtures"
sys.path.insert(0, str(CODEGEN))

import spec_sync  # noqa: E402

NOW = dt.datetime(2026, 11, 6, 6, 0, tzinfo=dt.timezone.utc)
# Commit -> the start of the SHA-256 of its openapi/verification.json.
PINNED = {
    "9fe57fc69299601e59cc7a64c1db370fea5c7461": "12b2fdb05572755d",  # v1.0.1
    "e002a815773bbd1599256e2774046ee76520c6c8": "d1783bd862848198",
    "fe9f57a1dfb6374bfd391750d2044fc7a206e4ea": "9f8cdf8be8157588",
    "ccc799410f82eee1c25c7ce5abc6caa53846be6b": "1b0c7bdd8d7957bd",
}
NULL = "can now be null"
OBJECT = "type changed from string to object"
# The API change of 2026-11-04: the list sdk-python PR #14 printed for the same pair.
BREAKING_2026_11_04 = [
    ("GET /v3/session/{sessionId}/decision/", "registry_checks[].company.registry_data", NULL),
    ("GET /v3/session/{sessionId}/decision/", "registry_checks[].ownership_structure", NULL),
    ("GET /v3/session/{sessionId}/decision/", "signatures[].confirmation.channel", NULL),
    ("POST /v3/email/risk/", "email.email_intelligence.reason_codes[]", OBJECT),
    ("POST /v3/email/risk/", "email.enrichment.reason_codes[]", OBJECT),
    ("POST /v3/kyb/select/", "kyb_registry.registry_data", NULL),
    ("POST /v3/kyb/shareholders/", "kyb_registry.registry_data", NULL),
    ("POST /v3/kyb/ubo/", "kyb_registry.registry_data", NULL),
    ("POST /v3/phone/risk/", "phone.enrichment.reason_codes[]", OBJECT),
    ("POST /v3/phone/risk/", "phone.phone_intelligence.reason_codes[]", OBJECT),
    ("POST /v3/session/import-shared/", "registry_checks[].company.registry_data", NULL),
    ("POST /v3/session/import-shared/", "registry_checks[].ownership_structure", NULL),
    ("POST /v3/session/import-shared/", "signatures[].confirmation.channel", NULL),
    ("POST /v3/session/{sessionId}/signatures/{nodeId}/validate/", "signatures[].confirmation.channel", NULL),
]  # fmt: skip
API_SECTION = "API changes that can break typed code"


@pytest.fixture
def openapi(tmp_path: pathlib.Path) -> pathlib.Path:
    target = tmp_path / "openapi"
    shutil.copytree(REPO / "openapi", target)
    return target


def _fixture(commit: str) -> bytes:
    return (FIXTURES / f"verification-{commit}.json").read_bytes()


def _sync(openapi: pathlib.Path, downloads: dict[str, bytes]) -> spec_sync.SyncResult:
    return spec_sync.sync(openapi, downloads, today=NOW.date(), now=NOW, version="1.1.0")


def _sync_pair(openapi: pathlib.Path, before: str, after: str) -> spec_sync.SyncResult:
    (openapi / "verification.json").write_bytes(_fixture(before))
    return _sync(openapi, {"verification.json": _fixture(after)})


def _section(summary: str, title: str) -> str:
    """The text under the heading that starts with ``title`` (some headings add a count)."""
    after = f"\n{summary}".split(f"\n## {title}", 1)[1]
    return after.split("\n", 1)[1].split("\n## ", 1)[0]


def _nested(message: str) -> list[str]:
    return re.findall(r"BEGIN_NESTED_COMMIT\n(.*?)\nEND_NESTED_COMMIT", message, re.S)


# The pinned upstream changes ------------------------------------------------------------


def test_fixtures_are_the_pinned_upstream_documents() -> None:
    for commit, digest in PINNED.items():
        assert hashlib.sha256(_fixture(commit)).hexdigest().startswith(digest), commit


def test_api_change_of_2026_11_04_is_a_minor_release_listing_every_breaking_change(
    openapi: pathlib.Path,
) -> None:
    result = _sync_pair(
        openapi, "9fe57fc69299601e59cc7a64c1db370fea5c7461", "e002a815773bbd1599256e2774046ee76520c6c8"
    )  # fmt: skip
    assert result.commit_type == "feat"
    assert [(b.operation, b.path, b.kind) for b in result.breaking] == BREAKING_2026_11_04
    assert {b.where for b in result.breaking} == {"response"}

    # The pull request body opens with them, one line each.
    lines = result.summary.splitlines()
    assert lines[0] == "## Breaking changes"
    assert lines[1 : 1 + len(BREAKING_2026_11_04)] == [f"- {b.describe()}" for b in result.breaking]
    assert lines[1] == (
        "- `GET /v3/session/{sessionId}/decision/` response "
        "`registry_checks[].company.registry_data`: can now be null"
    )
    assert "a minor version, never a major one" in _section(result.summary, "Release")

    # The release notes repeat them; never "!" or a BREAKING CHANGE footer (a major).
    message = result.commit_message()
    assert message.splitlines()[0] == "feat(spec): sync API spec 2026-11-06"
    assert "BREAKING" not in message
    assert _nested(message) == [f"api(spec): {b.describe()}" for b in result.breaking]
    assert not any(c in line for line in _nested(message) for c in "<>")


def test_documentation_only_change_of_2026_11_06_releases_nothing(openapi: pathlib.Path) -> None:
    result = _sync_pair(
        openapi, "fe9f57a1dfb6374bfd391750d2044fc7a206e4ea", "ccc799410f82eee1c25c7ce5abc6caa53846be6b"
    )  # fmt: skip
    assert result.changed
    assert result.commit_type == "chore"
    assert result.breaking == []
    assert _section(result.summary, "Breaking changes").strip() == "None detected."
    assert "releases nothing on its own" in _section(result.summary, "Release")
    assert "`POST /v3/poa/`" in _section(result.summary, "Changed operations")
    assert result.commit_message() == "chore(spec): sync API spec 2026-11-06\n"


# Release notes ----------------------------------------------------------------------------


def _release(message: str) -> tuple[str | None, dict[str, list[str]]]:
    """What release-please makes of a squash-merged sync whose BEGIN_COMMIT_OVERRIDE block
    holds ``message``, read with release-please-config.json: the version bump and the
    release notes by section. The first line and each nested block are one commit; only
    types with a visible section reach the notes, and without one nothing is released."""
    config = json.loads((REPO / "release-please-config.json").read_text("utf-8"))
    sections = {s["type"]: s for s in config["packages"]["."]["changelog-sections"]}
    commits = [message.splitlines()[0], *_nested(message)]
    notes: dict[str, list[str]] = {}
    bump = "patch"
    for commit in commits:
        match = re.fullmatch(r"(\w+)(?:\((\w+)\))?(!?): (.+)", commit)
        assert match, commit
        kind, _, bang, text = match.groups()
        if bang or "BREAKING CHANGE" in message:
            bump = "major"
        elif kind == "feat" and bump != "major":
            bump = "minor"
        section = sections.get(kind)
        if section and not section.get("hidden"):
            notes.setdefault(section["section"], []).append(text)
    return (bump if notes else None), notes


def test_release_notes_have_a_section_for_api_changes_that_can_break_typed_code(
    openapi: pathlib.Path,
) -> None:
    result = _sync_pair(
        openapi, "9fe57fc69299601e59cc7a64c1db370fea5c7461", "e002a815773bbd1599256e2774046ee76520c6c8"
    )  # fmt: skip
    bump, notes = _release(result.commit_message())
    assert bump == "minor"
    assert notes == {
        "Features": ["sync API spec 2026-11-06"],
        API_SECTION: [b.describe() for b in result.breaking],
    }
    # A documentation-only sync (chore, a hidden section) proposes no release on its own.
    assert _release("chore(spec): sync API spec 2026-11-06\n") == (None, {})


def test_release_please_config_keeps_chores_ci_and_tests_hidden() -> None:
    config = json.loads((REPO / "release-please-config.json").read_text("utf-8"))
    sections = {s["type"]: s for s in config["packages"]["."]["changelog-sections"]}
    assert sections["api"] == {"type": "api", "section": API_SECTION}
    assert not sections["feat"].get("hidden")
    for kind in ("chore", "ci", "test", "build", "refactor", "style"):
        assert sections[kind]["hidden"] is True, kind


def test_release_notes_list_every_breaking_change() -> None:
    many = [
        spec_sync.BreakingChange(f"GET /v3/thing-{i}/", "response", "a", "removed")
        for i in range(503)
    ]
    message = spec_sync.SyncResult(True, "", "2026-11-06", "feat", many).commit_message()
    assert _nested(message) == [f"api(spec): {b.describe()}" for b in many]


# Detection rules (DESIGN 3.1) -------------------------------------------------------------

OBJ: dict[str, Any] = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
STATUS: dict[str, Any] = {"type": "string", "enum": ["a", "b"]}


def _diff(old: Any, new: Any, *, request: bool = False) -> list[tuple[str, str, bool]]:
    out: list[spec_sync.Change] = []
    spec_sync.diff_schema(old, new, "body", request=request, out=out)
    return [(c.path, c.kind, c.breaking) for c in out]


@pytest.mark.parametrize("request_side", [True, False], ids=["request", "response"])
def test_counted_in_requests_and_responses(request_side: bool) -> None:
    def diff(old: Any, new: Any) -> list[tuple[str, str, bool]]:
        return _diff(old, new, request=request_side)

    # A type change, in either direction.
    assert diff({"type": "integer"}, {"type": "number"}) == [
        ("", "type changed from integer to number", True)
    ]
    assert diff({"type": "number"}, {"type": "integer"}) == [
        ("", "type changed from number to integer", True)
    ]
    assert diff({"type": "string"}, {"type": "object", "properties": {}}) == [("", OBJECT, True)]
    # A value that can now be null, however the document says it: counted in a response,
    # listed in a request (it only widens what a caller may send).
    for nullable in (
        {"type": "string", "nullable": True},
        {"type": ["string", "null"]},
        {"anyOf": [{"type": "string"}, {"type": "null"}]},
        {"oneOf": [{"type": "string"}, {"enum": [None]}]},
        {"allOf": [{"type": "string"}], "nullable": True},
    ):
        assert diff({"type": "string"}, nullable) == [("", NULL, not request_side)], nullable
    assert diff(STATUS, {**STATUS, "enum": ["a", "b", None]}) == [("", NULL, not request_side)]
    # A removed field or enum value, nested in objects and array items.
    assert diff(OBJ, {"type": "object", "properties": {}}) == [("a", "removed", True)]
    assert diff(STATUS, {**STATUS, "enum": ["a"]}) == [("", 'enum value "b" removed', True)]
    nested = {"type": "array", "items": {"type": "object", "properties": {"s": STATUS}}}
    narrowed = {
        "type": "array",
        "items": {"type": "object", "properties": {"s": {**STATUS, "enum": ["b"]}}},
    }
    assert diff(nested, narrowed) == [("[].s", 'enum value "a" removed', True)]  # fmt: skip
    # A union that loses a variant.
    two = {"oneOf": [OBJ, {**OBJ, "properties": {"b": {"type": "string"}}}]}
    assert diff(two, {"oneOf": [OBJ]}) == [("", "type changed: 1 oneOf variant(s) removed", True)]
    assert diff(two, OBJ) == [("", "type changed: 1 oneOf variant(s) removed", True)]
    assert diff({"oneOf": [{"type": "string"}, {"type": "integer"}]}, {"type": "string"}) == [
        ("", "type changed from integer or string to string", True)
    ]


@pytest.mark.parametrize("request_side", [True, False], ids=["request", "response"])
def test_a_string_format_with_its_own_type_is_a_type_change(request_side: bool) -> None:
    # The generated code types these strings as datetime, date, and bytes or a file.
    plain = {"type": "string"}
    for fmt in ("date-time", "date", "binary"):
        typed = {"type": "string", "format": fmt}
        assert _diff(plain, typed, request=request_side) == [
            ("", f"type changed from string to string ({fmt})", True)
        ]
        assert _diff(typed, plain, request=request_side) == [
            ("", f"type changed from string ({fmt}) to string", True)
        ]
    date = {"type": "string", "format": "date"}
    stamp = {"type": ["string", "null"], "format": "date-time"}
    assert _diff(date, stamp, request=request_side) == [
        ("", NULL, not request_side),
        ("", "type changed from string (date) to string (date-time)", True),
    ]
    listed = {"type": "array", "items": plain}
    assert _diff(listed, {**listed, "items": stamp}, request=request_side) == [
        ("[]", NULL, not request_side),
        ("[]", "type changed from string to string (date-time)", True),
    ]


@pytest.mark.parametrize("request_side", [True, False], ids=["request", "response"])
def test_a_schema_that_allows_any_value_is_a_type_change(request_side: bool) -> None:
    # Without a type the generated code types a value as ``object``.
    uuid = {"type": "string", "format": "uuid"}
    assert _diff(uuid, {"format": "uuid"}, request=request_side) == [
        ("", "type changed from string to any", True)
    ]
    assert _diff({}, {"type": "integer"}, request=request_side) == [
        ("", "type changed from any to integer", True)
    ]
    listed = {"type": "array", "items": uuid}
    assert _diff(listed, {"type": "array"}, request=request_side) == [
        ("[]", "type changed from string to any", True)
    ]
    # An untyped variant makes the union "any", and the variant it replaced is compared too.
    either = {"oneOf": [{"type": "string"}, {"type": "integer"}]}
    assert _diff(either, {"oneOf": [{"type": "string"}, {}]}, request=request_side) == [
        ("", "type changed from integer or string to any", True),
        ("(oneOf 2)", "type changed from integer to any", True),
    ]


def test_union_variants_are_compared_with_the_variant_they_became() -> None:
    a: dict[str, Any] = {"type": "object", "title": "A", "properties": {"kind": STATUS}}
    b: dict[str, Any] = {
        "type": "object",
        "properties": {"code": {"type": "string"}, "score": {"type": "number"}},
    }
    c: dict[str, Any] = {"type": "object", "properties": {"url": {"type": "string"}}}
    b2 = {**b, "properties": {**b["properties"], "code": {"type": "integer"}}}
    retyped = "type changed from string to integer"
    added = ("", "1 oneOf variant(s) added", False)
    # A variant added, wherever it goes, or removed hides no change in the others.
    assert _diff({"oneOf": [a, b]}, {"oneOf": [a, b2, c]}) == [
        ("(oneOf 2).code", retyped, True),
        added,
    ]
    assert _diff({"oneOf": [a, b]}, {"oneOf": [c, a, b2]}) == [
        ("(oneOf 3).code", retyped, True),
        added,
    ]
    assert _diff({"oneOf": [a, b, c]}, {"oneOf": [a, b2]}) == [
        ("(oneOf 2).code", retyped, True),
        ("", "type changed: 1 oneOf variant(s) removed", True),
    ]
    # A schema that becomes a union is compared with the variant it became.
    assert _diff(b, {"oneOf": [b2, c]}) == [("(oneOf 1).code", retyped, True), added]
    assert _diff({"anyOf": [b, c]}, b2) == [
        ("code", retyped, True),
        ("", "type changed: 1 anyOf variant(s) removed", True),
    ]
    # A variant of a new type changes the union's type and still compares the others.
    assert _diff({"oneOf": [a, b]}, {"oneOf": [a, b2, {"type": "string"}]}) == [
        ("", "type changed from object to object or string", True),
        ("(oneOf 2).code", retyped, True),
        added,
    ]
    # Variants in another order are the same union.
    assert _diff({"oneOf": [a, b]}, {"oneOf": [b, a]}) == [("", "oneOf variants reordered", False)]
    # A variant keeps its position when a null variant comes before it.
    assert _diff({"anyOf": [{"type": "null"}, a, b]}, {"anyOf": [{"type": "null"}, a, b2]}) == [
        ("(anyOf 3).code", retyped, True)
    ]


def test_a_field_the_union_requires_is_required_in_each_variant() -> None:
    a: dict[str, Any] = {"type": "object", "properties": {"kind": STATUS, "code": STATUS}}
    b: dict[str, Any] = {"type": "object", "properties": {"kind": STATUS, "url": STATUS}}
    gone = "no longer always present"
    assert _diff({"oneOf": [a, b], "required": ["kind"]}, {"oneOf": [a, b]}) == [
        ("(oneOf 1).kind", gone, True),
        ("(oneOf 2).kind", gone, True),
    ]
    assert _diff({"oneOf": [a, b]}, {"oneOf": [a, b], "required": ["kind"]}, request=True) == [
        ("(oneOf 1).kind", "now required", True),
        ("(oneOf 2).kind", "now required", True),
    ]
    # One variant and null: the union's list adds to the variant's own, never replaces it.
    optional = {"anyOf": [{**a, "required": ["code"]}, {"type": "null"}], "required": ["kind"]}
    assert _diff(optional, {**optional, "anyOf": [a, {"type": "null"}]}) == [("code", gone, True)]


def test_a_variant_title_names_its_generated_type() -> None:
    a: dict[str, Any] = {"type": "object", "title": "Selected items", "properties": {"s": STATUS}}
    b: dict[str, Any] = {"type": "object", "title": "All items", "properties": {"all": {}}}
    assert _diff({"oneOf": [a, b]}, {"oneOf": [{**a, "title": "Chosen items"}, b]}) == [
        ("(oneOf 1)", "variant type renamed from SelectedItems to ChosenItems", False)
    ]
    assert _diff({"oneOf": [a, b]}, {"oneOf": [{**a, "title": None}, b]}) == [
        ("(oneOf 1)", "variant type renamed from SelectedItems to a numbered name", False)
    ]
    # The same generated name, or a title outside a union, is documentation.
    assert _diff({"oneOf": [a, b]}, {"oneOf": [{**a, "title": "Selected Items"}, b]}) == []
    assert _diff(a, {**a, "title": "Chosen items"}) == []


def test_required_counts_where_it_narrows_what_a_caller_sends_or_gets() -> None:
    optional = {**OBJ, "required": []}
    # A request field that is newly required, or new and required, counts.
    assert _diff(optional, OBJ, request=True) == [("a", "now required", True)]
    added = {"type": "object", "properties": {**OBJ["properties"], "b": {"type": "string"}}}
    assert _diff(optional, {**added, "required": ["b"]}, request=True) == [
        ("b", "added (required)", True)
    ]
    assert _diff(optional, added, request=True) == [("b", "added", False)]
    assert _diff(OBJ, optional, request=True) == [("a", "no longer required", False)]
    # A response field that may now be missing counts; one always present is listed.
    assert _diff(OBJ, optional) == [("a", "no longer always present", True)]
    assert _diff(optional, OBJ) == [("a", "now always present", False)]


def test_listed_but_not_counted() -> None:
    assert _diff(STATUS, {**STATUS, "enum": ["a", "b", "c"]}) == [
        ("", 'enum values added ["c"]', False)
    ]
    assert _diff({"type": "string"}, STATUS) == [("", 'now limited to ["a", "b"]', False)]
    assert _diff(STATUS, {"type": "string"}) == [("", "no longer limited to fixed values", False)]
    assert _diff({"type": "string", "nullable": True}, {"type": "string"}, request=True) == [
        ("", "no longer accepts null", False)
    ]
    assert _diff({"type": "string"}, {"type": "string", "format": "uuid"}) == [
        ("", "other constraints changed (format, pattern, limits or default)", False)
    ]
    assert _diff({"oneOf": [OBJ]}, {"oneOf": [OBJ, {**OBJ, "title": "B", "properties": {}}]}) == [
        ("", "1 oneOf variant(s) added", False)
    ]


def test_an_optional_value_reads_as_nullable_not_as_its_fields_removed() -> None:
    assert _diff(OBJ, {"anyOf": [OBJ, {"type": "null"}]}) == [("", NULL, True)]
    assert _diff(OBJ, {"oneOf": [OBJ, {"enum": [None]}], "description": "or null"}) == [
        ("", NULL, True)
    ]
    assert _diff({"anyOf": [OBJ, {"type": "null"}]}, OBJ) == [("", "can no longer be null", False)]


def test_an_enum_behind_all_of_is_compared() -> None:
    assert _diff({"allOf": [STATUS]}, {"allOf": [{**STATUS, "enum": ["a"]}]}) == [
        ("", 'enum value "b" removed', True)
    ]


def test_documentation_never_counts_but_a_field_named_like_it_does() -> None:
    documented = {
        **OBJ,
        "description": "now documented",
        "title": "Thing",
        "example": {"a": "z"},
        "x-codeSamples": [],
    }
    assert _diff(OBJ, documented) == []
    fields = {"type": "object", "properties": {"description": {"type": "string"}, "tags": {}}}
    assert _diff(fields, {"type": "object", "properties": {"tags": {}}}) == [
        ("description", "removed", True)
    ]
    assert _diff(
        {"type": "object", "properties": {"title": {"type": "string"}}},
        {"type": "object", "properties": {"title": {"type": "integer"}}},
    ) == [("title", "type changed from string to integer", True)]


def _op(*parameters: Any, responses: Any = None, body: Any = None) -> dict[str, Any]:
    op: dict[str, Any] = {"parameters": list(parameters), "responses": responses or {}}
    if body is not None:
        op["requestBody"] = {"content": {"application/json": {"schema": body}}}
    return op


def _json(schema: Any) -> dict[str, Any]:
    return {"description": "ok", "content": {"application/json": {"schema": schema}}}


def test_parameters() -> None:
    limit = {"name": "limit", "in": "query", "schema": {"type": "integer"}}

    def changes(old: Any, new: Any) -> list[tuple[str, str, str, bool]]:
        found = spec_sync.describe_change({}, old, {}, new)
        return [(c.where, c.path, c.kind, c.breaking) for c in found]

    required_null = {**limit, "required": True, "schema": {"type": "integer", "nullable": True}}
    assert changes(_op(limit), _op(required_null)) == [
        ("query", "limit", "now required", True),
        ("query", "limit", NULL, False),
    ]
    assert changes(_op({**limit, "required": True}), _op(limit)) == [
        ("query", "limit", "no longer required", False)
    ]
    assert changes(_op(limit), _op({**limit, "schema": {"type": "string"}})) == [
        ("query", "limit", "type changed from integer to string", True)
    ]
    assert changes(_op(limit), _op({**limit, "name": "page"})) == [
        ("query", "limit", "removed", True),
        ("query", "page", "added", False),
    ]
    assert changes(_op(), _op({**limit, "required": True})) == [
        ("query", "limit", "added (required)", True)
    ]
    ids = {"name": "ids", "in": "query", "schema": {"type": "array", "items": STATUS}}
    narrowed = {**ids, "schema": {"type": "array", "items": {**STATUS, "enum": ["a"]}}}
    assert changes(_op(ids), _op(narrowed)) == [("query", "ids[]", 'enum value "b" removed', True)]
    # The summary and the release notes name the parameter and its location.
    removed = spec_sync.describe_change({}, _op(limit), {}, _op())
    assert [c.text() for c in removed] == ["query parameter `limit`: removed"]


def test_every_success_response_is_compared_and_reported_once() -> None:
    gone = {"type": "object", "properties": {}}
    old = _op(responses={"200": _json(OBJ), "202": _json(OBJ), "400": _json(OBJ)})
    both = _op(responses={"200": _json(gone), "202": _json(gone), "400": _json(gone)})
    found = spec_sync.describe_change({}, old, {}, both)
    assert [(c.where, c.path, c.kind) for c in found] == [("response", "a", "removed")]
    only_202 = _op(responses={"200": _json(OBJ), "202": _json(gone)})
    found = spec_sync.describe_change({}, old, {}, only_202)
    assert [(c.path, c.kind) for c in found] == [("a", "removed")]


def test_a_success_status_only_one_side_has_changes_the_result() -> None:
    # The method returns every 2xx body, and None when a 2xx response has no body.
    job = {"type": "object", "properties": {"job_id": {"type": "string"}}}
    one = {"200": _json(OBJ)}
    no_body = {"204": {"description": "No content"}}

    def changes(old: Any, new: Any) -> list[tuple[str, bool]]:
        found = spec_sync.describe_change({}, _op(responses=old), {}, _op(responses=new))
        return [(c.kind, c.breaking) for c in found]

    assert changes(one, {**one, **no_body}) == [("can now be null (status 204 has no body)", True)]
    assert changes({**one, **no_body}, one) == [
        ("can no longer be null (status 204 removed)", False)
    ]
    two = {**one, "202": _json(job)}
    assert changes(one, two) == [("status 202 added with another body", False)]
    removed = "type changed: status 202 removed, and no other status returns its body"
    assert changes(two, one) == [(removed, True)]
    # The same body under one more or one less status changes no type.
    same = {**one, "202": _json(OBJ)}
    assert changes(one, same) == [("status 202 added", False)]
    assert changes(same, one) == [("status 202 removed", False)]
    # A status that loses its body is removed with it and added without one, and the
    # reverse; with no body left, the method returns None.
    empty = {"200": no_body["204"]}
    assert changes(one, empty) == [
        ("can now be null (status 200 lost its body)", True),
        ("type changed: status 200 lost its body, and no other status returns its body", True),
    ]
    assert changes(empty, one) == [("can no longer be null (status 200 now has a body)", False)]
    found = spec_sync.describe_change({}, _op(responses=one), {}, _op(responses=no_body))
    assert [c.code for c in found] == ["can now be null", "type object -> null"]


def test_a_body_that_appears_is_compared_field_by_field() -> None:
    optional = {**OBJ, "required": []}
    found = spec_sync.describe_change({}, _op(), {}, _op(body=optional))
    assert [(c.where, c.path, c.kind, c.breaking) for c in found] == [
        ("request body", "a", "added", False)
    ]


def test_a_request_body_that_becomes_required_counts() -> None:
    old = _op(body=OBJ)
    new = {**old, "requestBody": {**old["requestBody"], "required": True}}
    found = spec_sync.describe_change({}, old, {}, new)
    assert [(c.text(), c.breaking, c.code) for c in found] == [
        ("request body: now required", True, "body now required")
    ]


def test_references_are_followed() -> None:
    doc = {"components": {"schemas": {"Obj": OBJ}}}
    new_doc = {"components": {"schemas": {"Obj": {**OBJ, "properties": {}}}}}
    ref = {"$ref": "#/components/schemas/Obj"}
    op = _op(responses={"200": _json({"type": "array", "items": ref})}, body=ref)
    found = spec_sync.describe_change(doc, op, new_doc, op)
    assert [(c.where, c.path, c.kind, c.breaking) for c in found] == [
        ("request body", "a", "removed", True),
        ("response", "[].a", "removed", True),
    ]


# Commit type ------------------------------------------------------------------------------

OP = "/programmatic/resend-otp/"


def _account_sync(openapi: pathlib.Path, change: Any) -> spec_sync.SyncResult:
    spec = json.loads((openapi / "account.json").read_text("utf-8"))
    change(spec)
    return _sync(openapi, {"account.json": json.dumps(spec).encode()})


def _response(spec: Any) -> Any:
    return spec["paths"][OP]["post"]["responses"]["200"]["content"]["application/json"]["schema"]


@pytest.mark.parametrize(
    ("change", "commit_type"),
    [
        (lambda s: s["paths"][OP]["post"].update(description="Reworded."), "chore"),
        (lambda s: s["paths"][OP]["post"].update({"x-codeSamples": []}), "chore"),
        (lambda s: s["info"].update(version="9.9.9"), "chore"),
        (lambda s: s["tags"].append({"name": "New tag"}), "chore"),
        (lambda s: _response(s).update(description="Reworded."), "chore"),
        (lambda s: _response(s)["properties"].update(description={"type": "string"}), "feat"),
        (lambda s: _response(s)["properties"].update(extra={"type": "string"}), "feat"),
        (lambda s: s["paths"][OP]["post"].update(deprecated=True), "feat"),
        (lambda s: s["paths"][OP]["post"]["x-didit-sdk"].update(method="resend"), "feat"),
    ],
    ids=[
        "description",
        "code samples",
        "info",
        "tags",
        "schema description",
        "field named description",
        "new field",
        "deprecated",
        "rename",
    ],
)
def test_feat_when_a_caller_can_observe_it_and_chore_for_documentation(
    openapi: pathlib.Path, change: Any, commit_type: str
) -> None:
    result = _account_sync(openapi, change)
    assert result.changed
    assert result.commit_type == commit_type
    assert result.breaking == []
    assert result.commit_message() == f"{commit_type}(spec): sync API spec 2026-11-06\n"


def _batch_delete_variant(spec: Any) -> Any:
    """The inline oneOf variant named "Selected transactions" (its type is named after it)."""
    path = "/v3/organization/{organization_id}/application/{application_id}/transactions/delete/"
    body = spec["paths"][path]["delete"]["requestBody"]["content"]["application/json"]
    variant = body["schema"]["oneOf"][0]
    assert variant["title"] == "Selected transactions"
    return variant


@pytest.mark.parametrize(
    ("change", "commit_type"),
    [
        (lambda s: _batch_delete_variant(s).update(title="Selected entries"), "feat"),
        (lambda s: _batch_delete_variant(s).update(title="Selected Transactions"), "chore"),
        (
            lambda s: s["components"]["schemas"]["TransactionVerificationSessionAction"].update(
                title="Renamed"
            ),
            "chore",
        ),
    ],
    ids=["renames the type", "same type name", "component title"],
)
def test_a_variant_title_that_names_a_type_is_feat(
    openapi: pathlib.Path, change: Any, commit_type: str
) -> None:
    spec = json.loads((openapi / "verification.json").read_text("utf-8"))
    change(spec)
    result = _sync(openapi, {"verification.json": json.dumps(spec).encode()})
    assert result.commit_type == commit_type
    assert result.breaking == []
    renamed = "variant type renamed from SelectedTransactions to SelectedEntries"
    assert (renamed in result.summary) == (commit_type == "feat")


def test_a_new_webhook_event_is_feat(openapi: pathlib.Path) -> None:
    spec = json.loads((openapi / "verification.json").read_text("utf-8"))
    spec["x-webhooks"]["synthetic.event"] = spec["x-webhooks"]["status.updated"]
    result = _sync(openapi, {"verification.json": json.dumps(spec).encode()})
    assert result.commit_type == "feat"


def test_upstream_adopting_an_overlay_entry_unchanged_is_chore(openapi: pathlib.Path) -> None:
    key = f"account POST {OP}"
    spec = json.loads((openapi / "account.json").read_text("utf-8"))
    naming = spec["paths"][OP]["post"].pop("x-didit-sdk")
    (openapi / "account.json").write_text(json.dumps(spec), "utf-8")
    overlay = json.loads((openapi / "overlay.json").read_text("utf-8"))
    overlay["operations"][key] = naming
    (openapi / "overlay.json").write_text(json.dumps(overlay, indent=1), "utf-8")
    spec["paths"][OP]["post"]["x-didit-sdk"] = naming
    result = _sync(openapi, {"account.json": json.dumps(spec).encode()})
    assert result.commit_type == "chore"
    assert key not in json.loads((openapi / "overlay.json").read_text("utf-8"))["operations"]


# The Authentication document ---------------------------------------------------------------


def _authentication(openapi: pathlib.Path) -> Any:
    return json.loads((openapi / "authentication.json").read_text("utf-8"))


def test_a_removed_authentication_operation_is_breaking_and_never_deprecated(
    openapi: pathlib.Path,
) -> None:
    before = (openapi / "deprecated-operations.json").read_bytes()
    spec = _authentication(openapi)
    del spec["paths"]["/session/"]["delete"]
    result = _sync(openapi, {"authentication.json": json.dumps(spec).encode()})
    assert result.commit_type == "feat"
    assert [b.describe() for b in result.breaking] == [
        "`authentication DELETE /session/`: operation removed (`authentication.revoke_session`)"
    ]
    assert "- `authentication.revoke_session` was removed: remove it" in _section(
        result.summary, "Authentication module"
    )
    # The module is hand-written: nothing is generated or kept as deprecated for it.
    assert (openapi / "deprecated-operations.json").read_bytes() == before


def test_a_renamed_authentication_method_names_the_module_change(openapi: pathlib.Path) -> None:
    spec = _authentication(openapi)
    naming = spec["paths"]["/token/"]["post"]["x-didit-sdk"]
    naming["variants"][1]["method"] = "refresh_tokens"
    result = _sync(openapi, {"authentication.json": json.dumps(spec).encode()})
    assert result.commit_type == "feat"
    assert result.breaking == []
    module = _section(result.summary, "Authentication module")
    assert "- `authentication.refresh_tokens` is new: add it" in module
    assert "- `authentication.refresh` was removed: remove it" in module
    assert "## Renamed methods (0)" in result.summary


def test_authentication_documentation_change_is_chore(openapi: pathlib.Path) -> None:
    spec = _authentication(openapi)
    spec["paths"]["/session/"]["get"]["description"] = "Reworded."
    result = _sync(openapi, {"authentication.json": json.dumps(spec).encode()})
    assert result.commit_type == "chore"
    assert "## Authentication module" not in result.summary


def test_the_sync_downloads_the_authentication_document() -> None:
    assert spec_sync.UPSTREAM["authentication.json"] == (
        "https://docs.didit.me/openapi-authentication.json"
    )
    source = json.loads((REPO / "openapi" / "SOURCE.json").read_text("utf-8"))
    data = (REPO / "openapi" / "authentication.json").read_bytes()
    assert source["authentication.json"]["url"] == spec_sync.UPSTREAM["authentication.json"]
    assert source["authentication.json"]["sha256"] == hashlib.sha256(data).hexdigest()


# A draft sync pull request after a green sync ----------------------------------------------
# create-pull-request sets `draft` only when it opens the pull request, and the bot holds a draft
# sync, so a draft left by a failed sync stayed held after later green syncs (#201, 29 Nov to
# 9 Dec 2026). .github/scripts/spec-sync-ready.sh clears it. The stand-in `gh` replays the shapes
# of the responses GitHub gave on 10 Dec 2026 to the script's own commands, with a fictional
# repository, pull requests and actors; it logs every call and acts out only `gh pr ready`.

READY_SCRIPT = REPO / ".github" / "scripts" / "spec-sync-ready.sh"
GH_STUB = """
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
if args[:2] == ["pr", "ready"]:
    sys.exit(0)
for call in json.load(open(os.environ["GH_FIXTURE"])):
    if call["args"] == args:
        sys.stdout.write(call["stdout"])
        sys.stderr.write(call["stderr"])
        sys.exit(call["exit"])
sys.stderr.write("no recorded response for: gh " + " ".join(args) + "\\n")
sys.exit(99)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on ubuntu-latest only")
@pytest.mark.skipif(shutil.which("jq") is None, reason="the script needs jq, as on ubuntu-latest")
@pytest.mark.parametrize(
    ("number", "exit_code", "calls", "damaged_page"),
    [
        # opened as a draft by a failed sync, never converted
        ("101", 0, ["pr view", "api --paginate", "pr ready"], None),
        ("102", 0, ["pr view"], None),  # already ready
        # converted to a draft by a maintainer (on the timeline's second page)
        ("103", 0, ["pr view", "api --paginate"], None),
        # opened as a draft by a maintainer, never converted
        ("104", 0, ["pr view", "api --paginate"], None),
        ("105", 1, ["pr view"], None),  # the draft lookup fails
        # a draft from the sync, and the timeline lookup fails
        ("106", 1, ["pr view", "api --paginate"], None),
        ("107", 0, ["pr view", "api --paginate", "pr ready"], None),  # token owner, Actions marker
        ("108", 0, ["pr view", "api --paginate"], None),  # marked, later held by a maintainer
        ("109", 0, ["pr view", "api --paginate", "pr ready"], None),  # valid empty timeline
        ("110", 0, ["pr view", "api --paginate"], None),  # maintainer applied the marker label
        ("101", 1, ["pr view", "api --paginate"], ""),
        ("101", 1, ["pr view", "api --paginate"], "{}"),
        ("101", 1, ["pr view", "api --paginate"], "[]{}"),
    ],
)
def test_a_green_sync_marks_only_a_draft_from_a_failed_sync_ready(
    tmp_path: pathlib.Path, number: str, exit_code: int, calls: list[str], damaged_page: str | None
) -> None:
    repository = "example-org/sdk-sample"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh.py").write_text(GH_STUB, "utf-8")
    gh = bin_dir / "gh"
    gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir / "gh.py"}" "$@"\n', "utf-8")
    gh.chmod(0o755)
    fixture = FIXTURES / "spec-sync-ready-gh.json"
    if damaged_page is not None:
        calls_to_replay = json.loads(fixture.read_text("utf-8"))
        timeline = next(call for call in calls_to_replay if call["args"][0] == "api")
        timeline["stdout"] = damaged_page
        fixture = tmp_path / "damaged.json"
        fixture.write_text(json.dumps(calls_to_replay), "utf-8")
    log = tmp_path / "gh.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": repository,
        "GH_FIXTURE": str(fixture),
        "GH_LOG": str(log),
    }
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, str(READY_SCRIPT), number], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert "no recorded response" not in result.stderr
    made = log.read_text("utf-8").splitlines()
    assert [" ".join(call.split(" ")[:2]) for call in made] == calls
    assert [c for c in made if c.startswith("pr ready")] == (
        [f"pr ready {number} --repo {repository}"] if "pr ready" in calls else []
    )


def test_the_sync_runs_the_ready_step_only_after_passing_checks() -> None:
    workflow = (REPO / ".github" / "workflows" / "spec-sync.yml").read_text("utf-8")
    steps = {chunk.split("\n", 1)[0]: chunk for chunk in workflow.split("\n      - name: ")[1:]}
    names = list(steps)
    assert "id: pr\n" in steps["Open or update the spec sync pull request"]
    marker = steps["Record the draft created by this sync"]
    assert "steps.pr.outputs.pull-request-operation == 'created'" in marker
    assert "steps.checks.outputs.failed == 'true'" in marker
    assert "GH_TOKEN: ${{ github.token }}" in marker
    assert (
        'gh pr edit "$NUMBER" --repo "$GITHUB_REPOSITORY" --add-label spec-sync-created-draft'
        in marker
    )
    ready = steps["Mark the pull request ready once its checks pass"]
    assert (
        "if: steps.sync.outputs.changed == 'true' && steps.checks.outputs.failed == 'false'"
        " && steps.pr.outputs.pull-request-number != ''\n"
    ) in ready
    assert 'run: bash .github/scripts/spec-sync-ready.sh "$NUMBER"' in ready
    assert (
        names.index("Open or update the spec sync pull request")
        < names.index("Mark the pull request ready once its checks pass")
        < names.index("Fail the run when a check failed")
    )


UV_CHECKS_STUB = """
import os, pathlib, sys, time

args = sys.argv[1:]
assert args and args[0] == "run", args
idx = 1
if idx < len(args) and args[idx] == "--no-sync":
    idx += 1
cmd = args[idx:]
tool = cmd[0]
state = pathlib.Path(os.environ["UV_STATE"])
runner_temp = pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()

if tool == "ruff":
    label = f"ruff-{cmd[1]}"
else:
    label = tool

if tool == "mypy":
    assert "--cache-dir" in cmd, cmd
    cache_dir = pathlib.Path(cmd[cmd.index("--cache-dir") + 1]).resolve()
    assert cache_dir.is_relative_to(runner_temp), cache_dir
elif tool == "pytest":
    assert "-m" in cmd and cmd[cmd.index("-m") + 1] == "not live", cmd
    assert "-n" in cmd and cmd[cmd.index("-n") + 1] == "2", cmd

(state / f"{label}.started").write_text("started\\n", "utf-8")

parallel = ("mypy", "pyright", "pytest")
if tool in parallel:
    deadline = time.monotonic() + 5.0
    while not all((state / f"{name}.started").exists() for name in parallel):
        if time.monotonic() > deadline:
            sys.stderr.write(f"{tool}: timed out waiting for parallel checks to start\\n")
            sys.exit(98)
        time.sleep(0.01)
    if tool != os.environ.get("FAIL_CHECK"):
        time.sleep(0.05)

sys.stdout.write(f"{label} line 1\\n")
sys.stderr.write(f"{label} line 2\\n")
(state / f"{label}.finished").write_text("finished\\n", "utf-8")
sys.exit(1 if tool == os.environ.get("FAIL_CHECK") else 0)
"""


def _extract_checks_script(workflow: str) -> str:
    steps = {chunk.split("\n", 1)[0]: chunk for chunk in workflow.split("\n      - name: ")[1:]}
    step = steps["Regenerate the SDK and run the checks"]
    _, body = step.split("\n        run: |\n", 1)
    return textwrap.dedent(body)


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on ubuntu-latest only")
@pytest.mark.parametrize("fail_check", [None, "mypy", "pyright", "pytest"])
def test_parallel_spec_sync_checks_capture_failures_in_order_and_keep_draft(
    tmp_path: pathlib.Path, fail_check: str | None
) -> None:
    workflow = (REPO / ".github" / "workflows" / "spec-sync.yml").read_text("utf-8")
    steps = {chunk.split("\n", 1)[0]: chunk for chunk in workflow.split("\n      - name: ")[1:]}
    assert (
        "draft: ${{ steps.checks.outputs.failed == 'true' }}"
        in steps["Open or update the spec sync pull request"]
    )
    assert "if: steps.checks.outputs.failed == 'true'" in steps["Fail the run when a check failed"]

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv.py").write_text(UV_CHECKS_STUB, "utf-8")
    uv_stub = bin_dir / "uv"
    uv_stub.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir / "uv.py"}" "$@"\n', "utf-8")
    uv_stub.chmod(0o755)

    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    checks_md = runner_temp / "checks.md"
    github_output = tmp_path / "github_output"
    script_path = tmp_path / "checks.sh"
    script_path.write_text(_extract_checks_script(workflow), "utf-8")

    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(runner_temp),
        "CHECKS": str(checks_md),
        "GITHUB_OUTPUT": str(github_output),
        "GITHUB_RUN_ID": "12345",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "example-org/sdk-sample",
        "UV_STATE": str(state),
        "FAIL_CHECK": fail_check or "",
    }
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", str(script_path)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout

    expected_labels = ("python", "ruff-check", "ruff-format", "mypy", "pyright", "pytest")
    for label in expected_labels:
        assert (state / f"{label}.finished").exists(), f"{label} did not finish"

    expected_failed = "true" if fail_check is not None else "false"
    assert github_output.read_text("utf-8").splitlines() == [f"failed={expected_failed}"]

    check_names = [
        ("python", "Regenerate (codegen/generate.py)"),
        ("ruff-check", "ruff check"),
        ("ruff-format", "ruff format --check"),
        ("mypy", "mypy --strict"),
        ("pyright", "pyright"),
        ("pytest", "pytest"),
    ]
    expected_checklist = [
        f"- [ ] {name}: **failed**, see the workflow run"
        if label == fail_check
        else f"- [x] {name}"
        for label, name in check_names
    ]
    assert checks_md.read_text("utf-8") == (
        "\n## Checks\n\n" + "\n".join(expected_checklist) + "\n\nOpened by [spec sync run 12345]"
        "(https://github.com/example-org/sdk-sample/actions/runs/12345).\n"
        "Generated code comes from codegen/ and openapi/; do not edit it by hand.\n"
    )

    groups = re.findall(r"::group::([^\n]+)\n(.*?)::endgroup::", result.stdout, re.DOTALL)
    assert [name for name, _ in groups] == [name for _, name in check_names]
    for (label, name), (_, body) in zip(check_names, groups, strict=True):
        assert f"{label} line 1\n" in body
        assert f"{label} line 2\n" in body
        if label == fail_check:
            assert f"::error::{name} failed\n" in body
        else:
            assert "::error::" not in body

    assert list(runner_temp.glob("spec-sync-checks.*")) == []


# Command line ----------------------------------------------------------------------------------


def test_cli_writes_the_type_and_the_commit_message(
    monkeypatch: pytest.MonkeyPatch, openapi: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    upstream = tmp_path / "upstream"
    shutil.copytree(openapi, upstream)
    spec = json.loads((upstream / "verification.json").read_text("utf-8"))
    del spec["paths"]["/v3/billing/balance/"]
    (upstream / "verification.json").write_text(json.dumps(spec), "utf-8")
    output, message = tmp_path / "github_output", tmp_path / "message.txt"
    version = openapi.parent / "src" / "didit" / "_version.py"
    version.parent.mkdir(parents=True)
    version.write_text('__version__ = "1.1.0"\n', "utf-8")
    monkeypatch.setattr(spec_sync, "REPO", openapi.parent)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    args = ["--from-dir", str(upstream), "--commit-message", str(message)]
    assert spec_sync.main(args) == 0
    outputs = dict(line.split("=", 1) for line in output.read_text("utf-8").splitlines())
    assert outputs["changed"] == "true"
    assert outputs["type"] == "feat"
    assert message.read_text("utf-8") == (
        f"feat(spec): sync API spec {outputs['date']}\n\nBEGIN_NESTED_COMMIT\n"
        "api(spec): `GET /v3/billing/balance/`: operation removed; `billing.retrieve_balance` "
        "stays as a deprecated method until version 1.2.0\n"
        "END_NESTED_COMMIT\n"
    )
