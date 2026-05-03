"""OpenEMR SMART Backend Services token client + base HTTP client.

Documented gap (AUDIT.md s1.1, ARCHITECTURE.md "Demo-Stage Simplifications" #3):
this uses the `client_credentials` grant type via SMART Backend Services
(JWT-signed client assertion in lieu of a shared client_secret). The issued
token is categorically authorized by scope (e.g., `system/Patient.read`)
but does not bind the call to the requesting physician's identity. The closure
path is the Authorization Code flow — see CHANGES.md s3.

Token request flow (SMART Backend Services, RFC 7523):
  1. Build a short-lived JWT (RS384, kid matches the registered JWKS)
        header  : { alg=RS384, kid=<OPENEMR_JWT_KID>, typ=JWT }
        payload : { iss=client_id, sub=client_id, aud=token_url,
                    jti=<random>, exp=<now+60s>, iat=<now> }
  2. Sign with the private key at OPENEMR_PRIVATE_KEY_PATH.
  3. POST to {OPENEMR_BASE_URL}/oauth2/{site}/token with:
        grant_type=client_credentials
        scope=<requested scopes>
        client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer
        client_assertion=<the signed JWT>
  4. OpenEMR verifies the JWT signature against the public key registered
     under that kid in the client's JWKS, then issues an access token.

The token client caches the access token until 60s before expiry.

The base HTTP client:
  - wraps httpx.AsyncClient with a per-request timeout
  - injects the bearer token automatically
  - retries transient errors (5xx, network) with exponential backoff
  - never logs request or response bodies (AUDIT.md s1.2 — PHI must stay out of agent logs)
"""
from __future__ import annotations

import asyncio
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import jwt
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import Settings, get_settings
from app.logging_setup import get_logger

log = get_logger("openemr_client")

DEFAULT_TIMEOUT_SECONDS = 10.0
TOKEN_REFRESH_GRACE_SECONDS = 60
JWT_ALG = "RS384"
JWT_LIFETIME_SECONDS = 60  # short-lived; only needs to last through the token request
CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class OpenEMRAuthError(Exception):
    """Token acquisition or refresh failed."""


