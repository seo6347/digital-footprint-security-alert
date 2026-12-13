"""Purpose ranking over links observed in the request's static documents."""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from math import inf
import re
from typing import Literal
from urllib.parse import parse_qsl, unquote, urlsplit

from dfsa.contracts.v03 import ExplorationPurpose as Purpose

from ._state_v03 import LinkRef
from .runner import _normalize, _person_cards

_DIRECTORY = r"people|(?:lab |our )?(?:members|team)|meet the team|directory|구성원|연구실 구성원|팀"
_ABOUT = r"about(?: us| the lab)?|lab|laboratory|contact(?: us)?|소개|연구실(?: 소개)?|연락처"
_PUBLICATIONS = re.compile(r"publications|논문")
_RESEARCH = rf"(?:our )?research(?: areas| topics)?|연구(?: 분야)?|{_PUBLICATIONS.pattern}"
_PROJECTS = r"(?:research )?projects?|프로젝트"
_NEWS = r"(?:lab |latest )?news|updates|announcements|(?:연구실 )?소식|공지"
_PUBLIC = {
    "directory": re.compile(_DIRECTORY), "about": re.compile(_ABOUT), "research": re.compile(_RESEARCH),
    "projects": re.compile(_PROJECTS), "news": re.compile(_NEWS),
}
_JOINING = re.compile(r"\b(?:welcome|join(?:s|ed|ing)?|new (?:team |lab )?members?)\b|합류|환영|신규 구성원")
_PROFILE = re.compile(r"\b(?:profile|homepage|website|personal page|bio(?:graphy)?)\b|프로필|홈페이지")
_PROFILE_LINK = re.compile(r"(?:view )?(?:profile|homepage|website|personal page|bio(?:graphy)?|프로필|홈페이지)")
_PEOPLE_PATH = re.compile(r"/(?:people|members?|team|profiles?|bios?|staff|faculty)/(.+)", re.I)
_PUBLIC_DIRECTORY_PATHS = {"index.html", "directory", "team", "members", "students", "alumni", "people"}
_PERSON_QUERY_KEYS = {"member", "person", "profile", "bio", "person_id", "member_id"}
_DETAIL_LABEL = re.compile(r"read more|(?:full |view )?(?:post|story|article|details)|더 보기|상세 보기")
_PRIORITY = {
    Purpose.MEMBERSHIP: ("main", "directory", "joining", "profile", "about"),
    Purpose.PERSONAL_CONTEXT: ("main", "profile", "activity", "projects", "news", "directory"),
    Purpose.ORGANIZATION_CONTEXT: ("main", "about", "research", "projects", "news", "org_detail", "directory"),
}
PUBLIC_ROLES = {"main", "directory", "about", "research", "projects", "news", "org_detail", "joining"}
_UNRESERVED = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"


@dataclass(frozen=True)
class LinkClassification:
    roles: frozenset[str] = frozenset()
    uncertain: bool = False
    unrelated: bool = False


def _privacy_key(url):
    parts = urlsplit(url)

    def normalize_escape(match):
        char = chr(int(match[1], 16))
        return char if char in _UNRESERVED else match[0].upper()

    query = re.sub(r"%([0-9a-fA-F]{2})", normalize_escape, parts.query)
    return parts.hostname, unquote(parts.path), query


def looks_personal(url):
    try:
        parts = urlsplit(url)
        path = unquote(parts.path)
        query = parse_qsl(parts.query)
    except ValueError:
        return True
    profile_path = _PEOPLE_PATH.search(path)
    return (
        (profile_path is not None and profile_path[1].rstrip("/").casefold() not in _PUBLIC_DIRECTORY_PATHS)
        or any(key.lower() in _PERSON_QUERY_KEYS for key, _ in query)
    )


