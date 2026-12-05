"""Robots rules for a single approved site. The caller owns transport and pacing."""

import http.client
from urllib.error import URLError

from protego import Protego

from ._types import FetchError, FetchProblem

_ROBOTS_LIMIT = 512 * 1024


class RobotsPolicy:
    def __init__(self, agent, *, approved=True):
        self.agent = agent.split("/", 1)[0]
        self.approved = approved
        self.rules = None
        self.rules_failure = None

    def interval(self, url, open_robots):
        if not self.approved:
            raise FetchProblem(FetchError.BLOCKED_URL, "robots_not_approved")
        if self.rules_failure is not None:
            kind, message = self.rules_failure
            raise FetchProblem(kind, message)
        if self.rules is None:
            try:
                self.rules = _read_robots(open_robots)
            except FetchProblem as exc:
                self.rules_failure = (exc.kind, str(exc))
                raise
            except (OSError, http.client.HTTPException) as exc:
                cause = exc.reason if isinstance(exc, URLError) else exc
                self.rules_failure = (
                    (FetchError.TIMEOUT, "robots_timeout") if isinstance(cause, TimeoutError)
                    else (FetchError.NETWORK_ERROR, "robots_unavailable")
                )
                raise FetchProblem(*self.rules_failure) from None
        if not self.rules.can_fetch(url, self.agent):
            raise FetchProblem(FetchError.BLOCKED_URL, "robots_disallowed")
        rate = self.rules.request_rate(self.agent)
        if self.rules.visit_time(self.agent) or (rate and (rate.start_time or rate.end_time)):
            raise FetchProblem(FetchError.BLOCKED_URL, "robots_time_window")
        interval = self.rules.crawl_delay(self.agent) or 0
        if rate and rate.requests is not None and rate.seconds is not None:
            if rate.requests <= 0:
                raise FetchProblem(FetchError.BLOCKED_URL, "robots_request_rate")
            interval = max(interval, rate.seconds / rate.requests)
        return interval


def _read_robots(open_robots):
    # Approval covers exactly this control resource, outside the page subtree.
    # Redirects cannot expand that approval to another resource or origin.
    with open_robots() as response:
        if response.code in (404, 410):
            return Protego.parse("")
        if response.code in (401, 403) or 300 <= response.code < 400:
            raise FetchProblem(FetchError.BLOCKED_URL, "robots_access_denied")
        if not 200 <= response.code < 300:
            raise FetchProblem(FetchError.NETWORK_ERROR, "robots_unavailable")
        if (len(response.headers.get_all("Content-Type", [])) != 1
                or response.headers.get_content_type() != "text/plain"
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise FetchProblem(FetchError.INVALID_RESPONSE, "robots_invalid_response")
        body = bytearray()
        while chunk := response.read(min(65536, _ROBOTS_LIMIT + 1 - len(body))):
            body.extend(chunk)
            if len(body) > _ROBOTS_LIMIT:
                raise FetchProblem(FetchError.BODY_TOO_LARGE, "robots_body_too_large")
        lengths = response.headers.get_all("Content-Length", [])
        if lengths and (len(lengths) != 1 or lengths[0].strip() != str(len(body))):
            raise FetchProblem(FetchError.INVALID_RESPONSE, "robots_invalid_length")
        try:
            text = body.decode("utf-8-sig")
        except UnicodeError:
            raise FetchProblem(FetchError.INVALID_RESPONSE, "robots_invalid_encoding") from None
        if "\x00" in text:
            raise FetchProblem(FetchError.INVALID_RESPONSE, "robots_invalid_encoding")
        return Protego.parse(text)
