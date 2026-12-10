"""``Authentication`` and ``AsyncAuthentication`` (docs/DESIGN.md section 10).

Everything that decides what is sent, what is cached and whether a token is
valid lives in :class:`_AuthenticationBase` and the pure helpers it calls;
:class:`Authentication` and :class:`AsyncAuthentication` only differ in how they
send a request and which lock guards a fetch.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
import urllib.parse
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from types import TracebackType
from typing import Any, TypeVar, Union, cast

import httpx
from typing_extensions import Self

from .._exceptions import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    ConfigurationError,
    _request_id,  # pyright: ignore[reportPrivateUsage]
    make_status_error,
)
from .._models import BaseModel, validate_response
from .._utils import client_header, decode_json_bytes, encode_path, user_agent
from ._cache import Discovery, IssuerCache, KeySet, parse_discovery, parse_key_set
from ._crypto import verify_es256
from ._errors import TokenVerificationError
from ._issuer import issuer_from_publishable_key, normalise_issuer
from ._jwt import ParsedToken, TokenKind, check_claims, parse_token
from ._pkce import create_nonce as _create_nonce
from ._pkce import create_pkce as _create_pkce
from ._pkce import create_state as _create_state
from ._types import (
    AccessTokenClaims,
    AgentApprovalOptions,
    AgentConsentApproved,
    AgentConsentDecision,
    AgentConsentDenied,
    AgentConsentResponse,
    AgentConsentScope,
    AgentPasskeyAssertion,
    AuthenticationSession,
    IdTokenClaims,
    StepUp,
    StepUpAction,
    TokenResponse,
)

__all__ = [
    "DEFAULT_LEEWAY",
    "DEFAULT_TIMEOUT",
    "Amount",
    "AsyncAuthentication",
    "Audience",
    "Authentication",
]

log = logging.getLogger("didit")

DEFAULT_TIMEOUT = 10.0
DEFAULT_LEEWAY = 60
_DISCOVERY_PATH = ".well-known/openid-configuration"
_JWKS_PATH = ".well-known/jwks.json"
_TOKEN_PATH = "token/"  # noqa: S105 - a path, not a secret
_SESSION_PATH = "session/"
_STEP_UP_PATH = "step-up/"
_AGENT_CONSENT_PATH = "agents/consent/"
_AGENT_APPROVAL_OPTIONS_PATH = "agents/consent/passkey/"

Audience = Union[str, Sequence[str]]
"""One audience (the application id) or several, any of which is accepted."""
Amount = Union[str, int, float, Decimal]
"""A money amount; sent as a decimal string."""

ModelT = TypeVar("ModelT", bound=BaseModel)

# The issuer could not give its discovery document or keys.
_FETCH_ERRORS = (APIConnectionError, APIStatusError, APIResponseValidationError)


@dataclass(frozen=True)
class _Call:
    """One request to the issuer, before it is bound to an HTTP client."""

    method: str
    url: str
    bearer: str | None = None
    form: Mapping[str, str] | None = None
    json_body: Mapping[str, object] | None = None
    secrets: tuple[str, ...] = ()
    """Values redacted from error messages: tokens, codes and verifiers."""
    private_body: bool = False
    """The JSON body carries a secret (a consent challenge or passkey assertion):
    errors and responses never keep it."""


_REDACTED = "[redacted]"
_ENCODE_FAILURE = "Could not encode the agent consent request."


def _redacted(value: object, secrets: tuple[str, ...]) -> object:
    """``value`` with every string that contains a secret replaced whole, at any depth.

    Object keys count as strings, and strings are compared as decoded, so the spelling of
    the raw JSON text does not matter. A redacted key that collides with another key is
    numbered (``[redacted]``, ``[redacted]2``, ...).
    """
    if isinstance(value, str):
        return _REDACTED if any(secret and secret in value for secret in secrets) else value
    if isinstance(value, Mapping):
        items = cast("Mapping[str, object]", value).items()
        # Reserve every safe key name first, so a placeholder never takes one.
        taken = {key for key, _ in items if _redacted(key, secrets) == key}
        result: dict[str, object] = {}
        number = 1
        for key, item in items:
            name = key
            if _redacted(key, secrets) != key:
                while True:
                    name = _REDACTED if number == 1 else f"{_REDACTED}{number}"
                    number += 1
                    if name not in taken:
                        break
                taken.add(name)
            result[name] = _redacted(item, secrets)
        return result
    if isinstance(value, list):
        return [_redacted(item, secrets) for item in cast("list[object]", value)]
    return value


def _error_response(call: _Call, response: httpx.Response) -> httpx.Response:
    """The response an error carries: a sanitized copy for a private-body call, else the response."""
    return _sanitized_response(call, response) if call.private_body else response


def _sanitized_response(call: _Call, response: httpx.Response) -> httpx.Response:
    """The whole response of a private-body call, sanitized to build an error: the status code kept,
    each header whose name contains a secret dropped, the other values redacted, and the body
    redacted structurally (JSON serialised again; ``[redacted]`` when it is not JSON, was cut at the
    size limit or is empty). Every error of these calls is built from this response only.
    """
    if not response.content:
        content = _REDACTED.encode()
    else:
        try:
            body = _redacted(decode_json_bytes(response.content), call.secrets)
            content = json.dumps(body, separators=(",", ":")).encode("utf-8")
        except (ValueError, RecursionError):
            # Not JSON, or nested past the parser's or the walk's depth limit: not JSON.
            content = _REDACTED.encode()
    headers = {
        name: cast("str", _redacted(value, call.secrets))
        for name, value in response.headers.items()
        if not any(secret and secret.lower() in name.lower() for secret in call.secrets)
        and name.lower() not in ("content-length", "content-encoding", "transfer-encoding")
    }
    return httpx.Response(
        response.status_code, headers=headers, content=content, request=response.request
    )


# Sensitive values are 16+ chars: user handles are 16-byte ids (22 base64url), credential ids 16+ bytes.
_MIN_SECRET_LENGTH = 16
"""Shorter assertion strings (``id``, ``type``, ``public-key``) are not secrets: matching them
would erase error codes such as ``invalid_grant`` (docs/DESIGN.md section 10)."""


def _string_values(value: object) -> list[str]:
    """Every string of at least 16 characters in a nested JSON value (object keys and values),
    so none of it can leak into an error."""
    if isinstance(value, str):
        return [value] if len(value) >= _MIN_SECRET_LENGTH else []
    if isinstance(value, Mapping):
        return [
            text
            for key, item in cast("Mapping[str, object]", value).items()
            for text in (*_string_values(key), *_string_values(item))
        ]
    if isinstance(value, (list, tuple)):
        return [text for item in cast("Sequence[object]", value) for text in _string_values(item)]
    return []


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is empty.")
    return value.strip()


_DECIMAL_TEXT = re.compile(r"-?[0-9]+(\.[0-9]+)?\Z")


def _amount_text(amount: Amount) -> str:
    if isinstance(amount, bool) or not isinstance(amount, (str, int, float, Decimal)):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("amount must be a decimal string, an int, a float or a Decimal.")
    if isinstance(amount, str):
        # Sent as written, so only plain ASCII decimals ("1500.00"): no exponents,
        # underscores, other digits or NaN, which the issuer would read differently.
        text = amount.strip()
        if not _DECIMAL_TEXT.match(text):
            raise ValueError(f"amount must be a decimal number such as '1500.00', got {amount!r}.")
        return text
    try:
        value = Decimal(repr(amount)) if isinstance(amount, float) else Decimal(amount)
    except InvalidOperation as exc:  # pragma: no cover - every int, float and Decimal parses
        raise ValueError(f"amount must be a decimal number, got {amount!r}.") from exc
    if not value.is_finite():
        raise ValueError(f"amount must be a finite number, got {amount!r}.")
    return format(value, "f")


def _kept_request(call: _Call, request: httpx.Request) -> httpx.Request:
    """The request an error or response keeps: without the form body of a token
    request, which carries the code, the PKCE verifier or the refresh token, and
    without the JSON body of an agent consent request (challenge, assertion)."""
    if call.form is None and not call.private_body:
        return request
    headers = request.headers.copy()
    headers.pop("content-length", None)
    return httpx.Request(request.method, request.url, headers=headers)


class _AuthenticationBase:
    """Configuration, request building, response parsing and token checks shared by
    the sync and async classes. Nothing here does I/O."""

    issuer: str
    """The issuer every token must name in ``iss``, without a trailing slash."""
    client_id: str | None
    """The application id: sent with token requests and the default audience."""
    timeout: float | httpx.Timeout
    leeway: float
    """Seconds of clock skew allowed for ``exp``, ``nbf`` and ``iat``."""

    create_pkce = staticmethod(_create_pkce)
    create_state = staticmethod(_create_state)
    create_nonce = staticmethod(_create_nonce)

    def __init__(
        self,
        issuer: str,
        *,
        client_id: str | None,
        timeout: float | httpx.Timeout,
        leeway: float,
    ) -> None:
        self.issuer = normalise_issuer(issuer)
        if client_id is not None and (not isinstance(client_id, str) or not client_id.strip()):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ConfigurationError(
                "client_id is empty: pass your application id or leave it out."
            )
        self.client_id = client_id.strip() if client_id else None
        if isinstance(leeway, bool) or not isinstance(leeway, (int, float)) or not leeway >= 0:  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ConfigurationError("leeway must be 0 or more seconds.")
        self.leeway = float(leeway)
        self.timeout = timeout
        self._cache = IssuerCache()
        self._now: Callable[[], float] = time.time

    def __repr__(self) -> str:
        return f"{type(self).__name__}(issuer={self.issuer!r}, client_id={self.client_id!r})"

    # Requests ---------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.issuer}/{path}"

    def _discovery_call(self) -> _Call:
        return _Call("GET", self._url(_DISCOVERY_PATH))

    def _jwks_call(self, discovery: Discovery) -> _Call:
        return _Call("GET", discovery.jwks_uri or self._url(_JWKS_PATH))

    @staticmethod
    def _exchange_form(
        code: str, code_verifier: str, redirect_uri: str
    ) -> tuple[dict[str, str], tuple[str, ...]]:
        code = _required_text(code, "code")
        code_verifier = _required_text(code_verifier, "code_verifier")
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": _required_text(redirect_uri, "redirect_uri"),
        }
        return form, (code, code_verifier)

    @staticmethod
    def _refresh_form(refresh_token: str) -> tuple[dict[str, str], tuple[str, ...]]:
        refresh_token = _required_text(refresh_token, "refresh_token")
        return {"grant_type": "refresh_token", "refresh_token": refresh_token}, (refresh_token,)

    def _token_call(
        self, discovery: Discovery, form: dict[str, str], secrets: tuple[str, ...]
    ) -> _Call:
        if self.client_id:
            form = {**form, "client_id": self.client_id}
        url = discovery.token_endpoint or self._url(_TOKEN_PATH)
        return _Call("POST", url, form=form, secrets=secrets)

    def _session_call(self, method: str, access_token: str) -> _Call:
        token = _required_text(access_token, "access_token")
        return _Call(method, self._url(_SESSION_PATH), bearer=token, secrets=(token,))

    def _create_step_up_call(
        self,
        access_token: str,
        *,
        action: StepUpAction | str,
        amount: Amount | None,
        currency: str | None,
        return_to: str | None,
    ) -> _Call:
        token = _required_text(access_token, "access_token")
        body: dict[str, object] = {"action": _required_text(action, "action")}
        if amount is not None:
            body["amount"] = _amount_text(amount)
        if currency is not None:
            body["currency"] = currency
        if return_to is not None:
            body["return_to"] = return_to
        return _Call(
            "POST", self._url(_STEP_UP_PATH), bearer=token, json_body=body, secrets=(token,)
        )

    def _retrieve_step_up_call(self, access_token: str, step_up_id: str) -> _Call:
        token = _required_text(access_token, "access_token")
        path = encode_path(_STEP_UP_PATH + "{step_up_id}/", {"step_up_id": step_up_id})
        return _Call("GET", self._url(path), bearer=token, secrets=(token,))

    def _agent_consent_call(
        self,
        access_token: str,
        *,
        challenge: str,
        decision: AgentConsentDecision | str,
        assertion: AgentPasskeyAssertion | Mapping[str, Any] | None,
        scopes: Sequence[AgentConsentScope | str] | None,
        organization_ids: Sequence[str] | None,
        lifetime: int | None,
    ) -> _Call:
        token = _required_text(access_token, "access_token")
        challenge = _required_text(challenge, "challenge")
        decision = _required_text(decision, "decision")
        if decision not in ("approve", "deny"):
            raise ValueError(f"decision must be 'approve' or 'deny', got {decision!r}.")
        body: dict[str, object] = {"challenge": challenge, "decision": decision}
        if assertion is not None:
            try:
                data = (
                    assertion.model_dump(mode="json", by_alias=True, exclude_none=True)
                    if isinstance(assertion, BaseModel)
                    else dict(assertion)
                )
            except Exception:  # a serializer's message may hold a credential
                data = None
            if data is None:
                raise TypeError(_ENCODE_FAILURE)
            body["assertion"] = data
        if scopes is not None:
            if isinstance(scopes, str):
                raise TypeError("scopes must be a list such as ['read', 'act'], not a string.")
            body["scopes"] = list(scopes)
        if organization_ids is not None:
            if isinstance(organization_ids, str):
                raise TypeError("organization_ids must be a list of organization ids.")
            body["organization_ids"] = list(organization_ids)
        if lifetime is not None:
            body["lifetime"] = lifetime
        # Encoded exactly once: the plain body decoded from these bytes is what is sent, and the secrets are
        # read from it, so a caller's object is never serialized a second time.
        sent: dict[str, object] | None
        try:
            sent = cast("dict[str, object]", json.loads(json.dumps(body, separators=(",", ":"))))
        except Exception:  # a serializer's message may hold a credential
            sent = None
        if sent is None:
            raise TypeError(_ENCODE_FAILURE)
        secrets = [token, challenge, *_string_values(sent.get("assertion"))]
        return _Call(
            "POST",
            self._url(_AGENT_CONSENT_PATH),
            bearer=token,
            json_body=sent,
            secrets=tuple(secrets),
            private_body=True,
        )

    def _agent_approval_options_call(self, access_token: str, challenge: str) -> _Call:
        token = _required_text(access_token, "access_token")
        challenge = _required_text(challenge, "challenge")
        return _Call(
            "POST",
            self._url(_AGENT_APPROVAL_OPTIONS_PATH),
            bearer=token,
            json_body={"challenge": challenge},
            secrets=(token, challenge),
            private_body=True,
        )

    def _build(self, call: _Call, client: httpx.Client | httpx.AsyncClient) -> httpx.Request:
        headers = {
            "Accept": "application/json",
            "User-Agent": user_agent(),
            "X-Didit-Client": client_header(),
        }
        if call.bearer is not None:
            headers["Authorization"] = f"Bearer {call.bearer}"
        content: bytes | None = None
        if call.form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            content = urllib.parse.urlencode(call.form).encode("ascii")
        elif call.json_body is not None:
            headers["Content-Type"] = "application/json"
            content = json.dumps(call.json_body, separators=(",", ":")).encode("utf-8")
        return client.build_request(
            call.method, call.url, headers=headers, content=content, timeout=self.timeout
        )

    # Responses --------------------------------------------------------------

    @staticmethod
    def _transport_error(exc: httpx.HTTPError, request: httpx.Request) -> APIConnectionError:
        if isinstance(exc, httpx.TimeoutException):
            return APITimeoutError(request=request)
        return APIConnectionError(request=request)

    @staticmethod
    def _log(
        request: httpx.Request,
        response: httpx.Response,
        started: float,
        call: _Call | None = None,
    ) -> None:
        if log.isEnabledFor(logging.DEBUG):
            request_id = _request_id(response.headers) or "-"
            if call is not None and call.private_body:
                # A consent answer may echo a secret in its request id: the log never records it.
                request_id = cast("str", _redacted(request_id, call.secrets))
            log.debug(
                "%s %s -> %d in %.0f ms (request id %s)",
                request.method,
                request.url.path,
                response.status_code,
                (time.monotonic() - started) * 1000,
                request_id,
            )

    @staticmethod
    def _read(call: _Call, response: httpx.Response) -> object:
        if not response.is_success:
            if call.private_body:
                # Every error of a consent call is built from a sanitized copy only.
                response = _sanitized_response(call, response)
                private_body: object = (
                    _REDACTED
                    if response.content == _REDACTED.encode()
                    else decode_json_bytes(response.content)
                )
                raise make_status_error(response, private_body)
            body: object
            try:
                body = decode_json_bytes(response.content)
            except (ValueError, RecursionError):
                body = response.text or None
            raise make_status_error(response, body, redact=call.secrets)
        if response.status_code == 204 or not response.content:
            return None
        parse_error: ValueError | RecursionError | None = None
        try:
            return decode_json_bytes(response.content)
        except (ValueError, RecursionError) as exc:
            parse_error = exc
        # Raised outside the except block: the parser's error quotes the raw input, so for a consent
        # call it is neither the cause nor the context.
        kept = _error_response(call, response)
        error = APIResponseValidationError(
            response=kept,
            message=(
                f"Expected a JSON response from {call.method} {httpx.URL(call.url).path}, "
                f"got {kept.headers.get('content-type', 'no content type')}."
            ),
        )
        if call.private_body:
            raise error
        raise error from parse_error

    def _consent(self, call: _Call, response: httpx.Response) -> AgentConsentResponse:
        """The approved or the denied answer, told apart by shape (no discriminator)."""
        data = self._read(call, response)
        if isinstance(data, dict):
            fields = cast("dict[str, Any]", data)
            if "code" in fields:
                return cast("AgentConsentResponse", validate_response(AgentConsentApproved, fields))
            if "status" in fields:
                return cast("AgentConsentResponse", validate_response(AgentConsentDenied, fields))
        raise APIResponseValidationError(
            response=_error_response(call, response),
            message=(
                f"Expected an approved (code) or denied (status) answer from {call.method} "
                f"{httpx.URL(call.url).path}."
            ),
        )

    def _model(self, call: _Call, response: httpx.Response, model: type[ModelT]) -> ModelT:
        data = self._read(call, response)
        if not isinstance(data, dict):
            raise APIResponseValidationError(
                response=_error_response(call, response),
                message=f"Expected a JSON object from {call.method} {httpx.URL(call.url).path}.",
            )
        return cast("ModelT", validate_response(model, cast("dict[str, Any]", data)))

    def _store_discovery(self, call: _Call, response: httpx.Response) -> Discovery:
        discovery = parse_discovery(self._read(call, response))
        if discovery is None:
            raise APIResponseValidationError(
                response=response, message="The issuer's discovery document is not a JSON object."
            )
        if discovery.issuer is None:
            raise APIResponseValidationError(
                response=response,
                message=f"The discovery document at {call.url} names no issuer.",
            )
        if discovery.issuer != self.issuer:
            raise ConfigurationError(
                f"The discovery document at {call.url} names the issuer {discovery.issuer!r}, "
                f"not {self.issuer!r}. Configure Authentication with {discovery.issuer!r} "
                "(an application's issuer changes when its custom domain is activated)."
            )
        # Codes and refresh tokens go to the token endpoint, and the keys decide which
        # tokens are trusted: neither may downgrade to plain http, and tokens never
        # leave the issuer's own origin.
        issuer = httpx.URL(self.issuer)
        for name, value, same_origin in (
            ("token_endpoint", discovery.token_endpoint, True),
            ("jwks_uri", discovery.jwks_uri, False),
        ):
            if value is None:
                continue
            url = httpx.URL(value)
            if url.scheme != "https" and url.scheme != issuer.scheme:
                raise APIResponseValidationError(
                    response=response,
                    message=f"The discovery document's {name} {value!r} does not use https.",
                )
            if same_origin and (url.scheme, url.host, url.port) != (
                issuer.scheme,
                issuer.host,
                issuer.port,
            ):
                raise APIResponseValidationError(
                    response=response,
                    message=(
                        f"The discovery document's {name} {value!r} is not on the issuer's "
                        f"origin {self.issuer!r}."
                    ),
                )
        return self._cache.store_discovery(discovery, response.headers)

    def _keys_unavailable(self) -> APIConnectionError:
        discovery = self._cache.discovery()
        url = (discovery.jwks_uri if discovery else None) or self._url(_JWKS_PATH)
        return APIConnectionError(
            request=httpx.Request("GET", url),
            message=(
                "The issuer's keys could not be fetched less than a minute ago; the next "
                "attempt is made once that minute has passed."
            ),
        )

    def _store_key_set(self, call: _Call, response: httpx.Response) -> KeySet:
        key_set = parse_key_set(self._read(call, response))
        if key_set is None:
            raise APIResponseValidationError(
                response=response, message='The issuer\'s JWKS is not a key set ({"keys": [...]}).'
            )
        return self._cache.store_key_set(key_set, response.headers)

    # Token checks -----------------------------------------------------------

    def _audience(self, audience: Audience | None, *, required: bool) -> tuple[str, ...] | None:
        if audience is None:
            if self.client_id:
                return (self.client_id,)
            if required:
                raise ConfigurationError(
                    "verify_id_token needs the audience: pass audience=<application id>, "
                    "or client_id=<application id> to the Authentication client."
                )
            return None
        values = (audience,) if isinstance(audience, str) else tuple(audience)
        if not values or any(not isinstance(v, str) or not v for v in values):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("audience must be a non-empty string or a list of them.")
        return values

    @staticmethod
    def _nonce(nonce: str | None) -> str | None:
        if nonce is not None and (not isinstance(nonce, str) or not nonce):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("nonce is empty: pass the nonce of this sign-in, or None.")
        return nonce

    def _finish(
        self,
        parsed: ParsedToken,
        key_set: KeySet,
        model: type[ModelT],
        *,
        kind: TokenKind,
        audience: tuple[str, ...] | None,
        nonce: str | None,
    ) -> ModelT:
        key = key_set.public_key(parsed.kid)
        if not verify_es256(key, parsed.signing_input, parsed.signature):
            raise TokenVerificationError(
                "invalid_signature", "The token's signature does not verify with the issuer's key."
            )
        check_claims(
            parsed.claims,
            kind=kind,
            issuer=self.issuer,
            audience=audience,
            nonce=nonce,
            leeway=self.leeway,
            now=self._now(),
        )
        return cast("ModelT", validate_response(model, parsed.claims))


class Authentication(_AuthenticationBase):
    """Didit Authentication for your backend: verify the tokens your application's
    issuer signs and call its token, session and step-up endpoints.

        from didit.authentication import Authentication

        auth = Authentication.from_publishable_key("pk_live_...", client_id=APPLICATION_ID)
        claims = auth.verify_access_token(access_token)
        print(claims.sub, claims.vendor_data)

    It never takes or sends your Didit API key. Discovery and the issuer's keys
    are fetched on first use and cached; one instance per process is the
    intended use and is thread safe. Token verification needs the ``auth``
    extra: ``pip install 'didit-sdk[auth]'``.
    """

    _client: httpx.Client

    def __init__(
        self,
        issuer: str,
        *,
        client_id: str | None = None,
        http_client: httpx.Client | None = None,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        leeway: float = DEFAULT_LEEWAY,
    ) -> None:
        """``issuer`` is the application's issuer: ``https://<slug>.auth.didit.me``,
        ``https://<slug>.sandbox.auth.didit.me`` or its active custom domain.
        ``client_id`` is the application id; when set it is sent with token
        requests (the issuer checks it) and is the default audience."""
        super().__init__(issuer, client_id=client_id, timeout=timeout, leeway=leeway)
        if http_client is not None and not isinstance(http_client, httpx.Client):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ConfigurationError(
                "http_client must be an httpx.Client (use AsyncAuthentication for httpx.AsyncClient)."
            )
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(follow_redirects=False)
        self._lock = threading.Lock()

    @classmethod
    def from_publishable_key(
        cls,
        publishable_key: str,
        *,
        client_id: str | None = None,
        http_client: httpx.Client | None = None,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        leeway: float = DEFAULT_LEEWAY,
    ) -> Self:
        """The client for the issuer a ``pk_live_`` or ``pk_test_`` publishable key carries."""
        return cls(
            issuer_from_publishable_key(publishable_key),
            client_id=client_id,
            http_client=http_client,
            timeout=timeout,
            leeway=leeway,
        )

    def close(self) -> None:
        """Close the HTTP connection pool (only if this client created it)."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # Tokens -----------------------------------------------------------------

    def verify_access_token(
        self, token: str, audience: Audience | None = None
    ) -> AccessTokenClaims:
        """Verify an access token offline and return its claims.

        Checks, in order: the header (``alg`` ES256 only, so ``none``, HS*, RS*,
        PS*, EdDSA and every other algorithm are refused; ``typ`` ``at+jwt``), the
        ES256 signature against the issuer's published key with the token's
        ``kid``, then ``iss`` (equal to the issuer), ``sub``, ``exp``, ``nbf`` and
        ``iat`` (with ``leeway`` seconds of clock skew) and, when ``audience`` is
        given or ``client_id`` is configured, ``aud``.

        An offline check cannot see a session revoked a moment ago: access
        tokens expire within five minutes. Call ``get_session`` when the action
        needs an instant revocation check.

        Raises :class:`TokenVerificationError` with a machine-readable ``reason``.
        """
        expected = self._audience(audience, required=False)
        parsed = parse_token(token, "access")
        key_set = self._key_set_for(parsed.kid)
        return self._finish(
            parsed, key_set, AccessTokenClaims, kind="access", audience=expected, nonce=None
        )

    def verify_id_token(
        self, token: str, *, nonce: str | None, audience: Audience | None = None
    ) -> IdTokenClaims:
        """Verify an ID token and return its claims.

        The same checks as :meth:`verify_access_token` (``typ`` must be ``JWT`` or
        absent, never ``at+jwt``), plus ``aud``, which is always checked: pass
        ``audience`` or configure ``client_id``. ``nonce`` must equal the
        ``nonce`` you sent with the authorization request; pass ``None`` only for
        an ID token returned by :meth:`refresh`, which carries no nonce.
        """
        expected = self._audience(audience, required=True)
        nonce = self._nonce(nonce)
        parsed = parse_token(token, "id")
        key_set = self._key_set_for(parsed.kid)
        return self._finish(
            parsed, key_set, IdTokenClaims, kind="id", audience=expected, nonce=nonce
        )

    def exchange_code(self, code: str, *, code_verifier: str, redirect_uri: str) -> TokenResponse:
        """Exchange an authorization code for tokens (``POST token/``, form encoded).

        Check the callback's ``state`` first. The code is single use and expires
        after 60 seconds; ``code_verifier`` is the PKCE verifier of this sign-in
        and ``redirect_uri`` must be exactly the one the sign-in used. Token
        requests are never retried.
        """
        form, secrets = self._exchange_form(code, code_verifier, redirect_uri)
        call = self._token_call(self._discovery(), form, secrets)
        return self._model(call, self._send(call), TokenResponse)

    def refresh(self, refresh_token: str) -> TokenResponse:
        """Swap a refresh token for new tokens (``POST token/``, form encoded).

        Refresh tokens are single use: replace both tokens with the result.
        Serialise refreshes for one session (one at a time, across processes
        and browser tabs), because presenting a refresh token that was already
        used revokes the whole session. For the same reason this request is
        never retried; if its outcome is unknown, sign the person in again.
        """
        form, secrets = self._refresh_form(refresh_token)
        call = self._token_call(self._discovery(), form, secrets)
        return self._model(call, self._send(call), TokenResponse)

    # Sessions and step-ups --------------------------------------------------

    def get_session(self, access_token: str) -> AuthenticationSession:
        """The live session behind ``access_token`` (``GET session/``).

        The instant revocation check: unlike :meth:`verify_access_token` it fails
        (``AuthenticationError``, HTTP 401) as soon as the session is revoked,
        expired or idle, or the token was replaced by a refresh. Agent access
        tokens are refused here.
        """
        call = self._session_call("GET", access_token)
        return self._model(call, self._send(call), AuthenticationSession)

    def revoke_session(self, access_token: str) -> None:
        """Sign the person out: revoke the session behind ``access_token`` (``DELETE session/``)."""
        call = self._session_call("DELETE", access_token)
        self._read(call, self._send(call))

    def create_step_up(
        self,
        access_token: str,
        *,
        action: StepUpAction | str,
        amount: Amount | None = None,
        currency: str | None = None,
        return_to: str | None = None,
    ) -> StepUp:
        """Ask whether the person must verify before a sensitive action (``POST step-up/``).

        ``action`` is ``payout`` (with ``amount`` and an optional three-letter
        ``currency``), ``bank`` or ``contact``. ``return_to`` is where the person
        comes back after verifying and must be one of the application's
        registered redirect URIs; the issuer currently requires it on every
        call and answers HTTP 400 (``BadRequestError``) without it.

        ``required=False`` means no rule applies and the action may go ahead.
        Otherwise send the person to ``verification_url``; they return to
        ``return_to`` with ``step_up=<id>&status=approved``, which proves
        nothing: call :meth:`retrieve_step_up` and act only on status
        ``approved``.
        """
        call = self._create_step_up_call(
            access_token, action=action, amount=amount, currency=currency, return_to=return_to
        )
        return self._model(call, self._send(call), StepUp)

    def retrieve_step_up(self, access_token: str, step_up_id: str) -> StepUp:
        """Read a step-up (``GET step-up/{id}/``) with a token of the session that
        asked for it. Act only when its status is ``approved`` (:attr:`StepUp.approved`);
        ``pending``, ``review``, ``declined``, ``expired`` and ``superseded`` all mean no."""
        call = self._retrieve_step_up_call(access_token, step_up_id)
        return self._model(call, self._send(call), StepUp)

    def submit_agent_consent(
        self,
        access_token: str,
        *,
        challenge: str,
        decision: AgentConsentDecision | str,
        assertion: AgentPasskeyAssertion | Mapping[str, Any] | None = None,
        scopes: Sequence[AgentConsentScope | str] | None = None,
        organization_ids: Sequence[str] | None = None,
        lifetime: int | None = None,
    ) -> AgentConsentResponse:
        """Record the signed-in person's decision on an agent's request (``POST agents/consent/``).

        ``access_token`` is the person's access token and ``challenge`` the pending
        agent request secret. ``decision`` is ``approve`` or ``deny``. When the
        application only lets humans approve, an approval needs a fresh
        ``assertion`` (from :meth:`create_agent_approval_options`); a denial never
        does. ``scopes`` narrows what the agent asked for (``read``, ``act``),
        ``organization_ids`` names the organizations it may use and ``lifetime``
        is the grant lifetime in seconds (86400, 604800 or 2592000).

        Returns :class:`AgentConsentApproved` (``code``, ``redirect_uri``,
        ``state``; no token) or :class:`AgentConsentDenied`; test with
        ``isinstance``. Never retried, and the challenge and assertion are never
        logged or kept on errors. HTTP 400 ``invalid_grant`` means the challenge is
        invalid or already used; HTTP 403 ``passkey_required`` means call
        :meth:`create_agent_approval_options` first.
        """
        call = self._agent_consent_call(
            access_token,
            challenge=challenge,
            decision=decision,
            assertion=assertion,
            scopes=scopes,
            organization_ids=organization_ids,
            lifetime=lifetime,
        )
        return self._consent(call, self._send(call))

    def create_agent_approval_options(
        self, access_token: str, *, challenge: str
    ) -> AgentApprovalOptions:
        """WebAuthn options for the person's fresh approval (``POST agents/consent/passkey/``).

        Pass ``options`` as ``publicKey`` to ``navigator.credentials.get()`` in the
        browser, then send the converted result as ``assertion`` to
        :meth:`submit_agent_consent`. ``challenge`` is the pending agent request
        secret, not the WebAuthn challenge. Never retried or logged.
        """
        call = self._agent_approval_options_call(access_token, challenge)
        return self._model(call, self._send(call), AgentApprovalOptions)

    # I/O ----------------------------------------------------------------------

    def _send(self, call: _Call) -> httpx.Response:
        request = self._build(call, self._client)
        started = time.monotonic()
        failure: APIConnectionError | None = None
        response: httpx.Response | None = None
        try:
            response = self._client.send(request, follow_redirects=False)
        except httpx.HTTPError as exc:
            failure = self._transport_error(exc, _kept_request(call, request))
            if not call.private_body:
                raise failure from exc
        except Exception:
            if not call.private_body:
                raise
            failure = APIConnectionError(request=_kept_request(call, request))
        if failure is not None:
            # Raised outside the handler, so no context and no cause carry the transport's text, which
            # may quote the serialized request.
            raise failure from None
        if response is None:  # pragma: no cover - a failure was raised above
            raise RuntimeError("no response")
        self._log(request, response, started, call)
        response.request = _kept_request(call, request)
        return response

    def _discovery(self) -> Discovery:
        discovery = self._cache.discovery()
        if discovery is not None:
            return discovery
        with self._lock:
            return self._discovery_locked()

    def _discovery_locked(self) -> Discovery:
        discovery = self._cache.discovery()
        if discovery is None:
            call = self._discovery_call()
            discovery = self._store_discovery(call, self._send(call))
        return discovery

    def _key_set_for(self, kid: str) -> KeySet:
        key_set = self._cache.key_set_with(kid)
        if key_set is not None:
            return key_set
        with self._lock:
            if self._cache.key_set_unavailable():
                raise self._keys_unavailable()
            if not self._cache.needs_key_set_fetch(kid):
                return self._cache.current_key_set()
            try:
                call = self._jwks_call(self._discovery_locked())
                return self._store_key_set(call, self._send(call))
            except _FETCH_ERRORS:
                # Counted only when the issuer failed: not for a cancelled call
                # and not for a configuration error, which is raised every time.
                self._cache.key_set_fetch_failed()
                raise


