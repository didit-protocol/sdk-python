"""Pages of ``limit``/``offset`` lists with auto-pagination (docs/DESIGN.md section 8).

``for item in client.sessions.list()`` walks every item of every page;
``async for item in client.sessions.list()`` does the same on :class:`AsyncDidit`.
"""

from __future__ import annotations

import functools
import types
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterator
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    TypeVar,
    Union,
    cast,
    get_args,
    get_origin,
)

import httpx

from ._exceptions import APIResponseValidationError, DiditError
from ._models import BaseModel, validate_response
from ._response import response_mode
from ._utils import decode_json_bytes

if TYPE_CHECKING:
    from ._base_client import AsyncAPIClient, PreparedRequest, SyncAPIClient

__all__ = ["AsyncPage", "AsyncPaginator", "SyncPage"]

ItemT = TypeVar("ItemT")

_NO_DECLARED_ITEM_TYPE: object = object()


def _unwrap_results_item_type(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        non_none = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(non_none) == 1:
            return _unwrap_results_item_type(non_none[0])
        return _NO_DECLARED_ITEM_TYPE
    if origin is list:
        args = get_args(annotation)
        return args[0] if len(args) == 1 else _NO_DECLARED_ITEM_TYPE
    return _NO_DECLARED_ITEM_TYPE


@functools.cache
def _declared_results_item_type(cast_to: type[BaseModel]) -> Any:
    field = cast_to.model_fields.get("results")
    if field is None:
        return _NO_DECLARED_ITEM_TYPE
    if field.alias not in (None, "results") or field.validation_alias not in (None, "results"):
        return _NO_DECLARED_ITEM_TYPE
    return _unwrap_results_item_type(field.annotation)


def _can_defer_response(cast_to: Any, item_type: Any) -> bool:
    if not (isinstance(cast_to, type) and issubclass(cast_to, BaseModel)):
        return False
    declared = _declared_results_item_type(cast_to)
    return declared is not _NO_DECLARED_ITEM_TYPE and bool(declared == item_type)


class _BasePage(Generic[ItemT]):
    count: int | None
    """Total number of items across all pages, when the API reports it."""
    next: str | None
    """URL of the next page, or ``None`` on the last page."""
    previous: str | None
    """URL of the previous page, or ``None`` on the first page."""
    results: list[ItemT]
    """The items on this page."""

    def __init__(
        self,
        *,
        results: list[ItemT],
        count: int | None,
        next: str | None,
        previous: str | None,
        response: BaseModel | None,
        prepared: PreparedRequest,
        cast_to: Any,
        item_type: Any,
        _response_body: dict[str, Any] | None = None,
    ) -> None:
        self.results = results
        self.count = count
        self.next = next
        self.previous = previous
        self._response = response
        self._response_body = _response_body
        self._prepared = prepared
        self._cast_to = cast_to
        self._item_type = item_type

    @property
    def response(self) -> BaseModel | None:
        """The whole response body as its generated model, including any fields besides
        ``count``, ``next``, ``previous`` and ``results``."""
        body = self._response_body
        if body is not None:
            parsed = validate_response(self._cast_to, body)
            self._response = parsed if isinstance(parsed, BaseModel) else None
            self._response_body = None
        return self._response

    @response.setter
    def response(self, value: BaseModel | None) -> None:
        self._response_body = None
        self._response = value

    @staticmethod
    def _fields(response: httpx.Response, cast_to: Any, item_type: Any) -> dict[str, Any]:
        try:
            data: object = decode_json_bytes(response.content) if response.content else None
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise APIResponseValidationError(
                response=response,
                message=(
                    f"Expected a paginated JSON object with a 'results' list from "
                    f"{response.request.method} {response.request.url.path}, got "
                    f"{response.headers.get('content-type', 'no content type')}."
                ),
            )
        body = cast("dict[str, Any]", data)
        parsed_response: BaseModel | None = None
        deferred_body: dict[str, Any] | None = None
        if _can_defer_response(cast_to, item_type):
            deferred_body = body
        else:
            parsed = validate_response(cast_to, body)
            parsed_response = parsed if isinstance(parsed, BaseModel) else None
        raw_results = body.get("results")
        results = cast("list[Any]", validate_response(list[item_type], raw_results or []))
        count = body.get("count")
        return {
            "results": results,
            "count": count if isinstance(count, int) else None,
            "next": body.get("next") if isinstance(body.get("next"), str) else None,
            "previous": body.get("previous") if isinstance(body.get("previous"), str) else None,
            "response": parsed_response,
            "_response_body": deferred_body,
        }

    def has_next_page(self) -> bool:
        return bool(self.next) and bool(self.results)

    def _check_not_seen(self, seen: set[str]) -> None:
        # A server that keeps returning a link it already returned would make
        # auto-pagination loop forever.
        if self.next in seen:
            raise DiditError(
                f"The API returned the pagination link {self.next!r} twice; "
                "stopping instead of looping forever."
            )
        seen.add(cast("str", self.next))

    def __repr__(self) -> str:
        return (
            f"<{type(self).__name__} count={self.count} results={len(self.results)} "
            f"next={self.next!r}>"
        )


class SyncPage(_BasePage[ItemT]):
    """One page of a list. Iterating it yields every item of every page."""

    _client: SyncAPIClient

    @classmethod
    def from_response(
        cls,
        client: SyncAPIClient,
        prepared: PreparedRequest,
        response: httpx.Response,
        cast_to: Any,
        item_type: Any,
    ) -> SyncPage[Any]:
        page: SyncPage[Any] = cls(
            **cls._fields(response, cast_to, item_type),
            prepared=prepared,
            cast_to=cast_to,
            item_type=item_type,
        )
        page._client = client
        return page

    def get_next_page(self) -> SyncPage[ItemT]:
        """Fetch the next page. The link must point at the API's own origin."""
        if not self.next:
            raise DiditError("This is the last page.")
        prepared = self._client._next_page_request(self._prepared, self.next)  # pyright: ignore[reportPrivateUsage]
        cast_to, item_type, client = self._cast_to, self._item_type, self._client
        token = response_mode.set("parsed")
        try:
            return cast(
                "SyncPage[ItemT]",
                client._send(  # pyright: ignore[reportPrivateUsage]
                    prepared,
                    lambda r: SyncPage.from_response(client, prepared, r, cast_to, item_type),
                ),
            )
        finally:
            response_mode.reset(token)

    def iter_pages(self) -> Iterator[SyncPage[ItemT]]:
        page: SyncPage[ItemT] = self
        seen: set[str] = set()
        while True:
            yield page
            if not page.has_next_page():
                return
            page._check_not_seen(seen)
            page = page.get_next_page()

    def __iter__(self) -> Iterator[ItemT]:
        for page in self.iter_pages():
            yield from page.results


class AsyncPage(_BasePage[ItemT]):
    """One page of a list. ``async for`` over it yields every item of every page."""

    _client: AsyncAPIClient

    @classmethod
    def from_response(
        cls,
        client: AsyncAPIClient,
        prepared: PreparedRequest,
        response: httpx.Response,
        cast_to: Any,
        item_type: Any,
    ) -> AsyncPage[Any]:
        page: AsyncPage[Any] = cls(
            **cls._fields(response, cast_to, item_type),
            prepared=prepared,
            cast_to=cast_to,
            item_type=item_type,
        )
        page._client = client
        return page

    async def get_next_page(self) -> AsyncPage[ItemT]:
        """Fetch the next page. The link must point at the API's own origin."""
        if not self.next:
            raise DiditError("This is the last page.")
        prepared = self._client._next_page_request(self._prepared, self.next)  # pyright: ignore[reportPrivateUsage]
        cast_to, item_type, client = self._cast_to, self._item_type, self._client
        token = response_mode.set("parsed")
        try:
            return cast(
                "AsyncPage[ItemT]",
                await client._send(  # pyright: ignore[reportPrivateUsage]
                    prepared,
                    lambda r: AsyncPage.from_response(client, prepared, r, cast_to, item_type),
                ),
            )
        finally:
            response_mode.reset(token)

    async def iter_pages(self) -> AsyncIterator[AsyncPage[ItemT]]:
        page: AsyncPage[ItemT] = self
        seen: set[str] = set()
        while True:
            yield page
            if not page.has_next_page():
                return
            page._check_not_seen(seen)
            page = await page.get_next_page()

    async def __aiter__(self) -> AsyncIterator[ItemT]:
        async for page in self.iter_pages():
            for item in page.results:
                yield item


class AsyncPaginator(Generic[ItemT]):
    """What an async list method returns: ``await`` it for the first page, or
    ``async for`` over it for every item."""

    def __init__(self, first_page: Callable[[], Awaitable[AsyncPage[ItemT]]]) -> None:
        self._first_page = first_page

    def __await__(self) -> Generator[Any, None, AsyncPage[ItemT]]:
        return self._first_page().__await__()

    async def __aiter__(self) -> AsyncIterator[ItemT]:
        page = await self._first_page()
        async for item in page:
            yield item
