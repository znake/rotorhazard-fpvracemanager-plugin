"""Minimal urllib transport for the FPVOOE timing API v1.

The client keeps the bearer token private, validates the base URL scheme, and
converts HTTP and network failures into one transport exception carrying the
server status and error code.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Final, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

DEFAULT_TIMEOUT_S: Final = 5.0
ALLOWED_SCHEMES: Final = ("http", "https")


class TransportError(Exception):
    """A failed HTTP request or an unusable response."""

    def __init__(
        self,
        code: str,
        message: str,
        status: Optional[int] = None,
        body: Optional[dict] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.body = body
        self.retry_after = retry_after


@dataclass(frozen=True)
class Response:
    """A parsed HTTP response; ``body`` is ``None`` for empty responses."""

    status: int
    body: Optional[dict]
    retry_after: Optional[float] = None


class TimingClient:
    """Bearer-authenticated JSON client for the FPVOOE timing API v1."""

    def __init__(self, base_url: str, token: str, timeout: float = DEFAULT_TIMEOUT_S) -> None:
        parsed = urlparse(base_url or "")
        if parsed.scheme not in ALLOWED_SCHEMES or not parsed.netloc:
            raise TransportError("INVALID_BASE_URL", "base URL must be an absolute http(s) URL")
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = float(timeout)

    def __repr__(self) -> str:
        """Return a representation that never includes the bearer token."""
        return "TimingClient(base_url=%r)" % self._base_url

    def get(self, path: str) -> Response:
        """Send a GET request and return the parsed response."""
        return self._request("GET", path)

    def post(
        self,
        path: str,
        body_bytes: Optional[bytes] = None,
        idempotency_key: Optional[str] = None,
    ) -> Response:
        """Send a POST request with optional JSON bytes and idempotency key."""
        return self._request("POST", path, body_bytes, idempotency_key)

    def _request(
        self,
        method: str,
        path: str,
        body_bytes: Optional[bytes] = None,
        idempotency_key: Optional[str] = None,
    ) -> Response:
        url = self._base_url + path if path.startswith("/") else self._base_url + "/" + path
        headers = {"Authorization": "Bearer " + self._token, "Accept": "application/json"}
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        request = Request(url, data=body_bytes, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self._timeout) as response:
                status = int(response.status)
                raw = response.read()
        except HTTPError as error:
            raw = error.read()
            body = _parse_object(raw)
            raise TransportError(
                _error_code(body, int(error.code)),
                "request failed with HTTP %s" % error.code,
                status=int(error.code),
                body=body,
                retry_after=_parse_retry_after(error.headers.get("Retry-After")),
            ) from error
        except (URLError, OSError) as error:
            raise TransportError("NETWORK_ERROR", "network request failed") from error
        retry_after = _parse_retry_after(response.headers.get("Retry-After"))
        if status == 204 or not raw:
            return Response(status, None, retry_after)
        body = _parse_object(raw)
        if body is None:
            raise TransportError("INVALID_RESPONSE", "response body is not a JSON object",
                                  status=status, retry_after=retry_after)
        return Response(status, body, retry_after)


def _parse_object(raw: bytes) -> Optional[dict]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _error_code(body: Optional[dict], status: int) -> str:
    if body is not None:
        code = body.get("code")
        if isinstance(code, str) and code:
            return code
    return {
        401: "UNAUTHENTICATED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        410: "GONE",
        429: "RATE_LIMITED",
    }.get(status, "HTTP_ERROR")


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    """Parse a Retry-After header in seconds or HTTP-date form."""
    if value is None:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        seconds = (moment - datetime.now(timezone.utc)).total_seconds()
    return max(0.0, seconds)
