"""Scoped HTTP adapters for the v0.2 development runner."""

import asyncio
import http.client
import io
import math
import socket
from contextlib import ExitStack, contextmanager
from enum import StrEnum
from time import monotonic
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import httpx

from dfsa.modules.profiling.llm_adapter import (
    CALL_SECONDS, GATEWAY, MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, current_call_deadline,
)
from dfsa.modules.explorer._types import FetchError, FetchProblem
from dfsa.modules.explorer.transport import PinnedHTTPS
from dfsa.modules.explorer.url_policy import check_url_text
from dfsa.modules.search import provider


class PolicyReason(StrEnum):
    POLICY = "approval_policy"
    DIRECT_NETWORK = "direct_network_disabled"
    PAGE_SCOPE = "page_outside_approved_scope"
    DNS = "public_dns_or_url_rejected"
    SEARCH_ENDPOINT = "unapproved_search_endpoint"
    GATEWAY_ENDPOINT = "unapproved_gateway_endpoint"
    BUDGET = "request_budget_exhausted"
    BODY_LIMIT = "response_body_limit"


class LivePolicyError(RuntimeError):
    """The live runner stopped an operation outside its approval or budget."""

    def __init__(self, message, reason=PolicyReason.POLICY):
        super().__init__(message)
        self.reason = reason


class LiveTransport:
    def __init__(self, scope, *, gateway_approved=False):
        self.scope = scope
        self.gateway_approved = gateway_approved
        self.stage = None
        self.search_requests = 0
        self.html_requests = 0
        self.robots_requests = 0
        self._resolve = socket.getaddrinfo
        self._connect = socket.socket.connect

    def network(self):
        return PinnedHTTPS(resolve=self._resolve, connect=self._connect)

    def record_exploration(self, requests, robots_requests):
        self.html_requests = requests - robots_requests
        self.robots_requests = robots_requests

    @contextmanager
    def install(self):
        """Disable raw network access. Callables use the approved transports."""
        def denied(*args, **kwargs):
            raise LivePolicyError("Direct network access is disabled", PolicyReason.DIRECT_NETWORK)

        with ExitStack() as stack:
            for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
                stack.enter_context(patch.object(socket, name, denied))
            for name in ("connect", "connect_ex", "sendto", "sendmsg"):
                if hasattr(socket.socket, name):
                    stack.enter_context(patch.object(socket.socket, name, denied))
            stack.enter_context(patch.object(provider, "urlopen", self.search))
            yield

    def _request(self, url, timeout, headers):
        if not math.isfinite(timeout) or timeout <= 0:
            raise LivePolicyError("Invalid live timeout")
        try:
            return self.network().request(url, deadline=monotonic() + min(timeout, 10), headers=headers)
        except FetchProblem as exc:
            if exc.kind == FetchError.DNS_ERROR:
                raise URLError("Live DNS lookup failed") from None
            raise LivePolicyError("Public DNS or URL policy rejected the request", PolicyReason.DNS) from None
        except TimeoutError:
            raise URLError(TimeoutError("Live HTTPS timed out")) from None
        except (OSError, http.client.HTTPException):
            raise URLError("Live HTTPS failed") from None

    def search(self, request, *, timeout):
        try:
            check_url_text(request.full_url)
            parts = urlsplit(request.full_url)
        except (FetchProblem, ValueError):
            raise LivePolicyError("Only the approved search endpoint is allowed", PolicyReason.SEARCH_ENDPOINT) from None
        if (
            self.stage != "search" or request.get_method() != "GET"
            or (parts.scheme, parts.netloc, parts.path) != ("https", "serpapi.com", "/search.json")
            or parts.fragment
        ):
            raise LivePolicyError("Only the approved search endpoint is allowed", PolicyReason.SEARCH_ENDPOINT)
        if self.search_requests >= 1:
            raise LivePolicyError("Search request budget exhausted", PolicyReason.BUDGET)
        self.search_requests += 1
        with self._request(request.full_url, timeout, {"Accept": "application/json"}) as response:
            if not 200 <= response.code < 300:
                raise HTTPError(provider.SERPAPI_ENDPOINT, response.code, "Search HTTP failure",
                                response.headers, None)
            body = bytearray()
            limit = 1024 * 1024
            while chunk := response.read(min(65536, limit + 1 - len(body))):
                body.extend(chunk)
                if len(body) > limit:
                    raise LivePolicyError("Live response exceeded the byte limit", PolicyReason.BODY_LIMIT)
            lengths = response.headers.get_all("Content-Length", [])
            if lengths and response.headers.get("Transfer-Encoding", "").lower() != "chunked":
                length = lengths[0].strip()
                if (len(lengths) != 1 or not length.isascii() or not length.isdecimal()
                        or len(length) > 20 or len(body) != int(length)):
                    raise URLError("Invalid search response length")
        return io.BytesIO(body)


class GatewayTransport(httpx.AsyncBaseTransport):
    """Route the approved Adapter request through the same pinned TLS primitive."""

    def __init__(self, live):
        self.live = live

    async def handle_async_request(self, request):
        if (
            self.live.stage != "profiling" or not self.live.gateway_approved
            or request.method != "POST" or str(request.url) != GATEWAY
        ):
            raise LivePolicyError("Only the approved Gateway POST is allowed", PolicyReason.GATEWAY_ENDPOINT)
        started = monotonic()
        timeout = request.extensions.get("timeout", {}).get("read")
        deadline = started + min(CALL_SECONDS, timeout if timeout is not None else CALL_SECONDS)
        active = current_call_deadline.get()
        if active is not None:
            deadline = min(deadline, active)
        body = await request.aread()
        if len(body) > MAX_REQUEST_BYTES:
            raise LivePolicyError("Gateway request exceeded the byte limit", PolicyReason.BODY_LIMIT)
        if monotonic() >= deadline:
            raise httpx.ReadTimeout("Gateway deadline before POST", request=request)

        # The pinned connection shares the absolute deadline through DNS, TLS and reads.
        # Drain a cancelled worker before the pipeline can start the next POST.
        worker = asyncio.create_task(asyncio.to_thread(self._post, request, body, deadline))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            while True:
                try:
                    await asyncio.shield(worker)
                    break
                except asyncio.CancelledError:
                    if worker.cancelled():
                        break
                except Exception:
                    break
            raise

    def _post(self, request, body, deadline):
        if monotonic() >= deadline:
            raise httpx.ReadTimeout("Gateway deadline before POST", request=request)
        headers = {name: request.headers[name] for name in (
            "authorization", "content-type", "accept", "accept-encoding",
        )}
        try:
            with self.live.network().post(
                GATEWAY, deadline=deadline, headers=headers, body=body,
            ) as response:
                encoding = response.headers.get("Content-Encoding", "identity")
                result = b""
                if response.code == 200 and encoding.lower() == "identity":
                    result = response.read(MAX_RESPONSE_BYTES + 1)
                    if len(result) > MAX_RESPONSE_BYTES:
                        # A stream keeps the bytes raw so the Adapter enforces its own limit.
                        return httpx.Response(response.code, stream=_RawGatewayResponse(result))
                return httpx.Response(
                    response.code, headers={"Content-Encoding": encoding}, stream=_RawGatewayResponse(result),
                )
        except TimeoutError as exc:
            raise httpx.ReadTimeout("Gateway timeout", request=request) from exc
        except (FetchProblem, OSError, http.client.HTTPException) as exc:
            raise httpx.NetworkError("Gateway transport failed", request=request) from exc


class _RawGatewayResponse(httpx.AsyncByteStream):
    def __init__(self, content):
        self.content = content

    async def __aiter__(self):
        yield self.content
