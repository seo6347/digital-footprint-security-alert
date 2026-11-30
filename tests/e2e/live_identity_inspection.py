"""Narrow, terminal-only view of existing Identity preflight state."""

import unicodedata
from collections import defaultdict
from html import unescape

from dfsa.modules.explorer.parsing import _SKIP, _VOID, _DocumentParser
from dfsa.modules.profiling import extraction_v2 as extraction
from dfsa.modules.profiling import identity_v2 as identity
from dfsa.modules.profiling._structure import _HEADINGS, _chrome, _normalize
from dfsa.modules.profiling.llm_tasks import Reference, check_reference
from dfsa.modules.profiling.pipeline_v2 import _CONTACT


_MAX_ITEMS = 12
_MAX_QUOTE = 160
_ROLE_LABELS = {"role", "title", "직책"}


def _safe_name_quote(text, secrets):
    return (0 < len(text) <= _MAX_QUOTE
            and all(char.isalpha() or char in " .,'’()（）-\t\r\n" for char in text)
            and not (_CONTACT.search(text) or extraction._PRIVATE.search(text))
            and not any(secret and secret in text for secret in secrets))


def _text(tree, index):
    item = tree.document.texts[index]
    # Structural inspection includes whitespace-only parser units, which do
    # not qualify as evidence. Reuse the same offset and source-text check.
    ref = Reference.model_construct(
        document_id=tree.document.source_id, text_id=index, block_id=item.block_id, quote=item.raw_text,
    )
    return {
        "text_id": index, "block_id": item.block_id,
        "tag": identity.safe_structure_tag(tree.blocks[item.block_id].tag),
        "source_offsets": [item.start, item.end],
        "original_verified": check_reference({ref.document_id: tree.document}, ref).quote_matches,
    }


def _block_path(tree, block_id):
    return [
        {"block_id": bid, "tag": identity.safe_structure_tag(tree.blocks[bid].tag)}
        for bid in tree.paths[block_id][:8]
    ]


def _match_modes(raw, names):
    return {
        "exact_normalized": _normalize(raw) in names,
        "contains_normalized": identity.contains_name(raw, names),
        "display_name": identity._known_display_name(raw, names) is not None,
    }


def _linked_label(anchor, trees, numbers, secrets):
    origin = trees[anchor.refs[0].document_id]
    result = {
        "from_document": numbers[origin.document.source_id],
        "to_document": numbers[anchor.destination_id],
        "bilingual": anchor.alias is not None,
        "parsed_texts": [_text(origin, ref.text_id) for ref in anchor.refs[:_MAX_ITEMS]],
    }
    target = trees[anchor.destination_id].document.final_url
    expected = tuple(ref.text_id for ref in anchor.refs)
    for link in origin.document.links:
        visible = tuple(i for i in link.text_indices if origin.document.texts[i].raw_text.strip())
        if (visible != expected or identity._link_destination(origin.document, link) != target
                or link.text != "".join(origin.document.texts[i].raw_text for i in link.text_indices)
                or any(not origin.inside(origin.document.texts[i].block_id, link.block_id) for i in visible)):
            continue
        result["link_block_id"] = link.block_id
        result["link_text_indices"] = link.text_indices[:_MAX_ITEMS]
        if (len(expected) <= _MAX_ITEMS and _safe_name_quote(link.text, secrets)
                and all(item["original_verified"] for item in result["parsed_texts"])):
            result["display_text"] = link.text
            for item, ref in zip(result["parsed_texts"], anchor.refs):
                item["raw_text"] = ref.quote
            if anchor.alias is not None and (parts := identity._PARENTHETICAL.fullmatch(link.text.strip())):
                if {_normalize(part) for part in parts.groups()} == {anchor.alias.left, anchor.alias.right}:
                    result["explicit_alias_parts"] = list(parts.groups())
        break
    return result


