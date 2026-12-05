"""Search history, laboratory selection and server-issued approval."""

import re
from enum import Enum
from ipaddress import ip_address
from typing import Annotated, Literal, Self
from urllib.parse import unquote, urlsplit

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .common import (
    ID, ContractModel, ErrorDetail, RequestContract, Text, require_refs, require_same_request, unique_ids,
    validate_stage_errors,
)


def _site_parts(url: str, *, scope: bool = False, allow_http: bool = False) -> tuple[str, str, str]:
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise ValueError("Invalid site URL")
    parts = urlsplit(url)
    schemes = {"http", "https"} if allow_http else {"https"}
    default_port = 80 if parts.scheme == "http" else 443
    if (parts.scheme not in schemes or not parts.hostname or parts.port not in (None, default_port)
            or "@" in parts.netloc or "%" in parts.netloc or parts.netloc.endswith(":")
            or "#" in url or (scope and "?" in url)):
        raise ValueError("Expected a named HTTPS URL without credentials or a fragment")
    host = parts.hostname.encode("idna").decode("ascii").lower()
    if scope and host == "serpapi.com":
        raise ValueError("The search provider cannot be an approved laboratory")
    try:
        ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("Expected a named HTTPS host")
    labels = host.split(".")
    if len(labels) < 2 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in labels):
        raise ValueError("Invalid HTTPS host")
    path = parts.path or "/"
    if re.search(r"%(?:2f|5c|25)|%(?![0-9a-f]{2})", path, re.IGNORECASE):
        raise ValueError("Ambiguous site URL path")
    path = unquote(path, errors="strict")
    if ("//" in path or any(piece in {".", ".."} for piece in path.split("/"))
            or any(char in "\\;?#" or ord(char) <= 32 or ord(char) == 127 for char in path)):
        raise ValueError("Ambiguous site URL path")
    return host, path, parts.query


def scope_contains(scope_url: str, url: str) -> bool:
    host, path, _ = _site_parts(scope_url, scope=True)
    target_host, target_path, _ = _site_parts(url)
    return host == target_host and (target_path.startswith(path) if path.endswith("/") else path == target_path)


def validate_source_url(url: str) -> str:
    _site_parts(url)
    return url


class DiscoveryStatus(str, Enum):
    NOT_RUN = "not_run"
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"


class Discoverability(str, Enum):
    NOT_RUN = "not_run"
    FOUND = "found"
    NOT_FOUND = "not_found"
    INDETERMINATE = "indeterminate"


class ApprovedTargetMatch(str, Enum):
    NOT_APPLICABLE = "not_applicable"
    MATCHED = "matched"
    NOT_MATCHED = "not_matched"
    INDETERMINATE = "indeterminate"


class DiscoveryRequest(RequestContract):
    name: Text
    official_organization: Text
    verified_abbreviation: Text | None = None


class QueryExecution(ContractModel):
    query_id: ID
    variant: Literal["official_name", "verified_abbreviation"]
    text: Text
    provider: ID
    status: Literal["success", "failed"]


class QueryReference(ContractModel):
    query_id: ID
    provider_rank: Annotated[int, Field(strict=True, ge=1)]


class SearchResult(ContractModel):
    search_result_id: ID
    url: Text
    discovered_by: list[QueryReference] = Field(min_length=1)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        _site_parts(value, allow_http=True)
        return value


class LaboratoryCandidate(ContractModel):
    candidate_id: ID
    main_url: Text
    search_result_ids: list[ID] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_main_url(self) -> Self:
        _site_parts(self.main_url, scope=True)
        return self