class AsyncAuthentication(_AuthenticationBase):
    """The asyncio variant of :class:`Authentication`, on ``httpx.AsyncClient``.

        auth = AsyncAuthentication.from_publishable_key("pk_live_...", client_id=APPLICATION_ID)
        claims = await auth.verify_access_token(access_token)

    Every method has the same arguments and checks as on :class:`Authentication`.
    """

    _client: httpx.AsyncClient

    def __init__(
        self,
        issuer: str,
        *,
        client_id: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        leeway: float = DEFAULT_LEEWAY,
    ) -> None:
        super().__init__(issuer, client_id=client_id, timeout=timeout, leeway=leeway)
        if http_client is not None and not isinstance(http_client, httpx.AsyncClient):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ConfigurationError(
                "http_client must be an httpx.AsyncClient (use Authentication for httpx.Client)."
            )
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(follow_redirects=False)
        # An asyncio.Lock belongs to one event loop; keep one per loop so that the
        # instance also works across several asyncio.run() calls.
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )

    @classmethod
    def from_publishable_key(
        cls,
        publishable_key: str,
        *,
        client_id: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        leeway: float = DEFAULT_LEEWAY,
    ) -> Self:
        """The client for the issuer a ``pk_live_`` or ``pk_test_`` publishable key carries."""
        return cls(
            issuer_from_publishable_key(publishable_key),
            client_id=client_id,
            http_client=http_client,
            timeout=timeout,
            leeway=leeway,
        )

    async def close(self) -> None:
        """Close the HTTP connection pool (only if this client created it)."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    # Tokens -----------------------------------------------------------------

    async def verify_access_token(
        self, token: str, audience: Audience | None = None
    ) -> AccessTokenClaims:
        """Verify an access token offline and return its claims.

        Checks, in order: the header (``alg`` ES256 only, so ``none``, HS*, RS*,
        PS*, EdDSA and every other algorithm are refused; ``typ`` ``at+jwt``), the
        ES256 signature against the issuer's published key with the token's
        ``kid``, then ``iss`` (equal to the issuer), ``sub``, ``exp``, ``nbf`` and
        ``iat`` (with ``leeway`` seconds of clock skew) and, when ``audience`` is
        given or ``client_id`` is configured, ``aud``.

        An offline check cannot see a session revoked a moment ago: access
        tokens expire within five minutes. Call ``get_session`` when the action
        needs an instant revocation check.

        Raises :class:`TokenVerificationError` with a machine-readable ``reason``.
        """
        expected = self._audience(audience, required=False)
        parsed = parse_token(token, "access")
        key_set = await self._key_set_for(parsed.kid)
        return self._finish(
            parsed, key_set, AccessTokenClaims, kind="access", audience=expected, nonce=None
        )

    async def verify_id_token(
        self, token: str, *, nonce: str | None, audience: Audience | None = None
    ) -> IdTokenClaims:
        """See :meth:`Authentication.verify_id_token`."""
        expected = self._audience(audience, required=True)
        nonce = self._nonce(nonce)
        parsed = parse_token(token, "id")
        key_set = await self._key_set_for(parsed.kid)
        return self._finish(
            parsed, key_set, IdTokenClaims, kind="id", audience=expected, nonce=nonce
        )

    async def exchange_code(
        self, code: str, *, code_verifier: str, redirect_uri: str
    ) -> TokenResponse:
        """See :meth:`Authentication.exchange_code`. Never retried."""
        form, secrets = self._exchange_form(code, code_verifier, redirect_uri)
        call = self._token_call(await self._discovery(), form, secrets)
        return self._model(call, await self._send(call), TokenResponse)

    async def refresh(self, refresh_token: str) -> TokenResponse:
        """See :meth:`Authentication.refresh`: serialise refreshes for one session,
        because reusing a consumed refresh token revokes it. Never retried."""
        form, secrets = self._refresh_form(refresh_token)
        call = self._token_call(await self._discovery(), form, secrets)
        return self._model(call, await self._send(call), TokenResponse)

    # Sessions and step-ups --------------------------------------------------

    async def get_session(self, access_token: str) -> AuthenticationSession:
        """See :meth:`Authentication.get_session`."""
        call = self._session_call("GET", access_token)
        return self._model(call, await self._send(call), AuthenticationSession)

    async def revoke_session(self, access_token: str) -> None:
        """See :meth:`Authentication.revoke_session`."""
        call = self._session_call("DELETE", access_token)
        self._read(call, await self._send(call))

    async def create_step_up(
        self,
        access_token: str,
        *,
        action: StepUpAction | str,
        amount: Amount | None = None,
        currency: str | None = None,
        return_to: str | None = None,
    ) -> StepUp:
        """See :meth:`Authentication.create_step_up`: the issuer currently requires
        ``return_to``, and the backend acts only on status ``approved``."""
        call = self._create_step_up_call(
            access_token, action=action, amount=amount, currency=currency, return_to=return_to
        )
        return self._model(call, await self._send(call), StepUp)

    async def retrieve_step_up(self, access_token: str, step_up_id: str) -> StepUp:
        """See :meth:`Authentication.retrieve_step_up`: act only on status ``approved``."""
        call = self._retrieve_step_up_call(access_token, step_up_id)
        return self._model(call, await self._send(call), StepUp)

    async def submit_agent_consent(
        self,
        access_token: str,
        *,
        challenge: str,
        decision: AgentConsentDecision | str,
        assertion: AgentPasskeyAssertion | Mapping[str, Any] | None = None,
        scopes: Sequence[AgentConsentScope | str] | None = None,
        organization_ids: Sequence[str] | None = None,
        lifetime: int | None = None,
    ) -> AgentConsentResponse:
        """See :meth:`Authentication.submit_agent_consent`. Never retried."""
        call = self._agent_consent_call(
            access_token,
            challenge=challenge,
            decision=decision,
            assertion=assertion,
            scopes=scopes,
            organization_ids=organization_ids,
            lifetime=lifetime,
        )
        return self._consent(call, await self._send(call))

    async def create_agent_approval_options(
        self, access_token: str, *, challenge: str
    ) -> AgentApprovalOptions:
        """See :meth:`Authentication.create_agent_approval_options`. Never retried."""
        call = self._agent_approval_options_call(access_token, challenge)
        return self._model(call, await self._send(call), AgentApprovalOptions)

    # I/O ----------------------------------------------------------------------

    async def _send(self, call: _Call) -> httpx.Response:
        request = self._build(call, self._client)
        started = time.monotonic()
        failure: APIConnectionError | None = None
        response: httpx.Response | None = None
        try:
            response = await self._client.send(request, follow_redirects=False)
        except httpx.HTTPError as exc:
            failure = self._transport_error(exc, _kept_request(call, request))
            if not call.private_body:
                raise failure from exc
        except Exception:
            if not call.private_body:
                raise
            failure = APIConnectionError(request=_kept_request(call, request))
        if failure is not None:
            # Raised outside the handler, so no context and no cause carry the transport's text, which
            # may quote the serialized request.
            raise failure from None
        if response is None:  # pragma: no cover - a failure was raised above
            raise RuntimeError("no response")
        self._log(request, response, started, call)
        response.request = _kept_request(call, request)
        return response

    def _async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = self._locks.setdefault(loop, asyncio.Lock())
        return lock

    async def _discovery(self) -> Discovery:
        discovery = self._cache.discovery()
        if discovery is not None:
            return discovery
        async with self._async_lock():
            return await self._discovery_locked()

    async def _discovery_locked(self) -> Discovery:
        discovery = self._cache.discovery()
        if discovery is None:
            call = self._discovery_call()
            discovery = self._store_discovery(call, await self._send(call))
        return discovery

    async def _key_set_for(self, kid: str) -> KeySet:
        key_set = self._cache.key_set_with(kid)
        if key_set is not None:
            return key_set
        async with self._async_lock():
            if self._cache.key_set_unavailable():
                raise self._keys_unavailable()
            if not self._cache.needs_key_set_fetch(kid):
                return self._cache.current_key_set()
            try:
                call = self._jwks_call(await self._discovery_locked())
                return self._store_key_set(call, await self._send(call))
            except _FETCH_ERRORS:
                # Counted only when the issuer failed: not for a cancelled call
                # and not for a configuration error, which is raised every time.
                self._cache.key_set_fetch_failed()
                raise
