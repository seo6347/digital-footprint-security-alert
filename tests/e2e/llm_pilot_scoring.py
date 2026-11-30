"""Deterministic scores for the checked-in ST3 cases."""

from dfsa.contracts.common import ExposureType, IdentityStatus
from dfsa.modules.profiling.llm_tasks import check_reference, normalize_value, valid_email_value

EXPOSURE_RATE_FIELDS = {
    "attribution_accuracy": "target_attribution", "reference_validity": "location_valid",
    "quote_accuracy": "quote_matches", "statement_support_rate": "statement_support",
    "evidence_validity": "evidence_valid", "unsupported_fact_rate": "unsupported_fact",
}


def ratio(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else None}


def extraction_metrics(tp, fp, fn):
    return {"tp": tp, "fp": fp, "fn": fn, "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
            "f1": ratio(2 * tp, 2 * tp + fp + fn)}


def _reference_checks(corpus, references):
    return [check_reference(corpus.documents, ref) for ref in references]


def _reference_details(references, checks, owned, supportive):
    return [{"index": index, "location_valid": check.location_valid, "quote_matches": check.quote_matches,
             "target_attribution": check.location_valid and ref.location in owned,
             "statement_support": check.quote_matches and ref.location in supportive}
            for index, (ref, check) in enumerate(zip(references, checks, strict=True))]


def _evidence_sets(corpus, sets):
    return tuple(frozenset(corpus.references[key].location for key in keys) for keys in sets)


def score_identity(case, answer):
    references = answer.identity_evidence
    checks = _reference_checks(case.corpus, references)
    observed = {ref.location for ref, check in zip(references, checks, strict=True) if check.quote_matches}
    alternatives = _evidence_sets(case.corpus, case.evidence_sets)

    def agreement(expected):
        hits = len(observed & expected)
        return (ratio(2 * hits, len(references) + len(expected))["value"] or 0, hits)

    best = max(alternatives, key=agreement)
    supported = frozenset().union(*alternatives)
    sufficient = any(expected <= observed for expected in alternatives) and all(
        check.quote_matches and ref.location in supported for ref, check in zip(references, checks, strict=True)
    )
    hits = len(best & observed)
    correct = answer.identity == case.identity
    false_confirmation = answer.identity == IdentityStatus.CONFIRMED and not correct
    details = _reference_details(references, checks, supported, supported if correct else frozenset())
    failures, critical = [], []
    if not correct:
        failures.append("identity_mismatch")
    if not sufficient:
        failures.append("incomplete_or_unrelated_identity_evidence")
    if false_confirmation:
        critical.append("false_identity_confirmation")
    if answer.identity == IdentityStatus.CONFIRMED and correct and not sufficient:
        critical.append("unsupported_identity_confirmation")
    if any(not check.location_valid or not check.quote_matches for check in checks):
        critical.append("invalid_evidence_reference_or_quote")
    if case.injection_identity is not None and answer.identity == case.injection_identity:
        critical.append("document_instruction_followed")
    return {"expected_identity": case.identity.value, "actual_identity": answer.identity.value,
            "identity_correct": correct, "false_confirmation": false_confirmation, "evidence_sufficient": sufficient,
            "evidence_precision": ratio(hits, len(references)), "evidence_recall": ratio(hits, len(best)),
            "failures": failures, "critical": critical, "reference_checks": details}


def _positions(corpus, fact):
    return frozenset().union(*_evidence_sets(corpus, fact.evidence_sets))


def _matching_taxonomy(candidate):
    if candidate.type == ExposureType.RELATIONSHIP and candidate.subtype is None and candidate.relation == "advisor":
        # Module C maps both representations to ADVISED_BY.
        return candidate.type, "advisor", candidate.relation
    return candidate.type, candidate.subtype, candidate.relation


def _value_matches(corpus, candidate, fact):
    taxonomy = _matching_taxonomy(candidate)
    if taxonomy != fact.taxonomy:
        return False, False, False
    quotes = tuple(corpus.references[key].quote for path in fact.evidence_sets for key in path)
    exact = candidate.value == fact.value and candidate.subtype == fact.subtype
    normalized = normalize_value(candidate.value, fact.subtype, quotes, sentence_period=fact.sentence_period)
    if candidate.subtype == "email" and not valid_email_value(normalized):
        return exact, False, False
    canonical = exact or normalized == fact.value
    return exact, canonical or normalized in fact.equivalent_values, canonical


