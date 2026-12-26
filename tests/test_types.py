"""Every generated type imports and builds (models are built lazily, so check them all)."""

from __future__ import annotations

import importlib
import pkgutil
import subprocess
import sys

import pydantic
import pytest

import didit
import didit.resources
import didit.types


def test_every_exported_type_resolves_and_builds() -> None:
    assert len(didit.types.__all__) > 800
    models = 0
    for name in didit.types.__all__:
        value = getattr(didit.types, name)
        if isinstance(value, type) and issubclass(value, pydantic.BaseModel):
            # Response models: building the schema resolves every annotation.
            value.model_rebuild(force=True)
            pydantic.TypeAdapter(value).json_schema()
            models += 1
        else:
            # Request TypedDicts and aliases only need to be importable.
            assert value is not None
    assert models > 500
    assert "SessionsCreateResponse" in dir(didit.types)
    with pytest.raises(AttributeError):
        getattr(didit.types, "NoSuchType")  # noqa: B009


def test_every_generated_module_imports() -> None:
    for package in (didit.types, didit.resources):
        for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
            importlib.import_module(info.name)


def test_old_and_new_import_paths_give_the_same_type() -> None:
    from didit import types as didit_types
    from didit.types.cases.links.create_params import CasesLinksCreateParams as via_operation
    from didit.types.components.cases_links_create_params import (
        CasesLinksCreateParams as via_component,
    )

    assert via_operation is via_component is didit_types.CasesLinksCreateParams


