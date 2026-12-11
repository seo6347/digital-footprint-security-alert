"""v0.3 Discovery query generation policies."""

from __future__ import annotations

# 팀에서 검증·확인한 기관 약어 매핑 (verified_abbreviation이 비어 있을 때 보조 조회)
ORGANIZATION_ABBREVIATIONS: dict[str, list[str]] = {
    "숭실대학교": ["숭실대"],
    "숭실대": ["숭실대학교"],
}


def _normalize_text(value: str) -> str:
    return " ".join(value.split()).strip()


def _normalize_query_key(text: str) -> str:
    return _normalize_text(text).casefold()


def _resolve_verified_abbreviation(
    clean_org: str,
    verified_abbreviation: str | None,
) -> str | None:
    """Resolve verified abbreviation from request first, falling back to verified org map."""
    if verified_abbreviation is not None:
        norm_given = _normalize_text(verified_abbreviation)
        return norm_given or None

    for raw_abbr in ORGANIZATION_ABBREVIATIONS.get(clean_org, []):
        norm_abbr = _normalize_text(raw_abbr)
        if norm_abbr:
            return norm_abbr

    return None


def build_discovery_queries(
    name: str,
    organization: str,
    verified_abbreviation: str | None = None,
) -> list[str]:
    """Generate deduplicated discovery search queries for v0.3.

    - Uses at most one official-name query and at most one verified-abbreviation query.
    - Deduplicates equivalent queries after whitespace and case normalization.
    - Excludes email addresses and laboratory names.
    """
    clean_name = _normalize_text(name)
    clean_org = _normalize_text(organization)

    if not clean_name or not clean_org:
        return []

    primary_query = _normalize_text(f"{clean_name} {clean_org}")
    queries: list[str] = [primary_query]
    seen_keys: set[str] = {_normalize_query_key(primary_query)}

    chosen_abbr = _resolve_verified_abbreviation(clean_org, verified_abbreviation)
    if chosen_abbr is not None:
        abbr_query = _normalize_text(f"{clean_name} {chosen_abbr}")
        abbr_key = _normalize_query_key(abbr_query)
        if abbr_query and abbr_key not in seen_keys:
            seen_keys.add(abbr_key)
            queries.append(abbr_query)

    return queries