class OpenEMRAPIError(Exception):
    """OpenEMR returned a non-success status that the caller should handle."""

    def __init__(self, status_code: int, message: str, *, endpoint: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.endpoint = endpoint


class OpenEMRForbiddenError(OpenEMRAPIError):
    """OpenEMR returned 401 or 403. The agent must refuse, not retry."""


@dataclass
class _CachedToken:
    access_token: str
    expires_at_epoch: float

    def is_fresh(self, grace_seconds: int = TOKEN_REFRESH_GRACE_SECONDS) -> bool:
        return time.time() + grace_seconds < self.expires_at_epoch


class _FhirResponseCache:
    """Bounded TTL cache for FHIR GET responses.

    Addresses MVP-feedback s3 ("no caching strategy for multi-patient UC-1 —
    60 sequential calls won't meet the 5-second target without
    parallelization"). Tool calls within a single agent turn are already
    parallelized in graph.py (asyncio.gather). The remaining latency cost
    appears across turns / patients when the same resource is requested
    repeatedly within a short window — e.g., the morning chart-prep flow
    (UC-1) re-hitting the same patient's allergies as the physician asks
    follow-up questions, or panel-wide queries that pull the same set of
    encounters more than once. A small per-process TTL cache absorbs that
    overlap without changing the agent's semantic model: the keyed lookup is
    on `(path, params)`, so any GET for the same FHIR endpoint with the same
    parameters returns the cached response until TTL expires.

    Bounded to MAX_ENTRIES with oldest-first eviction (OrderedDict + LRU
    touch on read). TTL is configurable; setting it to 0 disables the cache
    entirely so it can be turned off in compliance-sensitive environments
    where stale-by-up-to-TTL is unacceptable. Only GETs are cached; the
    agent has no write tools today, but if any are added they will bypass
    the cache by virtue of a different HTTP method.
    """

    MAX_ENTRIES = 256

    def __init__(self, ttl_seconds: int):
        self._ttl = max(0, int(ttl_seconds))
        self._entries: "OrderedDict[tuple, tuple[Any, float]]" = OrderedDict()
        self._hits = 0
        self._misses = 0

    @property
    def enabled(self) -> bool:
        return self._ttl > 0

    @staticmethod
    def _key(path: str, params: dict[str, Any] | None) -> tuple:
        if not params:
            return (path, ())
        # Stable key regardless of dict insertion order; values are
        # stringified to handle ints/strs interchangeably.
        return (path, tuple(sorted((k, str(v)) for k, v in params.items())))

    def get(self, path: str, params: dict[str, Any] | None) -> Any | None:
        if not self.enabled:
            return None
        k = self._key(path, params)
        entry = self._entries.get(k)
        if entry is None:
            self._misses += 1
            return None
        value, expiry = entry
        if time.time() >= expiry:
            self._entries.pop(k, None)
            self._misses += 1
            return None
        self._entries.move_to_end(k)
        self._hits += 1
        return value

    def put(self, path: str, params: dict[str, Any] | None, value: Any) -> None:
        if not self.enabled:
            return
        k = self._key(path, params)
        self._entries[k] = (value, time.time() + self._ttl)
        self._entries.move_to_end(k)
        while len(self._entries) > self.MAX_ENTRIES:
            self._entries.popitem(last=False)

    def stats(self) -> dict[str, int]:
        return {"hits": self._hits, "misses": self._misses, "size": len(self._entries)}


class OpenEMRClient:
    """Async HTTP client for the OpenEMR REST + FHIR APIs.

    Use as a singleton — instantiated once at app startup and shared across
    requests. The token cache is per-instance, so the singleton is what makes
    caching effective.
    """

    def __init__(self, settings: Settings | None = None):
        self._settings = settings or get_settings()
        self._token: _CachedToken | None = None
        self._token_lock = asyncio.Lock()
        self._private_key_pem: bytes | None = None
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(DEFAULT_TIMEOUT_SECONDS),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        self._response_cache = _FhirResponseCache(
            ttl_seconds=self._settings.openemr_fhir_cache_ttl_seconds,
        )

    @property
    def cache_stats(self) -> dict[str, int]:
        return self._response_cache.stats()

    async def aclose(self) -> None:
        await self._http.aclose()

    @property
    def base_url(self) -> str:
        return self._settings.openemr_base_url.rstrip("/")

    @property
    def site(self) -> str:
        return self._settings.openemr_site

    @property
    def token_url(self) -> str:
        return f"{self.base_url}/oauth2/{self.site}/token"

    async def get_token(self) -> str:
        """Return a fresh bearer token, refreshing if needed."""
        async with self._token_lock:
            if self._token and self._token.is_fresh():
                return self._token.access_token
            self._token = await self._fetch_token()
            return self._token.access_token

    def _load_private_key(self) -> bytes:
        """Load the RSA private key for JWT signing.

        Precedence:
          1. OPENEMR_PRIVATE_KEY_PEM (inline) — for production / Railway
          2. OPENEMR_PRIVATE_KEY_PATH (file) — for local development
        """
        if self._private_key_pem is not None:
            return self._private_key_pem

        inline_pem = self._settings.openemr_private_key_pem
        if inline_pem:
            # Railway sometimes serializes multi-line env vars as single-line
            # with literal '\n' escape sequences. Normalize.
            normalized = inline_pem.replace("\\n", "\n")
            self._private_key_pem = normalized.encode("utf-8")
            return self._private_key_pem

        path_str = self._settings.openemr_private_key_path
        if not path_str:
            raise OpenEMRAuthError(
                "No private key configured: set either OPENEMR_PRIVATE_KEY_PEM "
                "(production) or OPENEMR_PRIVATE_KEY_PATH (local dev)."
            )
        path = Path(path_str)
        if not path.is_absolute():
            # Resolve relative paths against the agent/ directory (the working
            # directory in production) so keys/private.pem works in both local
            # dev and deployed contexts.
            path = Path.cwd() / path
        try:
            self._private_key_pem = path.read_bytes()
        except OSError as exc:
            raise OpenEMRAuthError(
                f"Cannot read private key at {path}: {exc}"
            ) from exc
        return self._private_key_pem

    def _build_client_assertion(self) -> str:
        """Construct and sign the SMART Backend Services JWT assertion."""
        now = int(time.time())
        payload = {
            "iss": self._settings.openemr_oauth_client_id,
            "sub": self._settings.openemr_oauth_client_id,
            "aud": self.token_url,
            "jti": secrets.token_hex(16),
            "iat": now,
            "exp": now + JWT_LIFETIME_SECONDS,
        }
        headers = {
            "alg": JWT_ALG,
            "kid": self._settings.openemr_jwt_kid,
            "typ": "JWT",
        }
        try:
            return jwt.encode(
                payload,
                self._load_private_key(),
                algorithm=JWT_ALG,
                headers=headers,
            )
        except Exception as exc:  # noqa: BLE001
            raise OpenEMRAuthError(f"Failed to sign JWT assertion: {exc}") from exc

    async def _fetch_token(self) -> _CachedToken:
        if not self._settings.openemr_enabled:
            raise OpenEMRAuthError(
                "OpenEMR client is not configured: set OPENEMR_BASE_URL, "
                "OPENEMR_OAUTH_CLIENT_ID, OPENEMR_JWT_KID, OPENEMR_PRIVATE_KEY_PATH"
            )

        assertion = self._build_client_assertion()
        data = {
            "grant_type": "client_credentials",
            "scope": self._settings.openemr_oauth_scopes,
            "client_assertion_type": CLIENT_ASSERTION_TYPE,
            "client_assertion": assertion,
        }

        log.info(
            "openemr_token_fetch_start",
            token_url=self.token_url,
            kid=self._settings.openemr_jwt_kid,
        )
        try:
            resp = await self._http.post(
                self.token_url,
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as exc:
            log.error("openemr_token_fetch_network_error", error=str(exc))
            raise OpenEMRAuthError("Network error fetching OpenEMR token") from exc

        if resp.status_code != 200:
            log.error(
                "openemr_token_fetch_failed",
                status_code=resp.status_code,
                # Body may contain error_description; safe at token endpoint (no PHI).
                body=resp.text[:500],
            )
            raise OpenEMRAuthError(
                f"OpenEMR token endpoint returned {resp.status_code}: {resp.text[:200]}"
            )

        payload = resp.json()
        access_token = payload.get("access_token")
        expires_in = payload.get("expires_in", 3600)
        if not isinstance(access_token, str) or not access_token:
            raise OpenEMRAuthError("Token endpoint did not return an access_token")

        log.info("openemr_token_fetch_ok", expires_in=expires_in)
        return _CachedToken(
            access_token=access_token,
            expires_at_epoch=time.time() + float(expires_in),
        )

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        retries: int = 3,
    ) -> Any:
        """Make an authenticated request and return parsed JSON.

        Raises OpenEMRForbiddenError on 401/403 (caller must refuse).
        Raises OpenEMRAPIError on other non-success.
        Body content is never logged.
        """
        # Read-through cache for GETs only. See _FhirResponseCache for
        # rationale (MVP-feedback s3 — UC-1 latency).
        is_cacheable = method.upper() == "GET" and self._response_cache.enabled
        if is_cacheable:
            cached = self._response_cache.get(path, params)
            if cached is not None:
                log.info(
                    "openemr_request_cache_hit",
                    method=method,
                    path=path,
                )
                return cached

        token = await self.get_token()
        url = f"{self.base_url}{path if path.startswith('/') else '/' + path}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }

        attempt_iter = AsyncRetrying(
            stop=stop_after_attempt(retries),
            wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
            retry=retry_if_exception_type((httpx.HTTPError, OpenEMRAPIError)),
            reraise=True,
        )
        async for attempt in attempt_iter:
            with attempt:
                try:
                    resp = await self._http.request(
                        method, url, params=params, headers=headers
                    )
                except httpx.HTTPError as exc:
                    log.warning(
                        "openemr_request_network_error",
                        method=method,
                        path=path,
                        error=str(exc),
                    )
                    raise

                if resp.status_code in (401, 403):
                    log.warning(
                        "openemr_request_forbidden",
                        method=method,
                        path=path,
                        status_code=resp.status_code,
                    )
                    # Forbidden is non-retriable — bubble up so the agent can refuse.
                    raise OpenEMRForbiddenError(
                        resp.status_code,
                        f"OpenEMR returned {resp.status_code} for {method} {path}",
                        endpoint=path,
                    )
                if resp.status_code == 404:
                    log.info(
                        "openemr_request_not_found",
                        method=method,
                        path=path,
                    )
                    raise OpenEMRAPIError(
                        404,
                        f"Resource not found at {path}",
                        endpoint=path,
                    )
                if resp.status_code >= 500:
                    log.warning(
                        "openemr_request_server_error",
                        method=method,
                        path=path,
                        status_code=resp.status_code,
                    )
                    raise OpenEMRAPIError(
                        resp.status_code,
                        f"OpenEMR returned {resp.status_code}",
                        endpoint=path,
                    )
                if resp.status_code >= 400:
                    log.warning(
                        "openemr_request_client_error",
                        method=method,
                        path=path,
                        status_code=resp.status_code,
                    )
                    raise OpenEMRAPIError(
                        resp.status_code,
                        f"OpenEMR returned {resp.status_code}",
                        endpoint=path,
                    )

                log.info(
                    "openemr_request_ok",
                    method=method,
                    path=path,
                    status_code=resp.status_code,
                )
                payload = resp.json()
                if is_cacheable:
                    self._response_cache.put(path, params, payload)
                return payload

        # Unreachable; reraise=True guarantees we either return or raise.
        raise OpenEMRAPIError(0, "Retry loop exhausted without result", endpoint=path)


_singleton: OpenEMRClient | None = None


def get_openemr_client() -> OpenEMRClient:
    """Return the process-wide OpenEMR client singleton."""
    global _singleton
    if _singleton is None:
        _singleton = OpenEMRClient()
    return _singleton


async def close_openemr_client() -> None:
    global _singleton
    if _singleton is not None:
        await _singleton.aclose()
        _singleton = None
