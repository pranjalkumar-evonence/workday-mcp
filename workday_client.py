"""
Workday REST API v1.0 client.

This module centralizes everything needed to talk to Workday's REST API:
  - OAuth2 client_credentials authentication, with token caching/refresh
  - Building fully-qualified request URLs from tenant/host configuration
  - Consistent HTTP error translation into WorkdayAPIError
  - A single async `get()` method used by every tool in tools.py

No tool implementation should call httpx directly — everything goes
through WorkdayClient.get() so auth and error handling stay in one place.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Optional

import httpx

logger = logging.getLogger("workday-mcp.client")


class WorkdayConfigError(Exception):
    """Raised when required Workday environment variables are missing."""


class WorkdayAPIError(Exception):
    """
    Raised when the Workday API returns an error response, or when the
    request could not be completed (network error, bad JSON, etc).

    `status_code` is 0 for transport-level failures (no HTTP response).
    """

    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise WorkdayConfigError(
            f"Missing required environment variable: {name}. "
            "The server needs WORKDAY_TENANT, WORKDAY_HOST, "
            "WORKDAY_CLIENT_ID and WORKDAY_CLIENT_SECRET to be set."
        )
    return value


def _extract_error_detail(response: httpx.Response) -> str:
    """Best-effort extraction of a human-readable message from a Workday error body."""
    try:
        body = response.json()
    except ValueError:
        text = response.text.strip()
        return text[:500] if text else f"HTTP {response.status_code}"

    if isinstance(body, dict):
        for key in ("errors", "error", "message", "detail"):
            if key in body and body[key]:
                value = body[key]
                if isinstance(value, list):
                    first = value[0]
                    if isinstance(first, dict):
                        return str(first.get("error") or first.get("message") or first)
                    return str(first)
                return str(value)

    return str(body)[:500]


class WorkdayClient:
    """
    Thin async wrapper around the Workday REST API v1.0.

    Configuration is read once from environment variables at construction
    time:

      WORKDAY_TENANT         Workday tenant name, e.g. "acme_gms"
      WORKDAY_HOST           Workday API host, e.g.
                              "https://wd2-impl-services1.workday.com"
      WORKDAY_CLIENT_ID      OAuth2 client id for a registered API client
                              (Workday "Registered API Client" / ISU)
      WORKDAY_CLIENT_SECRET  OAuth2 client secret for that API client

    The client uses the OAuth2 client_credentials grant against Workday's
    token endpoint, and caches the resulting bearer token in memory until
    shortly before it expires.
    """

    def __init__(self) -> None:
        self.tenant = _require_env("WORKDAY_TENANT")
        self.host = _require_env("WORKDAY_HOST").rstrip("/")
        self.client_id = _require_env("WORKDAY_CLIENT_ID")
        self.client_secret = _require_env("WORKDAY_CLIENT_SECRET")

        # Common misconfiguration: WORKDAY_HOST already includes the API
        # path (e.g. someone copied the full API base URL instead of just
        # the host). Strip it back off rather than silently doubling it up
        # into something like ".../ccx/api/v1/tenant/ccx/api/v1/tenant".
        api_suffix = f"/ccx/api/v1/{self.tenant}"
        if self.host.endswith(api_suffix):
            logger.warning(
                "WORKDAY_HOST appears to already include the API path (%s). "
                "Stripping it — set WORKDAY_HOST to just the host "
                "(e.g. https://your-instance.workday.com) to avoid this warning.",
                api_suffix,
            )
            self.host = self.host[: -len(api_suffix)]

        # Workday usually follows a predictable {host}/ccx/oauth2/{tenant}/...
        # pattern, but some tenants issue explicit endpoints that differ from
        # this default (custom gateways, non-standard hostnames, etc). If
        # WORKDAY_TOKEN_ENDPOINT / WORKDAY_AUTHORIZATION_ENDPOINT are set,
        # they always win over the guessed URL.
        self.token_url = os.environ.get("WORKDAY_TOKEN_ENDPOINT") or f"{self.host}/ccx/oauth2/{self.tenant}/token"
        self.authorization_url = os.environ.get("WORKDAY_AUTHORIZATION_ENDPOINT") or (
            f"{self.host}/ccx/oauth2/{self.tenant}/authorize"
        )
        # Note: authorization_url is not used by this client today. It's the
        # user-facing login/consent URL for the 3-legged Authorization Code
        # Grant flow. This client only implements 2-legged Client
        # Credentials Grant (see _get_access_token below), which never
        # touches the authorization endpoint. It's captured here so it's
        # ready if that flow gets added later.
        self.api_base = f"{self.host}/ccx/api/v1/{self.tenant}"

        # Workday API Clients can be configured to expect client
        # authentication either as an HTTP Basic header (client_secret_basic,
        # the default here) or as extra fields in the POST body
        # (client_secret_post). If you get a generic 400 "Invalid request"
        # from the token endpoint with the default, set
        # WORKDAY_TOKEN_AUTH_METHOD=post and try again.
        self.token_auth_method = os.environ.get("WORKDAY_TOKEN_AUTH_METHOD", "basic").strip().lower()
        if self.token_auth_method not in ("basic", "post"):
            raise WorkdayConfigError(
                f"WORKDAY_TOKEN_AUTH_METHOD must be 'basic' or 'post', got: {self.token_auth_method!r}"
            )

        # Never log the secret. The URL, client_id, and auth method are safe
        # and are the most useful line when debugging a 400/401 at startup.
        logger.info(
            "Workday client configured: token_url=%s api_base=%s client_id=%s token_auth_method=%s",
            self.token_url,
            self.api_base,
            self.client_id,
            self.token_auth_method,
        )

        self._http = httpx.AsyncClient(timeout=30.0)
        self._token: Optional[str] = None
        self._token_expires_at: float = 0.0
        self._token_lock = asyncio.Lock()

    async def aclose(self) -> None:
        """Release the underlying HTTP connection pool. Call on server shutdown."""
        await self._http.aclose()

    async def _get_access_token(self) -> str:
        """Return a cached bearer token, fetching/refreshing one if needed."""
        async with self._token_lock:
            if self._token and time.monotonic() < self._token_expires_at:
                return self._token

            try:
                if self.token_auth_method == "post":
                    response = await self._http.post(
                        self.token_url,
                        data={
                            "grant_type": "client_credentials",
                            "client_id": self.client_id,
                            "client_secret": self.client_secret,
                        },
                    )
                else:
                    response = await self._http.post(
                        self.token_url,
                        data={"grant_type": "client_credentials"},
                        auth=(self.client_id, self.client_secret),
                    )
            except httpx.RequestError as exc:
                raise WorkdayAPIError(0, f"Could not reach Workday token endpoint: {exc}") from exc

            if response.status_code >= 400:
                raise WorkdayAPIError(
                    response.status_code,
                    f"Workday authentication failed: {_extract_error_detail(response)}",
                )

            try:
                payload = response.json()
            except ValueError as exc:
                raise WorkdayAPIError(response.status_code, f"Non-JSON token response from Workday: {exc}") from exc

            token = payload.get("access_token")
            if not token:
                raise WorkdayAPIError(response.status_code, "Workday token response did not include an access_token")

            expires_in = int(payload.get("expires_in", 3600))
            self._token = token
            # Refresh a bit early so an in-flight request never uses a token
            # that expires mid-call.
            self._token_expires_at = time.monotonic() + max(expires_in - 60, 30)
            return token

    async def get(self, path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """
        Perform an authenticated GET against the Workday REST API v1.0 and
        return the parsed JSON body.

        `path` is relative to the tenant's API base, e.g. "workers" or
        f"workers/{worker_id}". Raises WorkdayAPIError on any failure.
        """
        token = await self._get_access_token()
        url = f"{self.api_base}/{path.lstrip('/')}"

        try:
            response = await self._http.get(
                url,
                params=params,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
            )
        except httpx.RequestError as exc:
            raise WorkdayAPIError(0, f"Could not reach Workday API at {path}: {exc}") from exc

        if response.status_code == 404:
            raise WorkdayAPIError(404, f"Resource not found: {path}")

        if response.status_code == 401:
            # Token may have been revoked/expired server-side; drop the cache
            # so the *next* call re-authenticates. Still fail this call.
            self._token = None
            raise WorkdayAPIError(401, f"Workday rejected the request as unauthorized: {_extract_error_detail(response)}")

        if response.status_code >= 400:
            raise WorkdayAPIError(response.status_code, _extract_error_detail(response))

        try:
            return response.json()
        except ValueError as exc:
            raise WorkdayAPIError(response.status_code, f"Workday returned a non-JSON response: {exc}") from exc