def _literal_name_spans(raw, allowed):
    for name in allowed:
        start = raw.find(name)
        if start >= 0 and (
            not start or not (raw[start - 1].isalnum() or raw[start - 1] == "_")
        ):
            end = start + len(name)
            if end == len(raw) or not (raw[end].isalnum() or raw[end] == "_"):
                yield {"text_span": [start, end], "raw_text": raw[start:end]}


def _field_kind(field):
    if field is None:
        return None
    if field.label in identity._NAME_LABELS | identity._ALIAS_LABELS:
        return "name"
    if field.label in identity._ORG_LABELS | identity._LAB_LABELS:
        return "organization"
    if field.label in _ROLE_LABELS:
        return "role"
    return None


class _ResponseNameProbe(_DocumentParser):
    """Replay the production parser locally and report only structural codes."""

    def __init__(self, html, names):
        super().__init__(html)
        self.names = names
        self.locations = []
        self.exclusions = {}

    def _close(self, index):
        super()._close(index)
        self.exclusions = {depth: reason for depth, reason in self.exclusions.items() if depth < len(self.stack)}

    def _record(self, kind, path, reason):
        def safe_tag(tag):
            return tag if tag in _SKIP or tag in {"head", "title"} else identity.safe_structure_tag(tag)

        if len(self.locations) < _MAX_ITEMS:
            self.locations.append({
                "location": kind,
                "element_tag": safe_tag(path[-1]) if path else "document",
                "ancestor_tags": [safe_tag(tag) for tag in reversed(path[:-1])][:_MAX_ITEMS],
                "parser_disposition": reason,
            })

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        values = dict(attrs)
        if tag not in _VOID and self.stack[-1][2]:
            if tag in _SKIP:
                self.exclusions[len(self.stack) - 1] = "excluded_element"
            elif "hidden" in values:
                self.exclusions[len(self.stack) - 1] = "hidden"
            elif (values.get("aria-hidden") or "").lower() == "true":
                self.exclusions[len(self.stack) - 1] = "aria_hidden"
        if any(value and identity.contains_name(value, self.names) for _, value in attrs):
            path = [frame[0] for frame in self.stack]
            self._record("attribute", path + [tag] if tag in _VOID else path, "outside_body_text")

    def handle_comment(self, data):
        if identity.contains_name(unescape(data), self.names):
            self._record("comment", [frame[0] for frame in self.stack], "ignored_comment")

    def _text(self, source, *, reference=False):
        before = len(self.texts)
        super()._text(source, reference=reference)
        if not identity.contains_name(unescape(source) if reference else source, self.names):
            return
        path = [frame[0] for frame in self.stack]
        kind = next((tag for tag in reversed(path) if tag in {"script", "style", "template"}), "text")
        if len(self.texts) > before:
            disposition = "parsed_text"
        elif self.stack and self.stack[-1][2]:
            disposition = self.exclusions[min(self.exclusions)]
        elif self.stack and self.stack[-1][3]:
            disposition = "document_title"
        else:
            disposition = "head"
        self._record(kind, path, disposition)


