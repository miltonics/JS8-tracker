"""Keep the tracker's web API to the tracker's own page.

The API can transmit (through the confirm-token flow), change the rig's
frequency and switch JS8Call's settings, so another web site open in the
same browser must not be able to use it:

- No CORS headers: a page from another origin can't read our answers, so it
  can't fetch a confirm token and redeem it.
- Host must name this machine (127.0.0.1, localhost, ::1, or a name listed
  in JS8T_ALLOWED_HOSTS). That stops DNS rebinding, where a site points its
  own name at 127.0.0.1 so the browser treats our API as the site's own. A
  request with no Host header is refused too: the check fails closed.
- A request that changes something (anything but GET, HEAD, OPTIONS) is
  refused when the browser says it comes from another site (Origin not ours,
  Origin "null", or Sec-Fetch-Site: cross-site). Plain form posts need no
  CORS preflight, so this is what stops them.

Tools on this machine without a browser (curl, scripts) send no Origin and
are not affected.
"""

from __future__ import annotations

import json
import os
from typing import Iterable, Optional
from urllib.parse import urlsplit

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
ALLOWED_HOSTS: set[str] = {"127.0.0.1", "localhost", "::1"}


def add_hosts(names: Iterable[str]) -> None:
    for n in names:
        n = n.strip().lower().strip("[]")
        if n and n not in ("0.0.0.0", "::"):
            ALLOWED_HOSTS.add(n)


add_hosts(os.environ.get("JS8T_ALLOWED_HOSTS", "").split(","))


def hostname(value: Optional[str]) -> Optional[str]:
    """'127.0.0.1:5000' -> '127.0.0.1', '[::1]:5000' -> '::1'; None if empty or malformed."""
    v = (value or "").strip().lower()
    if not v or any(c in v for c in "/@ \t"):
        return None
    if v.startswith("["):
        end = v.find("]")
        return v[1:end] if end > 0 else None
    return v.split(":", 1)[0] or None


def host_ok(value: Optional[str]) -> bool:
    return hostname(value) in ALLOWED_HOSTS


def origin_ok(origin: str) -> bool:
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and (parts.hostname or "") in ALLOWED_HOSTS


def refusal(method: str, headers: dict) -> Optional[tuple[int, str]]:
    """(status, reason) to refuse a request, or None to let it through."""
    if not host_ok(headers.get("host")):
        return 400, "Host must be this machine (127.0.0.1 or localhost)"
    if method.upper() in SAFE_METHODS:
        return None
    origin = headers.get("origin")
    if origin is not None and not origin_ok(origin):
        return 403, "requests from other web sites are refused"
    if headers.get("sec-fetch-site") == "cross-site":
        return 403, "requests from other web sites are refused"
    return None


class LocalOnlyMiddleware:
    """ASGI middleware applying refusal() to every HTTP request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers: dict[str, str] = {}
        for k, v in scope.get("headers") or []:
            name = k.decode("latin-1").lower()
            if name == "host" and name in headers:      # two Host headers: refuse
                headers[name] = ""
                continue
            headers[name] = v.decode("latin-1")
        bad = refusal(scope.get("method", "GET"), headers)
        if bad is None:
            return await self.app(scope, receive, send)
        status, reason = bad
        body = json.dumps({"detail": reason}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