def classify_links(document, urls, name, *, from_directory=False):
    """Rank shared pages and local target links without assigning facts to anyone."""
    cards, named_cards, target_cards = _person_cards(document, name)
    item_for_block, heading_for_block = {}, {}
    headings, item_text = defaultdict(list), defaultdict(list)
    sections = {_normalize(part) for part in re.split(r"\s+[|–—-]\s+", document.title or "")}
    for block in document.blocks:
        item_for_block[block.block_id] = (
            block.block_id if block.tag in {"article", "li", "tr"} else item_for_block.get(block.parent_id)
        )
        heading_for_block[block.block_id] = (
            block.block_id if block.tag in {"h1", "h2"} else heading_for_block.get(block.parent_id)
        )
    for unit in document.texts:
        if (heading := heading_for_block[unit.block_id]) is not None:
            headings[heading].append(unit.raw_text)
        if (item := item_for_block[unit.block_id]) is not None:
            item_text[item].append(unit.raw_text)
    sections.update(_normalize(" ".join(parts)) for parts in headings.values())
    editorial = any(_PUBLIC[role].fullmatch(section) for role in ("news", "projects", "research")
                    for section in sections)
    directory = from_directory or any(_PUBLIC["directory"].fullmatch(section) for section in sections)
    for link, url in zip(document.links, urls, strict=True):
        if url is None:
            yield LinkClassification()
            continue
        card = cards.get(link.block_id)
        labels = {_normalize(link.text)}
        labels.update(_normalize(value) for key, value in link.attributes if key == "title" and value)
        explicit_target = any(name.search(label) for label in labels)
        roles = {role for role, pattern in _PUBLIC.items() if any(pattern.fullmatch(label) for label in labels)}
        personal_path = looks_personal(url)
        personal_label = any(_PROFILE.search(label) for label in labels)
        if card is not None and card not in target_cards and (card in named_cards or not explicit_target):
            personal_link = personal_path or personal_label or not roles
            yield LinkClassification(
                unrelated=personal_link and card in named_cards,
                uncertain=personal_link and card not in named_cards,
            )
            continue
        text = _normalize(" ".join(item_text.get(item_for_block[link.block_id], ())))
        personal_route = personal_path or personal_label
        personal_route |= directory and not roles
        if personal_route:
            target_link = any(name.fullmatch(label) for label in labels)
            target_card_link = card in target_cards and any(_PROFILE_LINK.fullmatch(label) for label in labels)
            yield (LinkClassification(frozenset({"profile"})) if target_link or target_card_link
                   else LinkClassification(uncertain=True))
            continue
        if explicit_target:
            roles.add("activity")
        elif editorial and (roles or any(_DETAIL_LABEL.fullmatch(label) for label in labels)):
            roles.add("org_detail")
            if name.search(text):
                roles.add("activity")
        if editorial and not personal_route and _JOINING.search(text or " ".join(labels)):
            roles.add("joining")
        yield LinkClassification(frozenset(roles))


@dataclass(frozen=True)
class ObservedLink:
    reference: LinkRef
    url: str = field(repr=False)
    classification: LinkClassification


RedirectSupport = tuple[str, Purpose | Literal["directory"]]


@dataclass(frozen=True)
class RedirectHop:
    destination: str = field(repr=False)
    support: RedirectSupport | None = field(repr=False)


def supports_redirect(roles, contexts, purpose):
    if "profile" in roles and "main" not in roles:
        return purpose != Purpose.ORGANIZATION_CONTEXT
    return bool(roles & PUBLIC_ROLES) or purpose in contexts


@dataclass
class Candidate:
    url: str = field(repr=False)
    depth: int | float = inf
    roles: set[str] = field(default_factory=set)
    uncertain: bool = False
    contexts: set[Purpose] = field(default_factory=set)

    def priority(self, purpose, preferred):
        if purpose == Purpose.ORGANIZATION_CONTEXT and "profile" in self.roles and "main" not in self.roles:
            return None
        if purpose in self.contexts:
            return -1, self.depth
        if preferred and purpose == Purpose.PERSONAL_CONTEXT and self.roles & PUBLIC_ROLES and "main" not in self.roles:
            return -1, self.depth
        for rank, role in enumerate(_PRIORITY[purpose]):
            if role in self.roles:
                return (-1 if preferred and role != "main" else rank, self.depth)
        return None


