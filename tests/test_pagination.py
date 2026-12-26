"""Auto-pagination and the next-link origin check (DESIGN 6 and 8)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

import didit
from didit.types import BusinessListItem
from tests.mock_api import API_KEY, MockAPI

BASE = "https://verification.didit.me/v3/businesses/"


def _page(ids: list[str], next_url: str | None, count: int = 5, **extra: Any) -> dict[str, Any]:
    return {
        "count": count,
        "next": next_url,
        "previous": None,
        "results": [{"didit_internal_id": i, "vendor_data": f"b-{i}"} for i in ids],
        **extra,
    }


def _three_pages() -> MockAPI:
    return (
        MockAPI()
        .json(200, _page(["1", "2"], f"{BASE}?limit=2&offset=2"))
        .json(200, _page(["3", "4"], f"{BASE}?limit=2&offset=4"))
        .json(200, _page(["5"], None))
    )


def test_page_fields_and_iteration() -> None:
    api = _three_pages()
    page = api.client().businesses.list(limit=2)
    assert isinstance(page, didit.SyncPage)
    assert page.count == 5
    assert page.next == f"{BASE}?limit=2&offset=2"
    assert page.previous is None
    assert [b.didit_internal_id for b in page.results] == ["1", "2"]
    assert all(isinstance(b, BusinessListItem) for b in page.results)
    assert page.response is not None
    assert page.has_next_page()
    assert "count=5" in repr(page)
    assert len(api.requests) == 1
    assert api.requests[0].url.params["limit"] == "2"

    assert [b.didit_internal_id for b in page] == ["1", "2", "3", "4", "5"]
    assert len(api.requests) == 3
    assert api.requests[1].url.params["offset"] == "2"
    assert api.requests[2].url.params["offset"] == "4"
    for request in api.requests:
        assert request.headers["x-api-key"] == API_KEY


def test_iter_pages_and_get_next_page() -> None:
    api = _three_pages()
    pages = list(api.client().businesses.list(limit=2).iter_pages())
    assert [len(p.results) for p in pages] == [2, 2, 1]
    assert not pages[-1].has_next_page()
    with pytest.raises(didit.DiditError, match="last page"):
        pages[-1].get_next_page()


def test_next_link_on_another_origin_is_refused() -> None:
    for evil in (
        "https://evil.example.com/v3/businesses/?offset=2",
        "http://verification.didit.me/v3/businesses/?offset=2",
        "https://verification.didit.me:8443/v3/businesses/?offset=2",
    ):
        api = MockAPI().json(200, _page(["1"], evil))
        page = api.client().businesses.list()
        with pytest.raises(didit.DiditError, match="another origin"):
            page.get_next_page()
        with pytest.raises(didit.DiditError):
            list(page)
        assert len(api.requests) == 1


def test_default_port_counts_as_the_same_origin() -> None:
    api = (
        MockAPI()
        .json(200, _page(["1"], "https://verification.didit.me:443/v3/businesses/?offset=1"))
        .json(200, _page(["2"], None))
    )
    assert [b.didit_internal_id for b in api.client().businesses.list()] == ["1", "2"]


def test_extra_list_fields_are_kept_on_the_response() -> None:
    api = MockAPI().json(
        200,
        {"count": 1, "next": None, "previous": None, "results": [], "total_transactions": 42},
    )
    page = api.client().transactions.list()
    assert page.response is not None
    assert page.response.model_dump()["total_transactions"] == 42


def test_raw_response_of_a_list() -> None:
    api = MockAPI().add(
        httpx.Response(200, json=_page(["1"], None), headers={"x-request-id": "req_1"})
    )
    raw = api.client().businesses.with_raw_response.list()
    assert raw.status_code == 200
    assert raw.request_id == "req_1"
    page = raw.parse()
    assert isinstance(page, didit.SyncPage)
    assert [b.didit_internal_id for b in page] == ["1"]


def test_empty_page_stops() -> None:
    api = MockAPI().json(200, _page([], f"{BASE}?offset=0", count=0))
    assert list(api.client().businesses.list()) == []
    assert len(api.requests) == 1


def test_async_pagination() -> None:
    api = _three_pages()

    async def run() -> None:
        client = api.async_client()
        page = await client.businesses.list(limit=2)
        assert isinstance(page, didit.AsyncPage)
        assert [b.didit_internal_id for b in page.results] == ["1", "2"]
        seen = [b.didit_internal_id async for b in page]
        assert seen == ["1", "2", "3", "4", "5"]

    asyncio.run(run())
    assert len(api.requests) == 3

    api = _three_pages()

    async def run_direct() -> list[str | None]:
        client = api.async_client()
        return [b.didit_internal_id async for b in client.businesses.list(limit=2)]

    assert asyncio.run(run_direct()) == ["1", "2", "3", "4", "5"]

    api = _three_pages()
    api.json(200, _page(["3", "4"], f"{BASE}?limit=2&offset=4")).json(200, _page(["5"], None))
    api.json(200, _page(["1"], None))

    async def run_pages() -> list[int]:
        client = api.async_client()
        first = await client.businesses.list(limit=2)
        sizes = [len(p.results) async for p in first.iter_pages()]
        last = await (await first.get_next_page()).get_next_page()
        with pytest.raises(didit.DiditError):
            await last.get_next_page()
        raw = await client.businesses.with_raw_response.list()
        parsed = await raw.parse()
        assert isinstance(parsed, didit.AsyncPage)
        return sizes

    assert asyncio.run(run_pages()) == [2, 2, 1]


def test_async_next_link_on_another_origin_is_refused() -> None:
    api = MockAPI().json(200, _page(["1"], "https://evil.example.com/v3/businesses/"))

    async def run() -> None:
        page = await api.async_client().businesses.list()
        with pytest.raises(didit.DiditError, match="another origin"):
            await page.get_next_page()

    asyncio.run(run())


def test_not_a_page() -> None:
    api = MockAPI().json(200, [])
    with pytest.raises(didit.DiditError):
        api.client().businesses.list()


def _looping_api() -> MockAPI:
    loop = f"{BASE}?limit=1&offset=1"
    return MockAPI().add(*[lambda _r: httpx.Response(200, json=_page(["1"], loop))] * 5)


def test_a_repeated_next_link_stops_instead_of_looping() -> None:
    api = _looping_api()
    with pytest.raises(didit.DiditError, match="twice"):
        list(api.client().businesses.list(limit=1))
    assert len(api.requests) == 2

    async def run() -> None:
        with pytest.raises(didit.DiditError, match="twice"):
            async for _ in api.async_client().businesses.list(limit=1):
                pass

    api = _looping_api()
    asyncio.run(run())
    assert len(api.requests) == 2


def test_a_relative_next_link_is_resolved_against_the_page_url() -> None:
    api = (
        MockAPI()
        .json(200, _page(["1"], "/v3/businesses/?limit=1&offset=1"))
        .json(200, _page(["2"], "?limit=1&offset=2"))
        .json(200, _page(["3"], None))
    )
    ids = [b.didit_internal_id for b in api.client().businesses.list(limit=1)]
    assert ids == ["1", "2", "3"]
    assert [str(r.url) for r in api.requests[1:]] == [
        f"{BASE}?limit=1&offset=1",
        f"{BASE}?limit=1&offset=2",
    ]
    assert all(r.headers["x-api-key"] == API_KEY for r in api.requests)


def test_a_list_that_is_not_json_raises_a_validation_error() -> None:
    for response in (
        httpx.Response(200, text="<html>maintenance</html>", headers={"content-type": "text/html"}),
        httpx.Response(204),
    ):
        api = MockAPI().add(response)
        with pytest.raises(didit.APIResponseValidationError, match="paginated JSON object"):
            api.client().businesses.list()

    async def run() -> None:
        api = MockAPI().add(httpx.Response(200, text="not json"))
        with pytest.raises(didit.APIResponseValidationError):
            await api.async_client().businesses.list()

    asyncio.run(run())


def test_an_invalid_next_link_is_refused() -> None:
    api = MockAPI().json(200, _page(["1"], "https://[::1"))
    page = api.client().businesses.list()
    with pytest.raises(didit.DiditError, match="invalid pagination link"):
        page.get_next_page()
    assert len(api.requests) == 1


def _session_item(session_id: str, status: str = "Approved") -> dict[str, Any]:
    return {
        "session_id": session_id,
        "session_kind": "user",
        "session_number": 1,
        "session_url": f"https://verify.didit.me/session/{session_id}",
        "portrait_image": None,
        "document_type": "Passport",
        "full_name": "Jane Doe",
        "country": "ESP",
        "status": status,
        "vendor_data": f"user-{session_id}",
        "didit_internal_id": f"id-{session_id}",
        "created_at": "2026-06-09T12:26:54.328364Z",
        "features": [{"feature": "ID_VERIFICATION", "status": status}],
        "phone_number": {"number": "+14155552671", "is_verified": True},
        "email_address": {"email": "jane@example.com", "is_verified": True},
        "additional_details": {
            "aml": {"total_hits": 0, "entity_type": "person", "is_adverse_media_fetched": False},
        },
    }


def test_response_is_built_lazily_and_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    from didit import _pagination
    from didit._models import validate_response as real_validate
    from didit.types.sessions.list_response import SessionsListResponse

    calls: list[Any] = []

    def spy_validate(type_: Any, data: object) -> Any:
        calls.append(type_)
        return real_validate(type_, data)

    monkeypatch.setattr(_pagination, "validate_response", spy_validate)

    api = MockAPI().json(
        200,
        {"count": 1, "next": None, "previous": None, "results": [_session_item("s-1")]},
    )
    page = api.client().sessions.list()
    assert SessionsListResponse not in calls
    assert len(calls) == 1

    first = page.response
    assert isinstance(first, SessionsListResponse)
    assert calls.count(SessionsListResponse) == 1
    assert page.response is first
    assert calls.count(SessionsListResponse) == 1

    async def run_async() -> None:
        calls.clear()
        async_api = MockAPI().json(
            200,
            {"count": 1, "next": None, "previous": None, "results": [_session_item("s-2")]},
        )
        apage = await async_api.async_client().sessions.list()
        assert SessionsListResponse not in calls
        assert len(calls) == 1
        aresp = apage.response
        assert isinstance(aresp, SessionsListResponse)
        assert calls.count(SessionsListResponse) == 1
        assert apage.response is aresp
        assert calls.count(SessionsListResponse) == 1

    asyncio.run(run_async())


def test_clearing_response_results_and_mutating_nested_items_preserves_pagination() -> None:
    from didit.types.components.user_session_list_item import UserSessionListItem
    from didit.types.sessions.list_response import SessionsListResponse

    sessions_base = "https://verification.didit.me/v3/sessions/"
    page1_body = {
        "count": 2,
        "next": f"{sessions_base}?limit=1&offset=1",
        "previous": None,
        "results": [_session_item("s-1")],
    }
    page2_body = {
        "count": 2,
        "next": None,
        "previous": f"{sessions_base}?limit=1&offset=0",
        "results": [_session_item("s-2")],
    }

    # Sync: mutate page.results before accessing page.response, then mutate and clear page.response.results.
    api = MockAPI().json(200, page1_body).json(200, page2_body)
    page = api.client().sessions.list(limit=1)
    first_item = page.results[0]
    assert isinstance(first_item, UserSessionListItem)
    assert first_item.features is not None
    first_item.features[0].status = "MutatedOnPage"

    resp = page.response
    assert isinstance(resp, SessionsListResponse)
    resp_item = resp.results[0]
    assert isinstance(resp_item, UserSessionListItem)
    assert resp_item.features is not None
    assert resp_item.features[0].status == "Approved"

    resp_item.features[0].status = "MutatedOnResponse"
    assert resp_item.additional_details is not None
    assert resp_item.additional_details.aml is not None
    resp_item.additional_details.aml.total_hits = 99
    assert first_item.features[0].status == "MutatedOnPage"
    assert first_item.additional_details is not None
    assert first_item.additional_details.aml is not None
    assert first_item.additional_details.aml.total_hits == 0

    resp.results.clear()
    assert resp.results == []
    assert len(page.results) == 1
    assert page.has_next_page()
    assert [item.session_id for item in page] == ["s-1", "s-2"]
    assert len(api.requests) == 2

    # Async: same independence and continued pagination after clearing response.results.
    async def run_async() -> None:
        async_api = MockAPI().json(200, page1_body).json(200, page2_body)
        apage = await async_api.async_client().sessions.list(limit=1)
        afirst = apage.results[0]
        assert isinstance(afirst, UserSessionListItem)
        aresp = apage.response
        assert isinstance(aresp, SessionsListResponse)
        aresp_item = aresp.results[0]
        assert isinstance(aresp_item, UserSessionListItem)
        assert aresp_item.features is not None
        assert afirst.features is not None
        aresp_item.features[0].status = "MutatedAsync"
        assert afirst.features[0].status == "Approved"

        aresp.results.clear()
        assert apage.has_next_page()
        seen = [item.session_id async for item in apage]
        assert seen == ["s-1", "s-2"]
        assert len(async_api.requests) == 2

    asyncio.run(run_async())


def test_nullable_results_and_dict_item_mutations_match_sync_and_async() -> None:
    from didit.types.investigator.list_activity_response import InvestigatorListActivityResponse

    activity_base = "https://verification.didit.me/v3/investigator/activity/"
    null_body: dict[str, Any] = {
        "count": 0,
        "next": f"{activity_base}?offset=1",
        "previous": None,
        "counts": {"total": 0},
        "actors": [],
        "results": None,
    }
    omitted_body: dict[str, Any] = {
        "count": 0,
        "next": None,
        "previous": None,
        "counts": {"total": 0},
    }
    dict_page1: dict[str, Any] = {
        "count": 2,
        "next": f"{activity_base}?limit=1&offset=1",
        "previous": None,
        "counts": {"total": 2},
        "results": [{"id": "a-1", "meta": {"x": 1}}],
    }
    dict_page2: dict[str, Any] = {
        "count": 2,
        "next": None,
        "previous": None,
        "counts": {"total": 2},
        "results": [{"id": "a-2", "meta": {"x": 2}}],
    }

    # Nullable results (sync)
    api = MockAPI().json(200, null_body)
    page = api.client().investigator.list_activity()
    assert page.results == []
    assert not page.has_next_page()
    assert list(page) == []
    assert len(api.requests) == 1
    assert isinstance(page.response, InvestigatorListActivityResponse)
    assert page.response.results is None
    assert "results" in page.response.model_fields_set
    assert page.response.counts == {"total": 0}

    # Omitted results (sync)
    api_omitted = MockAPI().json(200, omitted_body)
    page_omitted = api_omitted.client().investigator.list_activity()
    assert page_omitted.results == []
    assert isinstance(page_omitted.response, InvestigatorListActivityResponse)
    assert page_omitted.response.results is None
    assert "results" not in page_omitted.response.model_fields_set

    # Dict item top-level vs nested mutation and clearing response.results (sync)
    api_dict = MockAPI().json(200, dict_page1).json(200, dict_page2)
    dpage = api_dict.client().investigator.list_activity(limit=1)
    assert isinstance(dpage.response, InvestigatorListActivityResponse)
    assert dpage.response.results is not None
    dpage.response.results[0]["id"] = "mutated-id"
    assert dpage.results[0]["id"] == "a-1"
    nested_resp = dpage.response.results[0]["meta"]
    assert isinstance(nested_resp, dict)
    nested_resp["x"] = 2
    nested_page = dpage.results[0]["meta"]
    assert isinstance(nested_page, dict)
    assert nested_page["x"] == 2
    dpage.response.results.clear()
    assert dpage.has_next_page()
    assert [row["id"] for row in dpage] == ["a-1", "a-2"]

    # Same checks for async
    async def run_async() -> None:
        a_null = MockAPI().json(200, null_body)
        apage_null = await a_null.async_client().investigator.list_activity()
        assert apage_null.results == []
        assert not apage_null.has_next_page()
        assert [row async for row in apage_null] == []
        assert len(a_null.requests) == 1
        assert isinstance(apage_null.response, InvestigatorListActivityResponse)
        assert apage_null.response.results is None
        assert "results" in apage_null.response.model_fields_set

        a_dict = MockAPI().json(200, dict_page1).json(200, dict_page2)
        adpage = await a_dict.async_client().investigator.list_activity(limit=1)
        assert isinstance(adpage.response, InvestigatorListActivityResponse)
        assert adpage.response.results is not None
        adpage.response.results[0]["id"] = "mutated-id"
        assert adpage.results[0]["id"] == "a-1"
        anested_resp = adpage.response.results[0]["meta"]
        assert isinstance(anested_resp, dict)
        anested_resp["x"] = 2
        anested_page = adpage.results[0]["meta"]
        assert isinstance(anested_page, dict)
        assert anested_page["x"] == 2
        adpage.response.results.clear()
        assert adpage.has_next_page()
        assert [row["id"] async for row in adpage] == ["a-1", "a-2"]

    asyncio.run(run_async())


def test_old_and_new_sync_and_async_pagination_match_under_mutation_and_null_results() -> None:
    """Compare eager (old) and lazy (new) page semantics side by side."""
    from didit._models import BaseModel, validate_response
    from didit._pagination import AsyncPage, SyncPage
    from didit._utils import decode_json_bytes
    from didit.types.components.session_event import SessionEvent
    from didit.types.components.user_session_list_item import UserSessionListItem
    from didit.types.investigator.list_activity_response import InvestigatorListActivityResponse
    from didit.types.sessions.list_events_response import SessionsListEventsResponse
    from didit.types.sessions.list_response import SessionsListResponse

    def build_eager_sync(
        client: didit.Didit,
        page_body: dict[str, Any],
        cast_to: Any,
        item_type: Any,
        path: str,
    ) -> SyncPage[Any]:
        body = decode_json_bytes(
            httpx.Response(200, json=page_body).content,
        )
        parsed = validate_response(cast_to, body)
        results = validate_response(list[item_type], body.get("results") or [])
        count = body.get("count")
        prepared = client._prepare(
            "GET",
            path,
            path_params=None,
            scope=None,
            auth="api_key",
            api="verification",
            query=None,
            body=None,
            multipart=False,
            file_fields=(),
            headers=None,
            extra_headers=None,
            extra_query=None,
            extra_body=None,
            timeout=didit.NOT_GIVEN,
            accept="application/json",
        )
        page: SyncPage[Any] = SyncPage(
            results=results,
            count=count if isinstance(count, int) else None,
            next=body.get("next") if isinstance(body.get("next"), str) else None,
            previous=body.get("previous") if isinstance(body.get("previous"), str) else None,
            response=parsed if isinstance(parsed, BaseModel) else None,
            prepared=prepared,
            cast_to=cast_to,
            item_type=item_type,
        )
        page._client = client
        return page

    def build_eager_async(
        client: didit.AsyncDidit,
        page_body: dict[str, Any],
        cast_to: Any,
        item_type: Any,
        path: str,
    ) -> AsyncPage[Any]:
        body = decode_json_bytes(
            httpx.Response(200, json=page_body).content,
        )
        parsed = validate_response(cast_to, body)
        results = validate_response(list[item_type], body.get("results") or [])
        count = body.get("count")
        prepared = client._prepare(
            "GET",
            path,
            path_params=None,
            scope=None,
            auth="api_key",
            api="verification",
            query=None,
            body=None,
            multipart=False,
            file_fields=(),
            headers=None,
            extra_headers=None,
            extra_query=None,
            extra_body=None,
            timeout=didit.NOT_GIVEN,
            accept="application/json",
        )
        page: AsyncPage[Any] = AsyncPage(
            results=results,
            count=count if isinstance(count, int) else None,
            next=body.get("next") if isinstance(body.get("next"), str) else None,
            previous=body.get("previous") if isinstance(body.get("previous"), str) else None,
            response=parsed if isinstance(parsed, BaseModel) else None,
            prepared=prepared,
            cast_to=cast_to,
            item_type=item_type,
        )
        page._client = client
        return page

    sessions_base = "https://verification.didit.me/v3/sessions/"
    page1 = {
        "count": 2,
        "next": f"{sessions_base}?limit=1&offset=1",
        "previous": None,
        "results": [{**_session_item("s-1"), "unknown_meta": {"secret": "raw"}}],
    }
    page2 = {
        "count": 2,
        "next": None,
        "previous": f"{sessions_base}?limit=1&offset=0",
        "results": [_session_item("s-2")],
    }

    old_api = MockAPI().json(200, page2)
    old_page = build_eager_sync(
        old_api.client(),
        page1,
        SessionsListResponse,
        UserSessionListItem,
        "/v3/sessions/",
    )
    new_api = MockAPI().json(200, page1).json(200, page2)
    new_page = new_api.client().sessions.list(limit=1)

    for p in (old_page, new_page):
        assert isinstance(p.response, SessionsListResponse)
        r0 = p.response.results[0]
        assert isinstance(r0, UserSessionListItem)
        assert r0.features is not None
        r0.features[0].status = "ChangedInResponse"
        assert r0.model_extra is not None
        r0.model_extra["unknown_meta"]["secret"] = "redacted"
        p.response.results.clear()

    assert old_page.has_next_page() == new_page.has_next_page() is True
    assert [x.to_dict() for x in old_page] == [x.to_dict() for x in new_page]
    assert new_page.results[0].model_extra is not None
    assert new_page.results[0].model_extra["unknown_meta"]["secret"] == "redacted"
    old_resp = old_page.response
    new_resp = new_page.response
    assert old_resp is not None
    assert new_resp is not None
    assert old_resp.to_dict() == new_resp.to_dict()

    # Nested dict items (investigator.list_activity): top-level dict independence,
    # nested dict mutation propagation (both post-response and pre-response), and clearing.
    activity_base = "https://verification.didit.me/v3/investigator/activity/"
    act_page1: dict[str, Any] = {
        "count": 2,
        "next": f"{activity_base}?limit=1&offset=1",
        "previous": None,
        "counts": {"total": 2},
        "results": [{"id": "a-1", "meta": {"x": 1, "y": 10}}],
    }
    act_page2: dict[str, Any] = {
        "count": 2,
        "next": None,
        "previous": None,
        "counts": {"total": 2},
        "results": [{"id": "a-2", "meta": {"x": 3, "y": 30}}],
    }

    old_act = build_eager_sync(
        MockAPI().json(200, act_page2).client(),
        act_page1,
        InvestigatorListActivityResponse,
        dict[str, object],
        "/v3/investigator/activity/",
    )
    new_act = (
        MockAPI()
        .json(200, act_page1)
        .json(200, act_page2)
        .client()
        .investigator.list_activity(limit=1)
    )
    for ap in (old_act, new_act):
        # Pre-response nested mutation on page.results also propagates to response.results.
        pre_meta = ap.results[0]["meta"]
        assert isinstance(pre_meta, dict)
        pre_meta["y"] = 20
        assert isinstance(ap.response, InvestigatorListActivityResponse)
        assert ap.response.results is not None
        ap.response.results[0]["id"] = "mutated-id"
        resp_meta = ap.response.results[0]["meta"]
        assert isinstance(resp_meta, dict)
        resp_meta["x"] = 2
        ap.response.results.clear()

    assert old_act.has_next_page() == new_act.has_next_page() is True
    assert list(old_act) == list(new_act)
    assert new_act.results[0]["id"] == "a-1"
    assert new_act.results[0]["meta"] == {"x": 2, "y": 20}
    assert old_act.response is not None
    assert new_act.response is not None
    assert old_act.response.to_dict() == new_act.response.to_dict()

    # BaseModel item with dict[str, object] field (sessions.list_events):
    # top-level dict key stays independent while nested dict propagates.
    events_path = "/v3/session/11111111-2222-3333-4444-555555555555/events/"
    events_base = f"https://verification.didit.me{events_path}"
    ev_page1: dict[str, Any] = {
        "count": 2,
        "next": f"{events_base}?limit=1&offset=1",
        "previous": None,
        "results": [
            {
                "uuid": "aaaaaaaa-1111-2222-3333-444444444444",
                "event_type": "SESSION_STATUS_CHANGED",
                "created_at": "2026-09-14T10:02:13.904512Z",
                "details": {"top": "orig", "nested": {"x": 1}},
            }
        ],
    }
    ev_page2: dict[str, Any] = {
        "count": 2,
        "next": None,
        "previous": None,
        "results": [
            {
                "uuid": "bbbbbbbb-1111-2222-3333-444444444444",
                "event_type": "STEP_RENDERED",
                "created_at": "2026-09-14T10:01:00.581930Z",
                "details": {"top": "two", "nested": {"x": 9}},
            }
        ],
    }
    old_ev = build_eager_sync(
        MockAPI().json(200, ev_page2).client(),
        ev_page1,
        SessionsListEventsResponse,
        SessionEvent,
        events_path,
    )
    new_ev = (
        MockAPI()
        .json(200, ev_page1)
        .json(200, ev_page2)
        .client()
        .sessions.list_events("11111111-2222-3333-4444-555555555555", limit=1)
    )
    for ep in (old_ev, new_ev):
        assert isinstance(ep.response, SessionsListEventsResponse)
        assert ep.response.results is not None
        ev_details = ep.response.results[0].details
        assert isinstance(ev_details, dict)
        ev_details["top"] = "changed"
        nested_ev = ev_details["nested"]
        assert isinstance(nested_ev, dict)
        nested_ev["x"] = 2
        ep.response.results.clear()

    assert old_ev.has_next_page() == new_ev.has_next_page() is True
    assert [x.to_dict() for x in old_ev] == [x.to_dict() for x in new_ev]
    assert new_ev.results[0].details == {"top": "orig", "nested": {"x": 2}}

    # Nullable results comparison (sync + async)
    null_body: dict[str, Any] = {
        "count": 0,
        "next": "https://verification.didit.me/v3/investigator/activity/?offset=1",
        "previous": None,
        "counts": {"total": 0},
        "actors": [],
        "results": None,
    }
    old_null = build_eager_sync(
        MockAPI().client(),
        null_body,
        InvestigatorListActivityResponse,
        dict[str, object],
        "/v3/investigator/activity/",
    )
    new_null = MockAPI().json(200, null_body).client().investigator.list_activity()
    assert old_null.results == new_null.results == []
    assert old_null.has_next_page() == new_null.has_next_page() is False
    old_null_resp = old_null.response
    new_null_resp = new_null.response
    assert old_null_resp is not None
    assert new_null_resp is not None
    assert old_null_resp.to_dict() == new_null_resp.to_dict()
    assert old_null_resp.model_fields_set == new_null_resp.model_fields_set

    async def check_async_parity() -> None:
        old_asess = build_eager_async(
            MockAPI().json(200, page2).async_client(),
            page1,
            SessionsListResponse,
            UserSessionListItem,
            "/v3/sessions/",
        )
        new_asess = await (
            MockAPI().json(200, page1).json(200, page2).async_client().sessions.list(limit=1)
        )
        for sp in (old_asess, new_asess):
            assert isinstance(sp, AsyncPage)
            assert isinstance(sp.response, SessionsListResponse)
            ar0 = sp.response.results[0]
            assert isinstance(ar0, UserSessionListItem)
            assert ar0.features is not None
            ar0.features[0].status = "ChangedInResponse"
            assert ar0.model_extra is not None
            ar0.model_extra["unknown_meta"]["secret"] = "redacted"
            sp.response.results.clear()
        assert old_asess.has_next_page() == new_asess.has_next_page() is True
        assert [x.to_dict() async for x in old_asess] == [x.to_dict() async for x in new_asess]
        assert old_asess.response is not None
        assert new_asess.response is not None
        assert old_asess.response.to_dict() == new_asess.response.to_dict()

        old_aact = build_eager_async(
            MockAPI().json(200, act_page2).async_client(),
            act_page1,
            InvestigatorListActivityResponse,
            dict[str, object],
            "/v3/investigator/activity/",
        )
        new_aact = await (
            MockAPI()
            .json(200, act_page1)
            .json(200, act_page2)
            .async_client()
            .investigator.list_activity(limit=1)
        )
        for act_p in (old_aact, new_aact):
            pre_meta = act_p.results[0]["meta"]
            assert isinstance(pre_meta, dict)
            pre_meta["y"] = 20
            assert isinstance(act_p.response, InvestigatorListActivityResponse)
            assert act_p.response.results is not None
            act_p.response.results[0]["id"] = "mutated-id"
            resp_meta = act_p.response.results[0]["meta"]
            assert isinstance(resp_meta, dict)
            resp_meta["x"] = 2
            act_p.response.results.clear()
        assert old_aact.has_next_page() == new_aact.has_next_page() is True
        assert [x async for x in old_aact] == [x async for x in new_aact]
        assert new_aact.results[0]["id"] == "a-1"
        assert new_aact.results[0]["meta"] == {"x": 2, "y": 20}

        old_aev = build_eager_async(
            MockAPI().json(200, ev_page2).async_client(),
            ev_page1,
            SessionsListEventsResponse,
            SessionEvent,
            events_path,
        )
        new_aev = await (
            MockAPI()
            .json(200, ev_page1)
            .json(200, ev_page2)
            .async_client()
            .sessions.list_events("11111111-2222-3333-4444-555555555555", limit=1)
        )
        for ep in (old_aev, new_aev):
            assert isinstance(ep.response, SessionsListEventsResponse)
            assert ep.response.results is not None
            ev_details = ep.response.results[0].details
            assert isinstance(ev_details, dict)
            ev_details["top"] = "changed"
            nested_ev = ev_details["nested"]
            assert isinstance(nested_ev, dict)
            nested_ev["x"] = 2
            ep.response.results.clear()
        assert old_aev.has_next_page() == new_aev.has_next_page() is True
        assert [x.to_dict() async for x in old_aev] == [x.to_dict() async for x in new_aev]
        assert new_aev.results[0].details == {"top": "orig", "nested": {"x": 2}}

        anull_page = (
            await MockAPI().json(200, null_body).async_client().investigator.list_activity()
        )
        assert anull_page.results == old_null.results == []
        assert anull_page.has_next_page() == old_null.has_next_page() is False
        assert anull_page.response is not None
        assert anull_page.response.to_dict() == old_null_resp.to_dict()
        assert anull_page.response.model_fields_set == old_null_resp.model_fields_set

    asyncio.run(check_async_parity())


def test_response_fallback_non_basemodel_and_setter() -> None:
    from didit.types.businesses.list_response import BusinessesListResponse

    # Malformed items fall back cleanly for both page.results and page.response.
    bad_body: dict[str, Any] = {
        "count": "not-an-int",
        "next": None,
        "previous": None,
        "results": [{"didit_internal_id": 123, "unexpected": {"k": "v"}}],
    }
    api = MockAPI().json(200, bad_body)
    page = api.client().businesses.list()
    assert page.count is None
    assert len(page.results) == 1
    assert isinstance(page.response, BusinessesListResponse)
    assert page.response.results is not None
    page.response.results.clear()
    assert len(page.results) == 1

    # Non-BaseModel cast_to yields response=None without raising (sync and async).
    raw_dict_body: dict[str, Any] = {
        "count": 1,
        "next": None,
        "previous": None,
        "results": [{"a": 1}],
    }
    non_model_page = (
        MockAPI()
        .json(200, raw_dict_body)
        .client()
        .request_page("GET", "/v3/businesses/", cast_to=dict[str, Any], item_type=dict[str, Any])
    )
    assert non_model_page.results == [{"a": 1}]
    assert non_model_page.response is None
    assert non_model_page.response is None

    async def check_async_non_model() -> None:
        apage = await (
            MockAPI()
            .json(200, raw_dict_body)
            .async_client()
            .request_page(
                "GET", "/v3/businesses/", cast_to=dict[str, Any], item_type=dict[str, Any]
            )
        )
        assert apage.results == [{"a": 1}]
        assert apage.response is None

    asyncio.run(check_async_non_model())

    # Assigning page.response before first read overrides lazy parsing.
    api2 = MockAPI().json(200, _page(["1"], None))
    page2 = api2.client().businesses.list()
    page2.response = None
    assert page2.response is None


def test_mismatched_item_type_keeps_eager_response_validation_sync_and_async() -> None:
    """When item_type differs from cast_to's declared results item type, mutating
    page.results before reading page.response must not alter page.response."""
    from pydantic import Field

    from didit._models import BaseModel
    from didit.types.components.user_session_list_item import UserSessionListItem
    from didit.types.sessions.list_response import SessionsListResponse

    sessions_base = "https://verification.didit.me/v3/sessions/"
    generated_session_item: dict[str, Any] = {
        "session_id": "5b3720ed-d429-42ef-b67f-37ea805f48ee",
        "session_kind": "user",
        "session_number": 720,
        "session_url": "https://verify.didit.me/session/CuXoBYCYVO5Y",
        "portrait_image": None,
        "document_type": "Passport",
        "full_name": "Jane Marie Doe",
        "country": "ESP",
        "status": "Approved",
        "vendor_data": "your-user-id-123",
        "didit_internal_id": "d9e78474-6c8d-4f2a-bb90-6f5c2f3a1147",
        "created_at": "2026-06-09T12:26:54.328364Z",
        "features": [
            {"feature": "ID_VERIFICATION", "status": "Approved"},
            {"feature": "LIVENESS", "status": "Approved"},
            {"feature": "FACE_MATCH", "status": "Approved"},
            {"feature": "AML", "status": "Approved"},
            {"feature": "IP_ANALYSIS", "status": "Approved"},
        ],
        "phone_number": {"number": "+14155552671", "is_verified": True},
        "email_address": {"email": "jane@example.com", "is_verified": True},
        "additional_details": {
            "aml": {
                "total_hits": 0,
                "entity_type": "person",
                "is_adverse_media_fetched": False,
            },
            "liveness": {"method": "PASSIVE", "score": 0.98},
            "face_match": {"score": 0.95},
        },
    }
    page1_body: dict[str, Any] = {
        "count": 2,
        "next": f"{sessions_base}?limit=1&offset=1",
        "previous": None,
        "results": [generated_session_item],
    }
    page2_body: dict[str, Any] = {
        "count": 2,
        "next": None,
        "previous": f"{sessions_base}?limit=1&offset=0",
        "results": [generated_session_item],
    }

    # Sync: clear page.results[0]["features"] before reading page.response on both pages.
    api = MockAPI().json(200, page1_body).json(200, page2_body)
    page = api.client().request_page(
        "GET",
        "/v3/sessions/",
        cast_to=SessionsListResponse,
        item_type=dict[str, object],
    )
    features = page.results[0]["features"]
    assert isinstance(features, list)
    assert len(features) == 5
    features.clear()
    assert page.results[0]["features"] == []

    resp = page.response
    assert isinstance(resp, SessionsListResponse)
    item = resp.results[0]
    assert isinstance(item, UserSessionListItem)
    assert item.features is not None
    assert len(item.features) == 5

    next_page = page.get_next_page()
    next_features = next_page.results[0]["features"]
    assert isinstance(next_features, list)
    next_features.clear()
    assert isinstance(next_page.response, SessionsListResponse)
    next_item = next_page.response.results[0]
    assert isinstance(next_item, UserSessionListItem)
    assert next_item.features is not None
    assert len(next_item.features) == 5

    # Async: same regression check across both pages.
    async def run_async() -> None:
        async_api = MockAPI().json(200, page1_body).json(200, page2_body)
        apage = await async_api.async_client().request_page(
            "GET",
            "/v3/sessions/",
            cast_to=SessionsListResponse,
            item_type=dict[str, object],
        )
        afeatures = apage.results[0]["features"]
        assert isinstance(afeatures, list)
        assert len(afeatures) == 5
        afeatures.clear()
        assert apage.results[0]["features"] == []

        aresp = apage.response
        assert isinstance(aresp, SessionsListResponse)
        aitem = aresp.results[0]
        assert isinstance(aitem, UserSessionListItem)
        assert aitem.features is not None
        assert len(aitem.features) == 5

        anext_page = await apage.get_next_page()
        anext_features = anext_page.results[0]["features"]
        assert isinstance(anext_features, list)
        anext_features.clear()
        assert isinstance(anext_page.response, SessionsListResponse)
        anext_item = anext_page.response.results[0]
        assert isinstance(anext_item, UserSessionListItem)
        assert anext_item.features is not None
        assert len(anext_item.features) == 5

    asyncio.run(run_async())

    # Envelopes whose results field cannot be matched to item_type also stay eager.
    class NoResultsEnvelope(BaseModel):
        count: int | None = None

    class AliasedResultsEnvelope(BaseModel):
        results: list[dict[str, object]] = Field(alias="items", default_factory=list)

    class MultiUnionResultsEnvelope(BaseModel):
        results: list[UserSessionListItem] | dict[str, object] | None = None

    class NonListResultsEnvelope(BaseModel):
        results: dict[str, object] | None = None

    for envelope in (
        NoResultsEnvelope,
        AliasedResultsEnvelope,
        MultiUnionResultsEnvelope,
        NonListResultsEnvelope,
    ):
        epage = (
            MockAPI()
            .json(200, page1_body)
            .client()
            .request_page("GET", "/v3/sessions/", cast_to=envelope, item_type=dict[str, object])
        )
        assert isinstance(epage.response, envelope)