class _ApprovalInput(ContractModel):
    scope_url: Text

    @field_validator("scope_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        _site_parts(value, scope=True)
        return value


class SearchCandidateApproval(_ApprovalInput):
    origin: Literal["search_candidate"]
    candidate_id: ID


class DirectURLApproval(_ApprovalInput):
    origin: Literal["direct_url"]


ApprovalInput = Annotated[SearchCandidateApproval | DirectURLApproval, Field(discriminator="origin")]


class LaboratoryApproval(RequestContract):
    laboratory_id: ID
    origin: Literal["search_candidate", "direct_url"]
    main_url: Text
    scope_url: Text
    approved_at: AwareDatetime
    candidate_id: ID | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        main = _site_parts(self.main_url, scope=True)
        scope = _site_parts(self.scope_url, scope=True)
        if not scope_contains(self.scope_url, self.main_url):
            raise ValueError("Approved main URL must be within the approved scope")
        if self.origin == "search_candidate":
            if self.candidate_id is None:
                raise ValueError("Search approval requires its laboratory candidate")
        elif self.candidate_id is not None or main != scope:
            raise ValueError("Direct approval uses the supplied main URL as its scope")
        return self


class DiscoveryReport(RequestContract):
    status: DiscoveryStatus
    outcome: Discoverability
    queries: list[QueryExecution] = Field(default_factory=list)
    results: list[SearchResult] = Field(default_factory=list)
    candidates: list[LaboratoryCandidate] = Field(default_factory=list)
    errors: list[ErrorDetail] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_report(self) -> Self:
        validate_stage_errors(self.errors, "discovery")
        query_ids = unique_ids(self.queries, "query_id")
        unique_ids(self.queries, "variant")
        result_ids = unique_ids(self.results, "search_result_id")
        result_urls = {item.search_result_id: _site_parts(item.url, allow_http=True) for item in self.results}
        unique_ids(self.candidates, "candidate_id")
        successful = {query.query_id for query in self.queries if query.status == "success"}
        if len({" ".join(query.text.split()).casefold() for query in self.queries}) != len(query_ids):
            raise ValueError("Discovery queries must be distinct")
        for result in self.results:
            require_refs([ref.query_id for ref in result.discovered_by], successful, "Search result")
        for candidate in self.candidates:
            require_refs(candidate.search_result_ids, result_ids, "Laboratory candidate")
            host, path, _ = _site_parts(candidate.main_url, scope=True)
            for reference in candidate.search_result_ids:
                result_host, result_path, _ = result_urls[reference]
                if result_host != host or not (result_path == path or result_path.startswith(path.rstrip("/") + "/")):
                    raise ValueError("Laboratory candidate must cite results within its site path")
        if any(error.query_id is not None and error.query_id not in query_ids for error in self.errors):
            raise ValueError("Discovery error references an unknown query")
        if self.status == DiscoveryStatus.NOT_RUN:
            if self.queries or self.results or self.candidates or self.errors or self.outcome != Discoverability.NOT_RUN:
                raise ValueError("Unexecuted discovery has no search output")
            return self
        if self.queries and not any(query.variant == "official_name" for query in self.queries):
            raise ValueError("Executed discovery requires the official-name query")
        if not self.queries and not self.errors:
            raise ValueError("Executed discovery requires queries or a startup error")
        if not successful:
            expected = DiscoveryStatus.FAILED
        elif self.errors or successful != query_ids:
            expected = DiscoveryStatus.PARTIAL_SUCCESS
        else:
            expected = DiscoveryStatus.SUCCESS
        outcome = Discoverability.INDETERMINATE
        if self.candidates:
            outcome = Discoverability.FOUND
        elif expected == DiscoveryStatus.SUCCESS:
            outcome = Discoverability.NOT_FOUND
        if self.status != expected or self.outcome != outcome:
            raise ValueError("Discovery status or outcome contradicts the search history")
        return self

    def target_match(self, approval: LaboratoryApproval | None) -> ApprovedTargetMatch:
        if approval is None:
            return ApprovedTargetMatch.NOT_APPLICABLE
        require_same_request(self, approval)
        main = _site_parts(approval.main_url, scope=True)
        matching = {
            candidate.candidate_id for candidate in self.candidates
            if _site_parts(candidate.main_url, scope=True) == main
        }
        if approval.origin == "search_candidate" and approval.candidate_id not in matching:
            raise ValueError("Approval must match the selected laboratory candidate")
        if matching or any(_site_parts(item.url, allow_http=True) == main for item in self.results):
            return ApprovedTargetMatch.MATCHED
        if self.status == DiscoveryStatus.NOT_RUN:
            return ApprovedTargetMatch.NOT_APPLICABLE
        if self.status == DiscoveryStatus.SUCCESS:
            return ApprovedTargetMatch.NOT_MATCHED
        return ApprovedTargetMatch.INDETERMINATE