class Frontier:
    def __init__(self, main, max_depth):
        self._main = main
        self._max_depth = max_depth
        self.aliases = {}
        self._redirects = {}
        self._sources = {}
        self._links = {}
        self._classifications = {}
        self._contexts = defaultdict(set)
        self._alias_sources = defaultdict(set)
        self._source_keys = defaultdict(set)
        self._blocked = set()
        self._excluded_sources = set()
        self.hidden_sources = set()
        self._refresh()

    def blocked(self, url):
        return _privacy_key(url) in self._blocked

    def visible_alias(self, url):
        source_id = self.aliases.get(url)
        if source_id is None or source_id in self.hidden_sources:
            return None
        while (hop := self._redirects.get(url)) is not None:
            if hop.support is not None and hop.support not in self._supported_redirects:
                return None
            url = hop.destination
        return source_id

    def _exclude(self, key):
        pending = [key]
        while pending:
            key = pending.pop()
            if key in self._blocked:
                continue
            self._blocked.add(key)
            for source_id in self._alias_sources.get(key, ()):
                if source_id not in self._excluded_sources:
                    self._excluded_sources.add(source_id)
                    pending.extend(self._source_keys[source_id])

    def candidates(self, purpose, preferred):
        ranked = []
        for node in self.nodes.values():
            rank = node.priority(purpose, node.url in preferred)
            if rank is None and (limited := self._depth_limited.get(node.url)) is not None:
                node = limited
                rank = node.priority(purpose, node.url in preferred)
            if rank is not None:
                ranked.append((rank, node))
        return [node for _, node in sorted(ranked, key=lambda item: item[0])]

    def is_uncertain(self, reference):
        classification = self._classifications.get(reference)
        return classification is not None and classification.uncertain

    def observation(self, reference, source_id, url, purpose):
        """Classify a specific current observation, independently of other paths."""
        depth = self._source_depths.get(source_id)
        classification = self._classifications.get(reference)
        if (depth is None or depth >= self._max_depth or classification is None
                or classification.unrelated or self.blocked(url)):
            return None
        node = Candidate(url, depth + 1, set(classification.roles), classification.uncertain,
                         set(self._contexts.get(reference, ())))
        if node.priority(purpose, False) is not None:
            return "eligible"
        if classification.uncertain:
            return "uncertain"
        return None

    def add_context(self, purpose, references):
        if references:
            for reference in references:
                self._contexts[reference].add(purpose)
            self._refresh()

    def attach(self, chain, redirects, source_id, links=None):
        # A direct observation of a redirect destination can reuse its suffix.
        # It cannot establish reachability of earlier hops in the chain.
        self._redirects.update(zip(chain[:-1], redirects, strict=True))
        for url in chain:
            self.aliases[url] = source_id
            key = _privacy_key(url)
            self._alias_sources[key].add(source_id)
            self._source_keys[source_id].add(key)
        if links is not None:
            self._sources[chain[-1]] = source_id
            self._links[source_id] = links
            for link in links:
                self._classifications[link.reference] = link.classification
                if link.classification.unrelated:
                    self._exclude(_privacy_key(link.url))
        self._refresh()

    def _reachable_sources(self):
        """Traverse eligible paths from Main, counting links but not redirect hops."""
        source_depths = {}
        depths = {}
        required = defaultdict(set)
        for hop in self._redirects.values():
            if hop.support is not None:
                url, qualifier = hop.support
                required[url].add(qualifier)
        supported = set()
        waiting = defaultdict(list)
        queue = deque([(self._main, 0)] if self._main is not None else [])
        while queue:
            url, depth = queue.popleft()
            if depth >= depths.get(url, inf) or self.blocked(url):
                continue
            depths[url] = depth
            if (hop := self._redirects.get(url)) is not None:
                if hop.support is None or hop.support in supported:
                    queue.appendleft((hop.destination, depth))
                else:
                    # A redirect that needed observation evidence cannot make that evidence reachable.
                    waiting[hop.support].append((hop.destination, depth))
            elif (source_id := self._sources.get(url)) is not None:
                source_depths[source_id] = depth
                if depth < self._max_depth:
                    for link in self._links[source_id]:
                        if self.blocked(link.url):
                            continue
                        roles, contexts = link.classification.roles, self._contexts.get(link.reference, ())
                        if roles or contexts:
                            queue.append((link.url, depth + 1))
                        for qualifier in required.get(link.url, ()):
                            key = (link.url, qualifier)
                            qualifies = ("directory" in roles if qualifier == "directory"
                                         else supports_redirect(roles, contexts, qualifier))
                            if qualifies and key not in supported:
                                supported.add(key)
                                queue.extend(waiting.pop(key, ()))
        return source_depths, supported

    def _refresh(self):
        source_depths, self._supported_redirects = self._reachable_sources()
        self._source_depths = source_depths
        self.hidden_sources.clear()
        self.hidden_sources.update(self._links.keys() - source_depths.keys())
        self.nodes = {}
        self._depth_limited = {}
        if self._main is not None and not self.blocked(self._main):
            self.nodes[self._main] = Candidate(self._main, 0, {"main"})
        for source_id, depth in source_depths.items():
            for link in self._links[source_id]:
                if self.blocked(link.url):
                    continue
                if link.url not in self.nodes:
                    self.nodes[link.url] = Candidate(link.url)
                if depth < self._max_depth:
                    node = self.nodes[link.url]
                else:
                    if link.url not in self._depth_limited:
                        self._depth_limited[link.url] = Candidate(link.url)
                    node = self._depth_limited[link.url]
                contexts = self._contexts.get(link.reference, ())
                node.roles.update(link.classification.roles)
                node.contexts.update(contexts)
                node.uncertain |= link.classification.uncertain
                if link.classification.roles or contexts:
                    node.depth = min(node.depth, depth + 1)
