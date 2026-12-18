"""Convert verified personalization context into LLM input."""
from dataclasses import dataclass, field, replace
import re

from datetime import date

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    AnalysisResponse,
)

from dfsa.contracts.v03.profiling import (
    TemporalMeaning,
)

from .personalization_v03 import (
    build_personalization_context,
)

from .llm_contracts_v03 import LLMRequest

from .temporal_v03 import classify_temporal


@dataclass(frozen=True)
class FactBinding:
    """Local mapping from a fact token to verified data."""

    fact_ref: str

    kind: str

    original_id: str

    value: str = field(repr=False)

    category: str

    subtype: str | None = None

    temporal_state: str = "unknown"

    temporal_kind: str | None = None

    temporal_start: str | None = None

    temporal_end: str | None = None

    supporting_claim_ids: tuple[str, ...] = ()

@dataclass(frozen=True)
class PreparedLLMInput:
    """LLM request and locally retained fact bindings."""

    request: LLMRequest

    bindings: dict[
        str,
        dict[str, FactBinding],
    ] = field(repr=False)


def _resolve_temporal(
    temporal: dict | None,
    reference_date: date,
) -> dict:
    """Reuse the verified temporal classification logic."""

    meaning = (
        TemporalMeaning.model_validate(temporal)
        if temporal is not None
        else None
    )

    state = classify_temporal(
        meaning,
        reference_date,
    )

    return {
        "temporal_state": state.value,
        "temporal_kind": (
            meaning.kind
            if meaning is not None
            else None
        ),
        "temporal_start": (
            meaning.start
            if meaning is not None
            else None
        ),
        "temporal_end": (
            meaning.end
            if meaning is not None
            else None
        ),
    }


def _build_claim_fact(
    claim: dict,
    fact_ref: str,
    reference_date: date,
) -> tuple[dict, FactBinding]:

    temporal = _resolve_temporal(
        claim["temporal"],
        reference_date,
    )

    fact = {
        "fact_ref": fact_ref,
        "kind": "claim",
        "category": claim["type"],
        "subtype": claim["subtype"],
        "temporal_state": temporal["temporal_state"],
    }

    binding = FactBinding(
        fact_ref=fact_ref,
        kind="claim",
        original_id=claim["claim_id"],
        value=claim["value"],
        category=claim["type"],
        subtype=claim["subtype"],
        **temporal,
    )

    return fact, binding


def _build_relation_fact(
    relation: dict,
    fact_ref: str,
    reference_date: date,
) -> tuple[dict, FactBinding]:

    temporal = _resolve_temporal(
        relation["temporal"],
        reference_date,
    )

    fact = {
        "fact_ref": fact_ref,
        "kind": "relation",
        "category": relation["kind"],
        "target_kind": relation["to_kind"],
        "temporal_state": temporal["temporal_state"],
    }

    binding = FactBinding(
        fact_ref=fact_ref,
        kind="relation",
        original_id=relation["relation_id"],
        value=relation["to_label"],
        category=relation["kind"],
        **temporal,
    )

    return fact, binding


def build_llm_input(
    request: AnalysisRequest,
    response: AnalysisResponse,
) -> PreparedLLMInput | None:

    contexts = build_personalization_context(
        request,
        response,
    )

    if not contexts:
        return None

    items = []
    bindings = {}

    for context in contexts:

        output_id = context["output_id"]

        reference_date = date.fromisoformat(
            context["reference_date"]
        )

        if output_id in bindings:
            raise ValueError(
                "Duplicate personalization output ID."
            )

        facts = []
        local_bindings = {}

        consumed_relations = set()

        # 1. Process claims and equivalent relations.
        for claim in context["claims"]:

            fact_ref = f"F{len(facts) + 1}"

            equivalent = next(
                (
                    relation
                    for relation in context["relations"]
                    if (
                        relation["relation_id"]
                        not in consumed_relations
                        and _equivalent_claim_relation(
                            claim,
                            relation,
                        )
                    )
                ),
                None,
            )

            if equivalent is not None:

                fact, binding = _build_relation_fact(
                    equivalent,
                    fact_ref,
                    reference_date,
                )

                binding = replace(
                    binding,
                    supporting_claim_ids=(
                        claim["claim_id"],
                    ),
                )

                consumed_relations.add(
                    equivalent["relation_id"]
                )

            else:

                fact, binding = _build_claim_fact(
                    claim,
                    fact_ref,
                    reference_date,
                )

            facts.append(fact)
            local_bindings[fact_ref] = binding

        # 2. Add only relations not already represented.
        for relation in context["relations"]:

            relation_id = relation["relation_id"]

            if relation_id in consumed_relations:
                continue

            fact_ref = f"F{len(facts) + 1}"

            fact, binding = _build_relation_fact(
                relation,
                fact_ref,
                reference_date,
            )

            facts.append(fact)
            local_bindings[fact_ref] = binding

            consumed_relations.add(relation_id)

        # 3. Reject duplicate original references.
        original_refs = [
            (binding.kind, binding.original_id)
            for binding in local_bindings.values()
        ]

        if len(original_refs) != len(set(original_refs)):
            raise ValueError(
                "Duplicate fact bindings."
            )

        if not facts:
            raise ValueError(
                "LLM personalization requires verified facts."
            )

        # 4. Prepare request and local bindings.
        items.append({
            "output_id": output_id,
            "output_type": context["output_type"],
            "facts": facts,
            "rule_output": context["rule_output"],
        })

        bindings[output_id] = local_bindings

    llm_request = LLMRequest.model_validate({
        "language": "ko",
        "items": items,
    })

    return PreparedLLMInput(
        request=llm_request,
        bindings=bindings,
    )


def _normalize_value(value: str) -> str:

    return re.sub(
        r"\s+",
        " ",
        value.strip(),
    ).casefold()


def _equivalent_claim_relation(
    claim: dict,
    relation: dict,
) -> bool:

    # Both records must refer to the same subject.
    if claim["owner_id"] != relation["from_id"]:
        return False

    # Both records must preserve the same temporal meaning.
    if claim["temporal"] != relation["temporal"]:
        return False

    # Require the same verified value.
    if (
        _normalize_value(claim["value"])
        != _normalize_value(relation["to_label"])
    ):
        return False

    claim_type = claim["type"]
    subtype = claim["subtype"]
    relation_kind = relation["kind"]

    if (
        claim_type == "interest"
        and relation_kind == "INTERESTED_IN"
    ):
        return True

    if (
        claim_type == "activity"
        and relation_kind == "PARTICIPATED_IN"
    ):
        return True

    if (
        claim_type == "affiliation"
        and subtype == "laboratory"
        and relation_kind == "MEMBER_OF"
    ):
        return True

    if (
        claim_type == "relationship"
        and subtype == "advisor"
        and relation_kind == "ADVISED_BY"
    ):
        return True

    return False