def test_import_is_light() -> None:
    code = (
        "import sys, didit; "
        "loaded = [m for m in sys.modules if m.startswith(('didit.resources.', 'didit.types.'))]; "
        "print(len(loaded), 'cryptography' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.split()
    # Only the SessionDecision component the webhook events reuse is loaded up front, with the dozen
    # component models it references; the other ~700 generated modules stay unloaded.
    assert int(out[0]) < 20
    assert out[1] == "False"


def test_sessions_create_avoids_importing_session_decision_and_resolves_hints() -> None:
    """In a fresh process, sync/async sessions.create and typing.get_type_hints stay lazy."""
    code = """
import asyncio
import sys
import typing

import httpx

import didit
from didit.resources.sessions import AsyncSessions, Sessions

SESSION_BODY = {
    "session_id": "11111111-1111-4111-8111-111111111111",
    "session_number": 1,
    "session_token": "tok_test",
    "url": "https://verify.didit.me/session/tok_test",
    "workflow_id": "w-1",
    "status": "Not Started",
}

def handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(201, json=SESSION_BODY)

assert "didit.types.components.session_decision" not in sys.modules

client = didit.Didit(
    api_key="test-key",
    http_client=httpx.Client(transport=httpx.MockTransport(handler)),
)
created = client.sessions.create(workflow_id="w-1")
assert type(created).__name__ == "SessionsCreateResponse"
assert created.session_id == SESSION_BODY["session_id"]
assert "didit.types.components.session_decision" not in sys.modules

raw = client.sessions.with_raw_response.create(workflow_id="w-1")
assert type(raw.parse()).__name__ == "SessionsCreateResponse"
with client.sessions.with_streaming_response.create(workflow_id="w-1") as streamed:
    assert type(streamed.parse()).__name__ == "SessionsCreateResponse"
assert "didit.types.components.session_decision" not in sys.modules

async def run_async() -> None:
    aclient = didit.AsyncDidit(
        api_key="test-key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    acreated = await aclient.sessions.create(workflow_id="w-1")
    assert type(acreated).__name__ == "SessionsCreateResponse"
    araw = await aclient.sessions.with_raw_response.create(workflow_id="w-1")
    assert type(await araw.parse()).__name__ == "SessionsCreateResponse"
    async with aclient.sessions.with_streaming_response.create(workflow_id="w-1") as astreamed:
        assert type(await astreamed.parse()).__name__ == "SessionsCreateResponse"

asyncio.run(run_async())
assert "didit.types.components.session_decision" not in sys.modules

for target in (Sessions.create, AsyncSessions.create, client.sessions.with_raw_response.create):
    hints = typing.get_type_hints(target)
    assert hints["return"] is type(created)

assert "didit.types.components.session_decision" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_generated_sync_and_async_response_forms_and_type_hints_in_fresh_process() -> None:
    """Every generated response form (single, paginated union, status map, union, list, bytes,
    None) works for both sync and async clients and resolves via typing.get_type_hints in a fresh
    process without eagerly importing SessionDecision."""
    code = """
import asyncio
import sys
import typing

import httpx

import didit
from didit._pagination import AsyncPage, AsyncPaginator, SyncPage
from didit.resources.cases.checklist import AsyncCasesChecklist, CasesChecklist
from didit.resources.cases.notes import AsyncCasesNotes, CasesNotes
from didit.resources.networks import AsyncNetworks, Networks
from didit.resources.sessions import AsyncSessions, Sessions

ORG_ID = "0b5e8d2c-0000-4000-8000-0000000000aa"
APP_ID = "0b5e8d2c-0000-4000-8000-0000000000bb"

SESSION_CREATE = {
    "session_id": "11111111-1111-4111-8111-111111111111",
    "session_number": 1,
    "session_token": "tok_test",
    "url": "https://verify.didit.me/session/tok_test",
    "workflow_id": "w-1",
    "status": "Not Started",
}
SESSIONS_PAGE = {
    "count": 2,
    "next": None,
    "previous": None,
    "results": [
        {
            "session_id": "11111111-1111-4111-8111-111111111111",
            "session_kind": "user",
            "session_number": 1,
            "session_url": "https://verify.didit.me/session/u1",
            "status": "Approved",
            "vendor_data": "u-1",
            "created_at": "2026-01-01T00:00:00Z",
            "workflow_id": "w-1",
        },
        {
            "session_id": "22222222-2222-4222-8222-222222222222",
            "session_kind": "business",
            "session_number": 2,
            "status": "Approved",
            "vendor_data": "b-1",
            "created_at": "2026-01-01T00:00:00Z",
            "workflow_id": "w-2",
            "workflow_type": "kyb",
            "workflow_label": "KYB",
            "company_name": "Acme",
            "registration_number": "123",
            "country": "ESP",
        },
    ],
}
BATCH_DELETE_200 = {"results": []}
BATCH_DELETE_202 = {"job_id": "job-1", "status": "PENDING", "total": 10, "processed": 0}
TIMELINE_BODY = {"results": [], "next_cursor": None}
CHECKLIST_BODY = [
    {
        "uuid": "00000000-0000-4000-8000-000000000004",
        "label": "Check ID",
        "is_completed": True,
        "completed_by": "reviewer@example.com",
        "completed_at": "2026-01-01T00:00:00Z",
        "order": 1,
    }
]

def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if request.method == "POST" and path == "/v3/session/":
        return httpx.Response(201, json=SESSION_CREATE)
    if request.method == "GET" and path == "/v3/sessions/":
        return httpx.Response(200, json=SESSIONS_PAGE)
    if request.method == "POST" and path == "/v3/sessions/delete/":
        if request.headers.get("x-test-mode") == "async-job":
            return httpx.Response(202, json=BATCH_DELETE_202)
        return httpx.Response(200, json=BATCH_DELETE_200)
    if request.method == "GET" and path.endswith("/generate-pdf/"):
        return httpx.Response(200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"})
    if request.method == "GET" and path.endswith("/timeline/"):
        return httpx.Response(200, json=TIMELINE_BODY)
    if request.method == "GET" and path.endswith("/checklist/"):
        return httpx.Response(200, json=CHECKLIST_BODY)
    if request.method == "DELETE" and "/notes/" in path:
        return httpx.Response(204)
    raise AssertionError(f"Unexpected {request.method} {path}")

client = didit.Didit(
    api_key="test-key",
    organization_id=ORG_ID,
    application_id=APP_ID,
    http_client=httpx.Client(transport=httpx.MockTransport(handler)),
)

# Sync forms
created = client.sessions.create(workflow_id="w-1")
page = client.sessions.list()
assert isinstance(page, SyncPage)
assert len(page.results) == 2
assert {type(item).__name__ for item in page.results} == {
    "UserSessionListItem",
    "BusinessSessionListItem",
}
deleted_200 = client.sessions.batch_delete(session_numbers=["1"])
deleted_202 = client.sessions.batch_delete(
    delete_all=True, extra_headers={"x-test-mode": "async-job"}
)
assert type(deleted_200).__name__ == "SessionsBatchDeleteResponse"
assert type(deleted_202).__name__ == "SessionDeletionJob"
pdf = client.sessions.generate_pdf("s-1")
assert pdf == b"%PDF-1.4"
timeline = client.networks.retrieve_timeline("n-1", contract="2")
assert type(timeline).__name__ in {"NetworkTimeline", "NetworkTimelinePage"}
checklist = client.cases.checklist.list("c-1")
assert isinstance(checklist, list) and len(checklist) == 1
assert type(checklist[0]).__name__ == "CaseChecklistItem"
assert client.cases.notes.delete("c-1", "n-1") is None

# Async forms
async def run_async() -> None:
    aclient = didit.AsyncDidit(
        api_key="test-key",
        organization_id=ORG_ID,
        application_id=APP_ID,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    acreated = await aclient.sessions.create(workflow_id="w-1")
    assert type(acreated) is type(created)
    apage = await aclient.sessions.list()
    assert isinstance(apage, AsyncPage)
    assert len(apage.results) == 2
    aitems = [item async for item in aclient.sessions.list()]
    assert len(aitems) == 2
    adel_200 = await aclient.sessions.batch_delete(session_numbers=["1"])
    adel_202 = await aclient.sessions.batch_delete(
        delete_all=True, extra_headers={"x-test-mode": "async-job"}
    )
    assert type(adel_200) is type(deleted_200)
    assert type(adel_202) is type(deleted_202)
    assert await aclient.sessions.generate_pdf("s-1") == b"%PDF-1.4"
    atimeline = await aclient.networks.retrieve_timeline("n-1", contract="2")
    assert type(atimeline).__name__ in {"NetworkTimeline", "NetworkTimelinePage"}
    achecklist = await aclient.cases.checklist.list("c-1")
    assert isinstance(achecklist, list) and type(achecklist[0]).__name__ == "CaseChecklistItem"
    assert await aclient.cases.notes.delete("c-1", "n-1") is None

asyncio.run(run_async())

# Runtime annotation resolution for every form
from didit.types.components.business_session_list_item import BusinessSessionListItem
from didit.types.components.case_checklist_item import CaseChecklistItem
from didit.types.components.network_timeline import NetworkTimeline
from didit.types.components.network_timeline_page import NetworkTimelinePage
from didit.types.components.session_deletion_job import SessionDeletionJob
from didit.types.components.user_session_list_item import UserSessionListItem
from didit.types.sessions.batch_delete_response import SessionsBatchDeleteResponse
from didit.types.sessions.create_response import SessionsCreateResponse

assert typing.get_type_hints(Sessions.create)["return"] is SessionsCreateResponse
assert typing.get_type_hints(AsyncSessions.create)["return"] is SessionsCreateResponse
assert (
    typing.get_type_hints(Sessions.list)["return"]
    == SyncPage[UserSessionListItem | BusinessSessionListItem]
)
assert (
    typing.get_type_hints(AsyncSessions.list)["return"]
    == AsyncPaginator[UserSessionListItem | BusinessSessionListItem]
)
assert (
    typing.get_type_hints(Sessions.batch_delete)["return"]
    == SessionsBatchDeleteResponse | SessionDeletionJob
)
assert (
    typing.get_type_hints(AsyncSessions.batch_delete)["return"]
    == SessionsBatchDeleteResponse | SessionDeletionJob
)
assert (
    typing.get_type_hints(Networks.retrieve_timeline)["return"]
    == NetworkTimeline | NetworkTimelinePage
)
assert (
    typing.get_type_hints(AsyncNetworks.retrieve_timeline)["return"]
    == NetworkTimeline | NetworkTimelinePage
)
assert typing.get_type_hints(CasesChecklist.list)["return"] == list[CaseChecklistItem]
assert typing.get_type_hints(AsyncCasesChecklist.list)["return"] == list[CaseChecklistItem]
assert typing.get_type_hints(Sessions.generate_pdf)["return"] is bytes
assert typing.get_type_hints(AsyncSessions.generate_pdf)["return"] is bytes
assert typing.get_type_hints(CasesNotes.delete)["return"] is type(None)
assert typing.get_type_hints(AsyncCasesNotes.delete)["return"] is type(None)

# SessionDecision remained unloaded through all of the above, and resolves lazily on demand
assert "didit.types.components.session_decision" not in sys.modules
decision_hint = typing.get_type_hints(Sessions.retrieve_decision)["return"]
assert decision_hint.__name__ == "SessionDecision"
assert "didit.types.components.session_decision" in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], check=True)
