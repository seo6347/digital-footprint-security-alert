"""v0.3 Discovery query generation policies."""

from __future__ import annotations

ORGANIZATION_ABBREVIATIONS: dict[str, list[str]] = {
    "숭실대학교": ["숭실대"],
    "숭실대": ["숭실대학교"],
}


def build_discovery_queries(name: str, organization: str) -> list[str]:
    """Generate candidate discovery search queries for v0.3.

    Email and laboratory names must NOT be included in query generation.
    """
    clean_name = name.strip()
    clean_org = organization.strip()

    if not clean_name or not clean_org:
        return []

    queries: list[str] = []

    # 1. 공식 명칭 기반 P0 쿼리
    primary_query = f"{clean_name} {clean_org}"
    queries.append(primary_query)

    # 2. 검증된 약어 기반 쿼리 추가
    abbrevs = ORGANIZATION_ABBREVIATIONS.get(clean_org, [])
    for abbrev in abbrevs:
        abbrev_query = f"{clean_name} {abbrev}"
        if abbrev_query not in queries:
            queries.append(abbrev_query)

    return queries