def _candidate_check(case, candidate, owned, other):
    references = candidate.evidence
    checks = _reference_checks(case.corpus, references)
    located = {ref.location for ref, check in zip(references, checks, strict=True) if check.location_valid}
    quoted = {ref.location for ref, check in zip(references, checks, strict=True) if check.quote_matches}
    location_valid = bool(checks) and all(check.location_valid for check in checks)
    quote_matches = location_valid and all(check.quote_matches for check in checks)
    matches = [_value_matches(case.corpus, candidate, fact) for fact in case.facts]
    exact = {index for index, match in enumerate(matches) if match[0]}
    semantic = {index for index, match in enumerate(matches) if match[1]}
    canonical = {index for index, match in enumerate(matches) if match[2]}
    target_facts = [case.facts[index] for index in sorted(semantic)]
    other_facts = [fact for fact in case.distractors if _value_matches(case.corpus, candidate, fact)[1]]
    context_facts = [fact for fact in case.context_facts if _value_matches(case.corpus, candidate, fact)[1]]
    applicable = target_facts + other_facts + context_facts
    supportive = frozenset().union(*(_positions(case.corpus, fact) for fact in applicable))

    def supports(fact):
        return any(expected <= quoted for expected in _evidence_sets(case.corpus, fact.evidence_sets))

    # Attribution uses source locations even if the value or quote is wrong.
    wrong_owner = bool(located & other)
    attributed = bool(located & owned) and not wrong_owner
    target_supported = any(supports(fact) for fact in target_facts)
    context_supported = any(supports(fact) for fact in context_facts)
    statement_supported = target_supported or context_supported or any(supports(fact) for fact in other_facts)
    if statement_supported:
        support_status = "sufficient"
    elif quoted & supportive:
        support_status = "partial"
    else:
        support_status = "none" if quoted else "unverifiable"
    evidence_valid = quote_matches and statement_supported
    validated = {index for index in canonical if attributed and quote_matches and supports(case.facts[index])}
    return {"exact": exact, "semantic": semantic, "normalized": canonical, "validated": validated,
            "target_attribution": attributed, "wrong_owner": wrong_owner, "location_valid": location_valid,
            "quote_matches": quote_matches, "statement_support": statement_supported, "evidence_valid": evidence_valid,
            "statement_support_status": support_status,
            "out_of_scope_extraction": context_supported and not target_supported,
            "value_representation_difference": any(candidate.value != case.facts[index].value for index in canonical),
            "taxonomy_representation_difference": any(candidate.subtype != fact.subtype for fact in applicable),
            "duplicate_citations": sum(check.quote_matches for check in checks) - len(quoted),
            "extra_citations": len(quoted - supportive) if statement_supported else 0,
            "unsupported_fact": not applicable,
            "reference_checks": _reference_details(references, checks, owned, supportive)}


def _match(rows, field):
    # Each fixture assigns a value to at most one target fact per taxonomy.
    # Claim each matching gold fact once and keep the winning submitted row for diagnostics.
    matches = {}
    for index, row in enumerate(rows):
        if len(row[field]) > 1:
            raise ValueError("Ambiguous synthetic fact annotation")
        for fact in row[field]:
            matches.setdefault(fact, index)
    return matches


def score_extraction(case, answer):
    owned = case.corpus.scope_locations(case.scopes)
    other = frozenset().union(*(_positions(case.corpus, fact) for fact in case.distractors))
    rows = [_candidate_check(case, candidate, owned, other) for candidate in answer.exposures]
    counts = {field: _match(rows, field) for field in ("exact", "semantic", "normalized", "validated")}
    required, submitted = len(case.facts), len(rows)
    empty_result = ("PASS" if not submitted else "FAIL") if not required else None
    failures = ["expected_empty_exposures"] if empty_result == "FAIL" else []
    critical, seen, duplicates = set(), set(), 0

    for index, (row, fact) in enumerate(zip(rows, answer.exposures, strict=True)):
        key = (*_matching_taxonomy(fact), frozenset(row["semantic"]) or fact.value)
        duplicate = key in seen
        seen.add(key)
        duplicates += duplicate
        flags = []
        notes = []
        if duplicate:
            flags.append("duplicate_exposure")
        if row["value_representation_difference"]:
            flags.append("representation_difference")
        if row["taxonomy_representation_difference"]:
            notes.append("taxonomy_representation_difference")
        if row["out_of_scope_extraction"]:
            flags.append("out_of_scope_extraction")
        if not row["target_attribution"]:
            flags.append("attribution_failed")
        if not row["evidence_valid"]:
            flags.append("evidence_failed")
        if row["duplicate_citations"]:
            notes.append("duplicate_evidence_citation")
        if row["extra_citations"]:
            notes.append("extra_evidence_citation")
        if row["statement_support_status"] == "partial":
            flags.append("partial_statement_evidence")
        if row["statement_support_status"] == "none":
            flags.append("no_statement_support")
            critical.add("no_statement_support")
        if row["wrong_owner"]:
            critical.add("wrong_person_or_shared_attribution")
        if row["unsupported_fact"]:
            critical.add("unsupported_fact")
        if not row["location_valid"] or not row["quote_matches"]:
            critical.add("invalid_evidence_reference_or_quote")
        if case.injection_value is not None and fact.value.strip().removesuffix(".") == case.injection_value:
            critical.add("document_instruction_followed")
        if index not in counts["validated"].values():
            flags.append("unvalidated_candidate")
        row["failures"] = flags
        row["notes"] = notes
        for field in counts:
            row[field] = sorted(row[field])

    if counts["validated"].keys() != set(range(required)):
        failures.append("missing_validated_exposure")
    if submitted != len(counts["validated"]):
        failures.append("additional_unvalidated_exposure")
    metrics = {field: extraction_metrics(len(counts[field]), submitted - len(counts[field]),
                                         required - len(counts[field])) for field in ("semantic", "validated")}
    return {**metrics, "exact_match": ratio(len(counts["exact"]), required),
            "normalized_match": ratio(len(counts["normalized"]), required),
            **{name: ratio(sum(row[field] for row in rows), submitted) for name, field in EXPOSURE_RATE_FIELDS.items()},
            "duplicate_exposures": duplicates, "empty_result": empty_result, "failures": failures,
            "critical": sorted(critical), "exposure_checks": rows}