def _name_stages(tree, names, decisions):
    """Compare in-memory response, parser headings and the existing v0.2 index."""
    document = tree.document
    indexed = {index: unit for unit in tree.units for index in unit.indices}
    parser_headings = defaultdict(list)
    parser_matches = []
    for index, text in enumerate(document.texts):
        path = tree.paths[text.block_id]
        heading = next((bid for bid in path if tree.blocks[bid].tag in _HEADINGS), None)
        if heading is not None:
            parser_headings[heading].append(index)
        if identity.contains_name(text.raw_text, names) and len(parser_matches) < _MAX_ITEMS:
            parser_matches.append(index)

    def inspect_indices(indices):
        units = {indexed[i] for i in indices if i in indexed}
        excluded = {bid for i in indices if i not in indexed and document.texts[i].raw_text.strip()
                    for bid in tree.paths[document.texts[i].block_id] if _chrome(tree.blocks[bid])}
        unit_ids = sorted(unit.indices[0] for unit in units)[:_MAX_ITEMS]
        return {
            "parsed_text_ids": indices[:_MAX_ITEMS],
            "indexed_unit_text_ids": unit_ids,
            "discovery_decisions": [decisions[unit_id] for unit_id in unit_ids if unit_id in decisions],
            "excluded_chrome_blocks": [{"block_id": bid, "tag": identity.safe_structure_tag(tree.blocks[bid].tag)}
                                       for bid in sorted(excluded)[:_MAX_ITEMS]],
        }

    headings = []
    for block_id, indices in parser_headings.items():
        parts = [document.texts[i].raw_text for i in indices]
        modes = _match_modes("".join(parts), names)
        joined = _match_modes(" ".join(parts), names)
        if any(modes.values()) or any(joined.values()):
            headings.append({"heading_block_id": block_id, "tag": tree.blocks[block_id].tag,
                             "parser_matches": modes, "parser_joined_matches": joined, **inspect_indices(indices)})
    response = _ResponseNameProbe(document.html_text, names)
    response.feed(document.html_text)
    response.close()
    return {
        "literal_name_in_response_html": identity.contains_name(unescape(document.html_text), names),
        "response_name_locations": response.locations,
        "parsed_heading_block_counts": {tag: sum(block.tag == tag for block in document.blocks)
                                        for tag in sorted(_HEADINGS)},
        "parsed_heading_counts": {tag: sum(tree.blocks[bid].tag == tag for bid in parser_headings)
                                  for tag in sorted(_HEADINGS)},
        "name_matching_parser_headings": headings[:_MAX_ITEMS],
        "name_matching_parser_texts": inspect_indices(parser_matches),
    }


def _inspect_document(tree, subject_name, names, anchors, regions, trace, organizations, secrets):
    doc = tree.document
    primary = frozenset({_normalize(subject_name)})
    alias_names = names - primary
    by_block = defaultdict(list)
    for unit in tree.units:
        by_block[unit.block_id].append(unit)

    safe_names = {subject_name} if _safe_name_quote(subject_name, secrets) else set()
    for edge in anchors:
        safe_names.update(part.strip() for part in edge.get("explicit_alias_parts", ()))
    safe_names = sorted(safe_names)
    verified_link_texts = {
        tuple(part["text_id"] for part in edge["parsed_texts"]): edge
        for edge in anchors if "display_text" in edge and edge["from_document"] == trace["document_number"]
    }
    hits, structure = [], []
    decision_by_text = trace.pop("unit_decisions")
    trace["name_stages"] = _name_stages(tree, names, decision_by_text)
    for unit in tree.units:
        field = identity._field(tree, unit, by_block)
        decision = decision_by_text.get(unit.indices[0])
        heading = tree.blocks[unit.block_id].tag in _HEADINGS
        kind = _field_kind(field)
        if (decision is None or len(hits) >= _MAX_ITEMS) and (
            not (heading or kind) or len(structure) >= _MAX_ITEMS
        ):
            continue

        raw_parts = [doc.texts[i].raw_text for i in unit.indices]
        raw = "".join(raw_parts)
        joined = " ".join(raw_parts)
        row = {
            "block_path": _block_path(tree, unit.block_id),
            "text_ids": unit.indices[:_MAX_ITEMS],
            "primary_matches": _match_modes(raw, primary),
            "alias_matches": _match_modes(raw, alias_names),
            "alias_matches_with_joined_inline": _match_modes(joined, alias_names),
            "field_kind": kind,
        }
        if field is not None:
            row["field_name_matches"] = _match_modes(field.value, names)
        if kind == "organization":
            row["organization_spelling_matches"] = (
                _normalize(field.value) in organizations
                or bool(identity._organization_terms(field.value) & organizations)
            )
        if kind == "role":
            row["role_value_matches_existing_format"] = bool(extraction._ROLE.fullmatch(field.value))
        if heading:
            row["heading"] = {
                "characters": len(raw.strip()), "words": len(raw.split()),
                "contains_parentheses": any(char in "()（）" for char in raw),
                "scripts": sorted({unicodedata.name(char, "").partition(" ")[0]
                                   for char in raw if char.isalpha()} & {"LATIN", "HANGUL", "CJK"}),
            }
            row["heading"]["other_letters"] = any(
                char.isalpha() and unicodedata.name(char, "").partition(" ")[0] not in {"LATIN", "HANGUL", "CJK"}
                for char in raw
            )
        row["regions"] = [
            {"root_block_id": region.root, "anchor_block_id": region.anchor,
             "origin": identity.region_origin(tree, region),
             "target_name_matches": region.name in names}
            for region in regions if tree.inside(unit.block_id, region.root)
        ][:_MAX_ITEMS]
        if kind in {"organization", "role"} and field is not None:
            row["inside_target_region"] = any(
                region.name in names and field in region.fields for region in regions
            )
        if heading or kind:
            if len(structure) < _MAX_ITEMS:
                structure.append(row.copy())
        if decision is None or len(hits) >= _MAX_ITEMS:
            continue

        row["decision"] = decision
        row["parsed_texts"] = []
        for index in unit.indices[:_MAX_ITEMS]:
            part = _text(tree, index)
            if part["original_verified"]:
                spans = list(_literal_name_spans(doc.texts[index].raw_text, safe_names))
                if spans:
                    part["target_name_spans"] = spans
            row["parsed_texts"].append(part)
        edges = [ids for ids in verified_link_texts if set(ids) <= set(unit.indices)]
        row["verified_name_link_text_ids"] = edges[:_MAX_ITEMS]
        if len(unit.indices) <= _MAX_ITEMS:
            label_only = next((verified_link_texts[ids]["display_text"] for ids in edges
                               if verified_link_texts[ids]["display_text"] == raw), None)
            verified = all(part["original_verified"] for part in row["parsed_texts"])
            if verified:
                row["unit_target_name_spans"] = list(_literal_name_spans(raw, safe_names))
                if label_only or (_normalize(raw) in {_normalize(name) for name in safe_names}
                                  and _safe_name_quote(raw, secrets)):
                    row["exact_unit_text"] = raw
        match = extraction._OWNED_PROSE.fullmatch(field.value) if field and not field.label else None
        row["explicit_target_prose_pattern"] = bool(match and _normalize(match["owner"]) in names)
        row["mixed_or_private_prose_signal"] = bool(
            extraction._SHARED_PROSE.search(raw) or extraction._PERSON_REFERENCE.search(raw)
            or extraction._PRIVATE.search(raw)
        )
        hits.append(row)
    trace["target_units"] = hits
    trace["heading_and_field_structure"] = structure
    trace["target_units_truncated"] = len(decision_by_text) > len(hits)
    return trace


