"""Conservative static identity rules, without network, LLM or extraction.

P0 supports standalone heading/name fields in bounded cards, rows and items.
Names and university names use NFC, casefold and collapsed whitespace, never
aliases, transliteration or substring matching. Emails match visible complete
addresses (case-insensitively), without plus/dot/domain-only equivalence.

A class or a heading alone does not establish ownership. A region must have one
name anchor and local independent fields, with no nested person regions, shared
chrome or intervening containers joining otherwise unrelated fields. Ambiguous
or unsupported layouts remain uncertain. Returned roots are document-local and
must not be widened by callers. Phase 4 still has to validate each attribution.
"""

from dfsa._documents import ParsedDocument
from dfsa._v01.contracts.common import IdentityStatus, Subject

from ._structure import (
    _Document, _EMAIL, _EMAIL_LABEL, _NAME, _REGIONS, _chrome, _email,
    _name, _normalize, _organization, _person, _property,
)
from ._types import IdentityDecision, IdentityEvidence


def _evidence(unit, kind):
    return IdentityEvidence(kind, unit.block_id, unit.indices)


def verify_identity(subject: Subject, document: ParsedDocument) -> IdentityDecision:
    """Compare parsed body fields and return bounded confirmed scope roots.

    Name + exact visible email takes precedence for namesake disambiguation.
    University-only corroboration requires a single matching name region.
    Missing/contradictory fields and unsupported structure are uncertain.
    Rejection requires one explicit profile with BOTH a different name and a
    different explicitly labeled email, and no target name/email elsewhere.
    """
    def decision(status, reason, evidence=(), roots=()):
        return IdentityDecision(document.source_id, status, (reason,),
                                tuple(evidence), tuple(roots))

    uncertain = IdentityStatus.UNCERTAIN
    name = _normalize(subject.name)
    organization = _normalize(subject.organization)
    email = _normalize(str(subject.email))
    if not name:
        return decision(uncertain, "missing_subject_name")
    tree = _Document(document)
    if not tree.units:
        return decision(uncertain, "no_body_text")
    names = [(unit, value) for unit in tree.units
             if (value := _name(unit, tree, name)) is not None]
    matches = [unit for unit, value in names if value == name]
    name_evidence = [_evidence(unit, "name_match") for unit in matches]

    def safe(root, anchor):
        if root in tree.ambiguous_lists:
            return False
        if not tree.local(anchor, root):
            return False
        if sum(tree.inside(unit.block_id, root) for unit, _ in names) != 1:
            return False
        return not any(
            bid != root and tree.inside(bid, root)
            and (_chrome(block) or _person(block) or block.tag in _REGIONS or bid in tree.named_lists)
            for bid, block in tree.blocks.items()
        )

    verified = []
    ambiguous = False
    conflicting = False
    for anchor in matches:
        for root in tree.roots(anchor):
            if not safe(root, anchor):
                ambiguous = True
                continue
            fields = [unit for unit in tree.units if tree.inside(unit.block_id, root)]
            local = [unit for unit in fields if tree.local(unit, root)]
            # Even a non-local address warns of a potentially mixed region.
            addresses = {match.group() for unit in fields for match in _EMAIL.finditer(unit.value)}
            orgs = {value for unit in local if (value := _organization(unit)) is not None}
            if len(addresses) > 1 or (addresses and email not in addresses) or (orgs and orgs != {organization}):
                conflicting = True
                continue
            email_fields = [unit for unit in local if unit != anchor and email != name
                            and _email(unit) == email]
            org_fields = [unit for unit in local if unit != anchor and organization != name
                          and _organization(unit) == organization]
            if email_fields:
                verified.append((root, "email", (_evidence(anchor, "name_match"),
                                *(_evidence(unit, "email_exact_match") for unit in email_fields))))
                break
            if org_fields and organization:
                verified.append((root, "university", (_evidence(anchor, "name_match"),
                                *(_evidence(unit, "organization_match") for unit in org_fields))))
                break

    exact = [entry for entry in verified if entry[1] == "email"]
    chosen = exact or (verified if len(matches) == 1 else [])
    if chosen:
        return decision(IdentityStatus.CONFIRMED,
                        "linked_name_email" if exact else "linked_name_university",
                        (item for _, _, evidence in chosen for item in evidence),
                        (root for root, _, _ in chosen))
    if matches:
        reason = ("ambiguous_namesakes" if len(matches) > 1 else
                  "conflicting_identifiers" if conflicting else
                  "ambiguous_region" if ambiguous else "insufficient_evidence")
        return decision(uncertain, reason, name_evidence)

    # Only a single explicitly bounded other-person profile can reject a page.
    profiles = [bid for bid, block in tree.blocks.items() if _person(block)]
    if len(profiles) == 1 and len(names) == 1:
        root = profiles[0]
        anchor, other_name = names[0]
        outside = any(not tree.inside(unit.block_id, root) for unit in tree.units)
        if safe(root, anchor) and other_name != name and not outside:
            other_emails = [unit for unit in tree.units if tree.local(unit, root)
                            and (_EMAIL_LABEL.match(unit.value)
                                 or _property(tree.blocks[unit.block_id], "email"))
                            and _email(unit) is not None]
            addresses = {_email(unit) for unit in other_emails}
            # Rejection requires a name explicitly labeled by the document.
            # Headings and email local parts do not establish a person's name.
            explicit_name = (bool(_NAME.fullmatch(anchor.value))
                             or _property(tree.blocks[anchor.block_id], "name")
                             or anchor.block_id in tree.definition_names)
            target_email_present = any(email in _EMAIL.findall(unit.value) for unit in tree.units)
            if (len(addresses) == 1 and email not in addresses and not target_email_present
                    and explicit_name):
                return decision(IdentityStatus.REJECTED, "explicit_other_profile",
                                (_evidence(anchor, "name_conflict"),
                                 *(_evidence(unit, "email_conflict") for unit in other_emails)))
    return decision(uncertain, "no_name_match")
