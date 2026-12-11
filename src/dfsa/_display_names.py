"""Recognize explicit bilingual display names without inferring aliases."""

import re


PARENTHETICAL = re.compile(r"([^()（）]+?)\s*[(（]([^()（）]+)[)）]")
HANGUL_NAME = re.compile(r"[가-힣]{2,8}(?: [가-힣]{1,6})?")
LATIN_NAME = re.compile(r"[A-Za-z][A-Za-z'’.-]*(?:[ ,]+[A-Za-z][A-Za-z'’.-]*){1,4}")


def bilingual_name(value: str) -> tuple[str, str] | None:
    match = PARENTHETICAL.fullmatch(value.strip())
    if match is None:
        return None
    left, right = (part.strip() for part in match.groups())
    if (HANGUL_NAME.fullmatch(left) and LATIN_NAME.fullmatch(right)
            or LATIN_NAME.fullmatch(left) and HANGUL_NAME.fullmatch(right)):
        return left, right
    return None