def inspect_identity_documents(output, selected, subject_name, secrets,
                               trees, names, incoming, discovered, diagnostics, organizations):
    numbers = {sid: i for i, sid in enumerate(trees, 1)}
    edges = defaultdict(list)
    for anchors in incoming.values():
        for anchor in anchors:
            origin, dest = numbers[anchor.refs[0].document_id], numbers[anchor.destination_id]
            selected_documents = selected & {origin, dest}
            if selected_documents and all(len(edges[number]) < _MAX_ITEMS for number in selected_documents):
                edge = _linked_label(anchor, trees, numbers, secrets)
                for number in selected_documents:
                    edges[number].append(edge)
    for sid, number in numbers.items():
        if number not in selected:
            continue
        trace = diagnostics.document_identity[sid]
        output.append(_inspect_document(
            trees[sid], subject_name, names[sid], edges[number], discovered[sid],
            {"document_number": number, "known_names_compared": len(names[sid]),
             "verified_name_links": edges[number], "unit_decisions": trace.discovery.unit_decisions,
             "linked_alias_applied": trace.linked_alias_applied, "linked_alias_matched": trace.linked_alias_matched,
             "review_units": trace.review_units, "reasons": dict(trace.reasons),
             "affiliation": dict(trace.affiliation),
             "region_events": dict(trace.discovery.region_events)},
            organizations, secrets,
        ))
    output.extend({"document_number": number, "status": "not_acquired"}
                  for number in sorted(selected - set(numbers.values())))
