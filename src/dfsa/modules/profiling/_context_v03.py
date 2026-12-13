
"""Prepare current ST4 context and validate proposals before producing public facts."""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field, replace
from html import unescape
import re
from typing import Literal
from unicodedata import category, normalize
from urllib.parse import unquote

from dfsa._display_names import bilingual_name
from dfsa.contracts.v03 import EntityKind, ExplorationPurpose, RelationKind, TemporalMeaning
from dfsa.modules.explorer._frontier_v03 import _DIRECTORY, _PUBLICATIONS
from dfsa.modules.explorer.runner_v03 import LinkRef

from ._evidence_v03 import _PHONE, Span, contains_contact
from ._structure import _HEADINGS, _normalize, _person, _property
from .identity_v2 import _UNIVERSITY_NAME, _field, _known_display_name, contains_name, index_document, organization_subtype
from .membership_v03 import (
    _LAB_NAME, _NONMEMBER_SECTION, _PAST, _ROSTER, _Target, _named_anchors, _role,
    _private_contact, _safe_exact_quote, _scope_headings, heading_section, personal_section,
)
from .ownership_v03 import validate_region_evidence


Scope = Literal["personal", "organization"]
Kind = Literal[
    "name", "role", "laboratory", "university", "email", "interest", "activity", "participation",
    "research_field", "lab_lead", "department", "extension",
]
_ABOUT = re.compile(
    r"about(?: us| (?:the|our|this) lab(?:oratory)?)?|(?:our|this) lab(?:oratory)?|"
    r"lab(?:oratory)? (?:overview|introduction)|연구실 (?:소개|개요)|소개"
)
_RESEARCH = re.compile(
    r"(?:lab |our )?research(?: areas| topics| fields| themes)?|(?:주요 |연구실 )?연구(?: 분야| 주제)?"
)
_PROJECT = re.compile(r"(?:lab |our |research |current )?(?:projects?|activities)|(?:연구 )?프로젝트|연구 활동|연구 과제")
_NEWS = re.compile(r"(?:lab |latest )?news|updates|announcements|(?:연구실 )?소식|공지(?:사항)?")
_ORGANIZATION_SECTIONS = (_ABOUT, _RESEARCH, _PROJECT, _NEWS)
_OFFICIAL_DIRECTORY = re.compile(_DIRECTORY)
_LAB_CONTENT_SECTIONS = {"article", "section", "li", "td"}
_PROJECT_CARD_MARKERS = {"project-card", "research-project", "research-project-card"}
_EXTERNAL_REGION_MARKERS = {"partner", "partners", "partner-card", "collaborators", "collaborator-card",
                            "external-research", "guest-speaker", "visiting-speaker", "testimonial"}
_OTHER_ORGANIZATION = re.compile(r".+\b(?:university|college|institute|department)$|.+(?:대학교|연구소)$")
_INTEREST = re.compile(r"(?:personal |my )?research interests|interests|연구 관심 분야|관심 분야")
_PERSONAL_SECTION = re.compile(
    r"biography|bio|about me|experience|activities|(?:selected )?publications|research|"
    r"education|teaching|약력|경력|개인 활동|논문"
)
_DATE = r"[0-9]{4}(?:-[0-9]{1,2}(?:-[0-9]{1,2})?)?"
_PROFILE_PERIOD = re.compile(rf"(?P<value>.+?) (?:from )?(?P<start>{_DATE})\s*(?:to|[–—-])\s*(?P<end>{_DATE}|present)", re.I)
_PROFILE_TIME = re.compile(rf"(?P<value>.+?)[ ,]+(?P<marker>since|in) (?P<start>{_DATE})", re.I)
_ROLE_LABELS = {"role", "position", "job title", "jobtitle", "직책", "직위"}
_PROSPECTIVE_ROLE = re.compile(r"\b(?:incoming|future|prospective|aspiring|would-be|soon-to-be)\b", re.I)
_ROLE_TITLE = re.compile(
    r"(?:[\w&-]+ ){0,5}(?:lecturer|engineer|scientist|analyst|associate|manager|designer|candidate|fellow|intern)"
    r"|(?:[\w가-힣-]+ ){0,4}(?:연구원|교수|강사|인턴|엔지니어)", re.I,
)
_EDUCATION_LABELS = {"degree", "education", "학위", "학력"}
_MAJOR_LABELS = {"major", "field of study", "전공"}
_DEGREE = re.compile(
    r"(?:b\.?s\.?c?\.?|b\.?a\.?|m\.?s\.?c?\.?|m\.?a\.?|ph\.?d\.?|"
    r"bachelor(?:'s|’s)?|master(?:'s|’s)?|doctorate|학사|석사|박사)(?!\w)", re.I,
)
_CAREER_LABELS = {"career", "employment", "previous role", "경력", "근무 이력"}
_WORKPLACE = re.compile(r"(?P<role>.+?)(?: at |, )(?P<institution>.+)", re.I)
_SELF_ROLE = re.compile(r"am (?:currently )?(?:an? )?(?P<role>.+)", re.I)
_STUDENT_AFFILIATION = (
    r"(?P<role>(?:undergraduate|graduate|doctoral|ph\.?d\.?|master['’]s) student) at "
    r"(?P<university>.+?)(?: who joined [\w .&'’()-]+ in [0-9]{4})?"
)
_SELF_EDUCATION = re.compile(r"(?:earned|received|completed) (?:an? |my )?(?P<education>.+)", re.I)
_SELF_CAREER = re.compile(r"(?:worked|served) as (?:an? )?(?P<career>.+)", re.I)
_SELF_INTEREST = re.compile(r"my research (?:focuses on|centers on|centres on) (?P<topic>.+)", re.I)
_SELF_PARTICIPATION = re.compile(r"(?:took part in|presented at) (?P<event>.+)", re.I)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z가-힣])")
_ORGANIZATION_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=\S)")
_ABBREVIATION_END = re.compile(
    r"\b(?:(?:[a-z]\.)+|(?:dr|mrs?|ms|prof|sr|jr|st|vs|etc|fig|no|dept|"
    r"jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\.)$", re.I
)
_REPORTED_INTRO_END = re.compile(r"\b(?:as follows|in (?:her|his|their) own words)[.!?]$", re.I)
_ORGANIZATION_REPORTED_END = re.compile(
    r"(?:\b(?:said|wrote|reported|stated|quoted|recalled|explained)|(?:말했습니다|전했습니다|밝혔습니다))[.!?]$", re.I,
)
_LEADING_INITIALISM = re.compile(r"^(?:[A-Z]\.){2,}\s+")
_EXAMPLE_FRAME = re.compile(
    r"^\s*(?:for example|example only|hypothetical|fictional|illustrative|sample (?:biography|profile)|"
    r"quote(?:d)? from)\b", re.I
)
_UNSAFE_CONTEXT = re.compile(
    r"https?[:/]|\b[a-z]{2,20}://|mailto\b|www\.|(?:\b[\w-]+\.)+[a-z]{2,}\b|"
    r"(?<![\w])(?:\.\.?/|/)[\w-]|"
    r"%[0-9a-f]{2}|&(?:#\w+|[a-z][a-z0-9]+);|[<>{}\\]|"
    r"\b(?:e-?mail|phone|mobile|contact|password|credential|secret|api[ -]?key|token|"
    r"bearer|ignore|disregard|override|instructions?|prompt|execute|system message|tool call|"
    r"ssn|home address|social security|date of birth|born|lives at|married|spouse|children|"
    r"husband|wife|family|friends?|medical|patient|passport|bank account)\b|"
    r"(?:\[|\()(?:at|dot)(?:\]|\))|"
    r"\b(?:with|alongside|by|according to|under|for)\s+(?:dr\.?|prof(?:essor)?\.?)\b|"
    r"\b(?:co-author|coauthored|collaborat\w*|supervis\w*|mentor\w*|advisor|adviser)\b|"
    r"\b(?:inactive|former|not|never|may|might|could|would|will|plans? to|hopes? to|intends? to)\b|"
    r"이메일|연락처|전화번호|비밀번호|주민등록",
    re.I,
)
_ACCOUNT_PLATFORM = re.compile(r"\b(?:linkedin|github|telegram|discord)\b", re.I)
_RESEARCH_ACCOUNT = re.compile(
    rf"(?:{_ACCOUNT_PLATFORM.pattern})\s*(?:['’]s\s+)?(?:user|member|profile|id)\b|"
    r"\b(?:accounts?|usernames?|handles?|sign[- ]?in|log[- ]?in|passphrases?|"
    r"access keys?|private keys?)\b|\b(?:tel|fax)\s*[:：]|\b[\w.-]+/[\w.-]+\b", re.I,
)
_THIRD_PARTY_CONTEXT = re.compile(
    r"\b(?:colleagues?|co-?workers?|labmates?|classmates?|teammates?|"
    r"(?:another|other|fellow) (?:members?|students?|researchers?)|"
    r"(?:can|may) be reached|reach (?:him|her|them))\b", re.I
)
_OBFUSCATED_EMAIL = re.compile(
    r"(?<![\w.+-])[\w.+-]+(?:\s+at\s+|\s*(?:\[\s*at\s*\]|\(\s*at\s*\))\s*)[\w-]+"
    r"(?:\s+dot\s+|\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\.)\s*)[\w-]+", re.I
)
_EXCLUDED_TAGS = {"blockquote", "q", "cite", "address", "code", "pre"}
_QUOTED_PASSAGE = re.compile(r"""["“”«»‘]|(?<!\w)'(?=\S)""")
_NONFACT_SECTION = re.compile(
    r"(?:selected )?(?:references|bibliography|citations)|(?:other |external |partner )"
    r"(?:labs?|institutions|organizations|research|projects|speakers?)|(?:research )?(?:partners|collaborators)|"
    r"(?:guest|visiting|visitor|external) (?:speakers?|researchers?|presentations?|talks?|remarks)|visitors?|testimonials?|"
    r"참고 문헌|협력 ?기관|협력 ?연구실|방문자?|초청 (?:발표|연사)|외부 (?:발표|연사|기관)"
)
_NONCURRENT_ORGANIZATION = re.compile(
    r"\b(?:planned|proposed|upcoming|previous(?:ly)?|historical|formerly|formerly known|archived|past|"
    r"completed|concluded|cancell?ed|discontinued|retired|no longer|plans?|intends?|aims?|seeks?|"
    r"expected|tentative)\b", re.I,
)
_LAB_STATEMENT = re.compile(
    r"(?P<actor>our research|.+?) (?P<verb>(?:does|do) not (?:research|study|investigate|focus on|conduct research on)|"
    r"research(?:es)?|stud(?:y|ies)|investigates?|focus(?:es)? on|conducts? research on|"
    r"(?:is|are) (?:not )?(?:part of|affiliated with)|"
    r"belongs? to|(?:does|do) not belong to) (?P<value>.+)",
    re.I,
)
_KOREAN_LAB_DENIAL = re.compile(
    r"(?P<actor>.+?)(?:은|는|이|가) (?P<value>.+?)"
    r"(?:(?:을|를) 연구하지 (?:않습니다|않는다)|\s*소속(?:이|은) (?:아닙니다|아니다))"
)
_KOREAN_LAB_STATEMENT = re.compile(
    r"(?P<actor>.+?)(?:은|는|이|가) (?P<value>.+?)"
    r"(?:\s*소속(?:입니다|이다|되어 있습니다)|(?:을|를) (?:주로 )?연구(?:합니다|하고 있습니다|한다)|"
    r"(?:을|를) (?:수행|개발|운영)(?:합니다|하고 있습니다|한다))"
)
_NEGATIVE_OR_PLANNED_KOREAN = re.compile(
    r"않|아니|예정|계획|출범 예정|목표로|추진할|할 것입니다|할 수 있|수행할|개발할|운영할|과거|당시"
)
_LAB_INTRODUCTION = re.compile(
    r"(?:our|this) lab(?:oratory)? (?:is called|is officially named) (?P<english>.+)"
    r"|(?:우리|본|이|저희) 연구실의 (?:공식 )?(?:이름|명칭)은 (?P<korean>.+?)(?:입니다|이다)",
    re.I,
)
_LAB_ACTIVITY = re.compile(r"(?P<actor>.+?) (?:develops?|maintains?|runs?) (?P<value>.+)", re.I)
_LAB_EVENT = re.compile(rf"(?P<actor>.+?) (?P<verb>launched|released|completed) (?P<value>.+?) in (?P<date>{_DATE})", re.I)
_KOREAN_SENTENCE_END = re.compile(r"(?:습니다|습니까|한다|이다|있다|없다)$")
_LAB_AFFILIATION = {"is part of", "are part of", "is affiliated with", "are affiliated with", "belongs to", "belong to"}
_LAB_AFFILIATION_DENIAL = {
    "is not part of", "are not part of", "is not affiliated with", "are not affiliated with",
    "does not belong to", "do not belong to",
}
_LAB_SELF = {"our lab", "our laboratory", "this lab", "this laboratory"}
_KOREAN_LAB_SELF = {"우리 연구실", "저희 연구실", "이 연구실", "본 연구실"}
_ROSTER_ROLE = re.compile(
    r"(?:undergraduate|graduate|doctoral|ph\.?d\.?|master['’]s) students?"
    r"|(?:research|postdoctoral|postdoc|undergraduate|graduate) (?:assistants?|fellows?|interns?|researchers?)"
    r"|(?:assistant |associate )?professors?|학부생|대학원생|박사 ?과정|석사 ?과정|연구원|교수", re.I
)
_UNIVERSITY_FIELDS = {"university", "affiliation", "university affiliation", "대학교", "대학 소속", "소속"}
_LEADER_FIELDS = {"lab director", "lab lead", "principal investigator", "연구실 책임자", "연구책임자"}
_RESEARCH_FIELDS = {"research field", "research area", "research topic", "연구 분야", "연구 주제"}
_ACTIVITY_FIELDS = {"project", "research project", "activity", "research activity", "프로젝트", "연구 과제", "활동", "연구 활동"}
_PROFESSIONAL_EXTENSION = re.compile(
    r"(?:maintained|public|released|published|open) (?:research )?"
    r"(?:resource|artifact|dataset|toolkit|software|corpus|benchmark)", re.I
)
_PROPER = re.compile(r"\b[A-Z][a-zA-Z]+\b")
_TECHNICAL_WORD = re.compile(
    r"ai|ml|nlp|algorithms?|analysis|artificial|automation|benchmark|cloud|computer|computing|data|databases?|"
    r"distributed|engineering|fault|information|intelligence|language|learning|management|memory|"
    r"models?|networks?|networking|parallel|processing|reliability|retrieval|robotics|science|security|"
    r"software|storage|systems?|tolerance|vision|wireless", re.I,
)
_DANGEROUS_TOKEN = re.compile(r"\b[\w+=/-]{24,}\b|\d{5,}")
_ORG_FORBIDDEN = re.compile(
    r"\b(?:university|college|laboratory|lab|department|professor|graduate student)\b|대학교|연구실", re.I
)
_PERSON_NAME = re.compile(r"(?:Dr\. |Prof\. )?(?:[A-Z][a-zA-Z.'’\-]+(?: [A-Z][a-zA-Z.'’\-]+)+|[가-힣]{2,5})")
_LAB_BRAND_SEPARATOR = re.compile(r"\s+(?:@|at)\s+", re.I)
_DEPARTMENT_NAME = re.compile(r"(?:department|school|faculty|division) of [\w .&'’()\-]+|[가-힣 ]+(?:학부|학과)", re.I)
_INTRODUCTION_AFFILIATION = re.compile(
    r"(?P<actor>.+?) (?:is|are) (?:an? (?:[\w-]+ ){0,3}(?:lab(?:oratory)?|research group) (?:at|in)|"
    r"based (?:at|in)|part of|affiliated with) (?P<affiliation>.+?)"
    r"(?:,? (?:and (?:(?:is|are) )?)?(?:currently )?(?:led|headed|directed) by (?P<leader>.+))?", re.I,
)
_INTRODUCTION_LEADER = re.compile(
    r"(?P<actor>.+?) (?:is|are) (?:currently )?(?:led|headed|directed) by (?P<leader>.+)", re.I,
)
_LEADER_INTRODUCTION = re.compile(
    r"(?P<leader>.+?) (?:leads|heads|directs|is the (?:director|principal investigator) of) (?P<actor>.+)", re.I,
)
_LEADER_TITLE = re.compile(r"^(?:professor|prof\.?|dr\.?)\s+", re.I)
_INTRODUCTION_PASSIVE = re.compile(
    r"(?:currently )?(?:led|headed|directed) by (?P<leader>.+?)(?: at (?P<affiliation>.+))?", re.I,
)
_INTRODUCTION_WITH_LAB_SUBJECT = re.compile(
    r"(?P<introduction>(?:currently )?(?:led|headed|directed) by .+?),\s+"
    r"(?:our|this) lab(?:oratory)?\s+.+", re.I,
)
_PI_HEADING = re.compile(r"(?:(?:co-)?principal investigators?|p\.?i\.?(?:s)?|연구실 책임자|공동 연구책임자|연구책임자)")
_JOINT_PI_HEADING = re.compile(r"co-principal investigators?|principal investigators|pis|공동 연구책임자")
_PI_ROLE = re.compile(
    r"(?:(?:assistant |associate )?professor\s*(?:/|,|\(|–|—)\s*)?"
    r"(?:principal investigator|p\.?i\.?|연구실 책임자|연구책임자)\)?", re.I,
)
_INSTITUTIONAL_ROLES = re.compile(
    r"(?:researchers?|(?:research|undergraduate) interns?|(?:master['’]s|graduate|doctoral|ph\.?d\.?|undergraduate) students?"
    r"|연구원|석사 ?과정|박사 ?과정|학부 인턴|학부생)"
)
_CARD_PERSON_CUE = re.compile(
    r"\b(?:I|me|my|he|she|his|her|biography|personal|visiting researcher|research interests|"
    r"said|wrote|reported|stated|quoted|presented|visitor|guest)\b|"
    r"\b(?:is|was) (?:an? |the )?(?:[\w.-]+ )?(?:student|professor|intern|postdoc|researcher|member)\b|"
    r"^(?:name|role|position|affiliation|이름|직책)\s*[:：]", re.I,
)
_CARD_TOPIC_CUE = re.compile(
    r"\b(?:research|study|studies|investigat\w+|examin\w+|analy[sz]\w+|explor\w+|develop\w+|"
    r"evaluat\w+|measur\w+|model\w*|understand\w*|shape[sd]?|affects?|how)\b",
)
_RESEARCH_WORD = re.compile(r"[^\W\d_]{4,}")
_RESEARCH_METHOD = re.compile(r"\b(?:using|via|through|by applying|in order to)\b", re.I)
_RESEARCH_SELF = re.compile(r"(?:we|our research)\b", re.I)
_TOPIC_TITLE_CONNECTOR = re.compile(r"\b(?:of|for|in)\b")
_TOPIC_TITLE_WORD = re.compile(r"[a-z]{3,}(?:tion|ment|ics|ity|logy|ific|ive|atory|ory)")
_CARD_NAME_PART = r"[A-Z][a-z]+(?:[.'’\-][A-Z]?[a-z]+)*"
_CARD_DISPLAY_NAME = re.compile(rf"(?<!\w)(?:{_CARD_NAME_PART}|[A-Z]\.?)(?:\s+{_CARD_NAME_PART})+\b")
_CARD_OTHER_OWNER = re.compile(r"\b(?:partner[s']?|external|visiting|their)\b", re.I)
_CARD_EDITORIAL_RESEARCH = re.compile(
    r"(?:we|our (?:research|work|group)|this (?:research(?: area| topic)?|area|work|line of research)) "
    r"(?:study|studies|investigat\w*|examin\w*|analy[sz]\w*|explor\w*|develop\w*|"
    r"evaluat\w*|measur\w*|focus(?:es)? on|addresses|looks? at) .+", re.I,
)
_CARD_NONFACT = re.compile(r"\b(?:not|never|may|might|could|would|will)\b", re.I)


@dataclass(frozen=True)
class Fact:
    kind: Kind
    value: str = field(repr=False)
    label: str | None = field(default=None, repr=False)
    temporal: tuple[str, str, str | None] | None = None
    relation: RelationKind | None = None


@dataclass(frozen=True)
class Unit:
    scope: Scope
    text: str = field(repr=False)
    refs: tuple[Span, ...]
    support: tuple[Span, ...] = ()
    section: str = ""
    ownership_id: str | None = None
    local: Fact | None = None
    declared: tuple[str, str] | None = field(default=None, repr=False)
    heading: str | None = field(default=None, repr=False)
    organization_basis: Literal["named", "statement", "structure"] | None = None
    research_item: bool = False
    past_role_section: bool = False
    publisher: str | None = field(default=None, repr=False)
    about_intro: bool = False
    joint_leadership: tuple[str, int] | None = None
    structured_item: bool = False

    @property
    def evidence(self):
        return tuple(dict.fromkeys((*self.refs, *self.support)))


@dataclass(frozen=True)
class Proposal:
    """Rule and Gateway use the same citations and validation path."""

    kind: Kind
    value: str = field(repr=False)
    citations: tuple[Unit, ...]
    label: str | None = field(default=None, repr=False)
    temporal: tuple[str, str, str | None] | None = None


@dataclass
class ContextDiagnostics:
    gateway_calls: int | None = 0
    total_tokens: int | None = None
    request_bytes: int = 0
    scopes: Counter = field(default_factory=Counter)
    omitted: Counter = field(default_factory=Counter)
    rule_candidates: int = 0
    gateway_candidates: int = 0
    hybrid_added: int = 0
    prepared_units: Counter = field(default_factory=Counter)
    gateway_eligible_units: Counter = field(default_factory=Counter)
    adopted_dom_snapshots: int = 0


@dataclass(frozen=True)
class PreparedContext:
    units: tuple[Unit, ...]
    lab_name: str | None
    subject_name: str = field(repr=False)
    organization: str
    other_names: frozenset[str] = field(repr=False)
    laboratory_id: str
    organization_http: tuple[str, ...] = ()
    omitted: Counter = field(default_factory=Counter, repr=False)
    organization_other_names: frozenset[str] | None = field(default=None, repr=False)


LabAnchor = tuple[str, int, tuple[Span, ...]]


@dataclass
class _OrganizationPage:
    anchor: LabAnchor | None
    publisher: str | None
    incoming: dict[LinkRef, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _LaboratoryContext:
    laboratory_id: str
    name: str | None
    pages: dict[str, _OrganizationPage]
    pending: tuple[LinkRef, ...]
    conflicts: int = 0


def _refs(page, indices):
    return tuple(page.text(index) for index in indices
                 if page.document.texts[index].raw_text.strip())


def _text(page, unit):
    return "".join(page.document.texts[i].raw_text for i in unit.indices)


def _span_valid(pages, span):
    return span.snapshot_id in pages and pages[span.snapshot_id].validate(span)


def _scope_outline(tree, anchor, headings):
    ancestor_headings = [heading for heading in headings if heading.block_id in tree.paths[anchor]]
    return tuple(ancestor_headings + list(_scope_headings(tree, anchor, headings)))


def _segments(page, refs, text, actor, *, organization=False):
    """Split only where a separate statement is anchored to the current scope."""
    if _EXAMPLE_FRAME.match(text):
        return ()
    if ("".join(span.quote for span in refs) != text or any(
        page.document.html_text[span.start:span.end] != span.quote for span in refs
    )):
        return ((text, refs),)
    named = rf"|{re.escape(actor)}(?=\b|[은는이가])" if actor else ""
    independent = re.compile(
        rf"(?:I\b|my\b|we\b|our\b|this lab\b|in addition to my\b|as of [0-9]{{4}}\b"
        rf"|(?:우리|저희|이|본) 연구실{named})", re.I,
    )
    slices, left = [], 0
    boundaries = _ORGANIZATION_SENTENCE_BREAK if organization else _SENTENCE_BREAK
    for match in boundaries.finditer(text):
        right = match.start()
        if _ABBREVIATION_END.search(text, left, right):
            continue
        reported = _REPORTED_INTRO_END.search(text, left, right)
        if organization:
            if reported or _ORGANIZATION_REPORTED_END.search(text, left, right):
                return ()
        elif reported or not independent.match(text, match.end()):
            continue
        slices.append((left, right))
        left = match.end()
    if not slices:
        return ((text, refs),)
    slices.append((left, len(text)))
    offsets, position = [], 0
    for span in refs:
        offsets.append((position, position + len(span.quote), span))
        position += len(span.quote)
    result = []
    for left, right in slices:
        pieces = []
        for start, end, span in offsets:
            low, high = max(left, start) - start, min(right, end) - start
            if low < high and span.quote[low:high].strip():
                pieces.append(replace(span, start=span.start + low, end=span.start + high,
                                      quote=span.quote[low:high]))
        if pieces:
            result.append((text[left:right], tuple(pieces)))
    return tuple(result)


def _exclude_unit(tree, block):
    for parent in tree.paths[block]:
        item = tree.blocks[parent]
        markers = {token for key, value in item.attributes if key in {"class", "role"} and value
                   for token in value.casefold().split()}
        if item.tag in _EXCLUDED_TAGS or markers & {"citation", "bibliography", "reference", "doc-bibliography"}:
            return True
    return False


def _affiliation_parts(text):
    parts = re.split(r"\s*,\s*|\s+at\s+", text, maxsplit=1, flags=re.I)
    university = parts[-1]
    if (not _UNIVERSITY_NAME.fullmatch(university) or not _institution(university, "university")
            or len(re.findall(r"\b(?:university|college)\b|대학교", university, re.I)) != 1):
        return None
    department = re.sub(r"^the ", "", parts[0], flags=re.I) if len(parts) == 2 else None
    if department and (not _DEPARTMENT_NAME.fullmatch(department) or _private_text(department)):
        return None
    return university, department


def _affiliation_facts(affiliation):
    if affiliation:
        university, department = affiliation
        yield Fact("university", university, relation=RelationKind.PART_OF)
        if department:
            yield Fact("department", department)


def _lab_brand(text):
    text = " ".join(text.split())
    parts = _LAB_BRAND_SEPARATOR.split(text, maxsplit=1)
    name = parts[0]
    label = _normalize(name)
    if not _LAB_NAME.fullmatch(label) or _ABOUT.fullmatch(label) or _private_text(name):
        return None
    affiliation = _affiliation_parts(parts[1]) if len(parts) == 2 else None
    if len(parts) == 2 and not (affiliation or re.fullmatch(r"[A-Z][A-Z0-9]{1,11}", parts[1])):
        return None
    return name, affiliation


def _lab_title(page):
    brand = _lab_brand(page.document.title or "")
    return brand[0] if brand else None


def _lab_headings(page, tree):
    title = _normalize(_lab_title(page) or "")
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    for heading in headings:
        tag = tree.blocks[heading.block_id].tag
        if tag not in {"h1", "h2"} or any(
            _person(tree.blocks[bid]) or tree.blocks[bid].tag in _LAB_CONTENT_SECTIONS
            for bid in tree.paths[heading.block_id]
        ):
            continue
        brand = _lab_brand(_text(page, heading))
        if brand is None:
            continue
        name, _ = brand
        if tag == "h2" and _normalize(name) != title:
            continue
        expected = _normalize(name)
        excluded = _other_lab_sections(tree, headings, expected)
        if (any(bid in excluded or tree.blocks[bid].tag == "aside" for bid in tree.paths[heading.block_id])
                or any(_foreign_heading(page, item, expected)
                       for item in _scope_outline(tree, heading.block_id, headings))):
            continue
        spans = _refs(page, heading.indices)
        if (spans and not page.has_inline_exclusions(heading.indices)
                and all(not _exclude_unit(tree, span.block_id) and page.validate(span) for span in spans)):
            yield name, heading.block_id, spans


def _main_lab(page, tree):
    headings = tuple(_lab_headings(page, tree))
    title = _lab_title(page)
    names = {_normalize(name) for name, _, _ in headings}
    if len(names) == 1 and (title is None or _normalize(title) in names):
        return headings[0]
    return None


def _publisher_names(page, tree):
    names = {_normalize(name): name for name, _, _ in _lab_headings(page, tree)}
    if title := _lab_title(page):
        names.setdefault(_normalize(title), title)
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    expected = next(iter(names), None)
    excluded = _other_lab_sections(tree, headings, expected)
    for unit in tree.units:
        if tree.blocks[unit.block_id].tag != "p" or _exclude_unit(tree, unit.block_id):
            continue
        path = tree.paths[unit.block_id]
        if any(bid in excluded or _organization_person(tree.blocks[bid]) or tree.blocks[bid].tag == "aside"
               for bid in path):
            continue
        outline = _scope_outline(tree, unit.block_id, headings)
        if any(
            _foreign_heading(page, item, expected) or _PAST.search(item.value)
            or _NONCURRENT_ORGANIZATION.search(item.value) for item in outline
        ):
            continue
        heading = outline[0] if outline else None
        if heading is None:
            if not any(tree.blocks[bid].tag == "main" for bid in path):
                continue
        elif not _publisher_heading(heading.value, expected) and not _ABOUT.fullmatch(heading.value):
            continue
        if not _article_attributed(tree, unit.block_id, heading):
            continue
        refs = _refs(page, unit.indices)
        text = _text(page, unit)
        if (not refs or page.has_inline_exclusions(unit.indices) or _QUOTED_PASSAGE.search(text)
                or any(not page.validate(span) or _exclude_unit(tree, span.block_id) for span in refs)):
            continue
        for sentence, _ in _segments(page, refs, text, None, organization=True):
            if intro := _LAB_INTRODUCTION.fullmatch(_defined_value(sentence)):
                name = intro["english"] or intro["korean"]
                if _LAB_NAME.fullmatch(_normalize(name)) and not _private_text(sentence):
                    names.setdefault(_normalize(name), name)
    return names


def _organization_section(label):
    return any(pattern.fullmatch(label) for pattern in _ORGANIZATION_SECTIONS)


def _project_card(block):
    return block.tag in {"article", "div", "section"} and bool(
        _PROJECT_CARD_MARKERS.intersection((dict(block.attributes).get("class") or "").casefold().split())
    )


def _organization_person(block, *, research_card=False):
    if not research_card and not _project_card(block):
        return _person(block)
    # A generic card class is shared by person and organization templates.
    attrs = tuple((key, " ".join(token for token in value.split() if token.casefold() != "card")
                   if key == "class" and value else value) for key, value in block.attributes)
    return _person(replace(block, attributes=attrs))


def _project_title_container(page, tree, unit):
    parent = tree.blocks[unit.block_id].parent_id
    words = _PROPER.findall(_text(page, unit))
    if (tree.blocks[unit.block_id].tag in _HEADINGS and parent is not None and _project_card(tree.blocks[parent])
            and not _organization_person(tree.blocks[parent]) and words
            and all(_TECHNICAL_WORD.fullmatch(word) for word in words)):
        return parent
    return None


def _article_attributed(tree, block_id, heading):
    article = next((bid for bid in tree.paths[block_id] if tree.blocks[bid].tag == "article"), None)
    if article is None:
        return True
    if heading is None or not _organization_section(heading.value):
        return False
    if _project_card(tree.blocks[article]) and _PROJECT.fullmatch(heading.value):
        return True
    if article not in tree.paths[heading.block_id]:
        return False
    if _ABOUT.fullmatch(heading.value) and tree.blocks[heading.block_id].tag != "h1":
        label = dict(tree.blocks[article].attributes).get("aria-label") or ""
        return bool(_ABOUT.fullmatch(_normalize(label)))
    return True


def _foreign_heading(page, heading, expected, names=(), *, research_card=False):
    label = heading.value
    if _publisher_heading(label, expected) or _organization_section(label):
        return False
    text = _text(page, heading).strip()
    return bool(_other_lab_heading(label, expected) or _NONFACT_SECTION.fullmatch(label)
                or _ROSTER.fullmatch(label) or _PERSONAL_SECTION.fullmatch(label)
                or _INTEREST.fullmatch(label) or label in names
                or (not research_card and _PERSON_NAME.fullmatch(text) and len(_PROPER.findall(text)) > 1
                    and not any(_TECHNICAL_WORD.fullmatch(word) for word in _PROPER.findall(text))))


def _other_lab_heading(value, expected):
    lab = _LAB_BRAND_SEPARATOR.split(value, maxsplit=1)[0]
    return (not _publisher_heading(value, expected) and not _organization_section(value)
            and bool(_LAB_NAME.fullmatch(lab) or _OTHER_ORGANIZATION.fullmatch(value)))


def _publisher_heading(label, expected):
    return label == expected or bool(expected and _LAB_BRAND_SEPARATOR.split(label, maxsplit=1)[0] == expected)


def _other_lab_sections(tree, headings, expected):
    sections = set()
    labels = defaultdict(list)
    for heading in headings:
        if ident := dict(tree.blocks[heading.block_id].attributes).get("id"):
            labels[ident].append(heading.value)
    for heading in headings:
        if not (_other_lab_heading(heading.value, expected) or _NONFACT_SECTION.fullmatch(heading.value)):
            continue
        section = tree.blocks[heading.block_id].parent_id
        if section is None or tree.blocks[section].tag not in _LAB_CONTENT_SECTIONS | {"div", "aside"}:
            continue
        if any(other.block_id < heading.block_id and tree.blocks[other.block_id].parent_id == section
               for other in headings):
            continue
        sections.add(section)
    for block in tree.blocks.values():
        if block.tag not in _LAB_CONTENT_SECTIONS | {"aside", "div", "footer", "nav"}:
            continue
        attrs = dict(block.attributes)
        names = [_normalize(attrs.get("aria-label") or "")]
        for ident in (attrs.get("aria-labelledby") or "").split():
            if len(labels[ident]) == 1:
                names.extend(labels[ident])
        markers = (attrs.get("class") or "").casefold().split()
        if (_EXTERNAL_REGION_MARKERS.intersection(markers)
                or any(_other_lab_heading(name, expected) or _NONFACT_SECTION.fullmatch(name) for name in names)):
            sections.add(block.block_id)
    return sections


def _link_outline(document, tree, link, headings):
    # A bare inline link uses its container's block ID, which precedes its child headings.
    if link.text_indices:
        start = document.texts[link.text_indices[0]].start
        for heading in reversed(headings):
            if (tree.blocks[heading.block_id].parent_id == link.block_id
                    and document.texts[heading.indices[0]].start < start):
                return (heading, *_scope_outline(tree, heading.block_id, headings))
    return _scope_outline(tree, link.block_id, headings)


def _organization_links(page, tree, snapshot_id, name_block, lab_name):
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    expected = _normalize(lab_name) if lab_name else None
    other_sections = _other_lab_sections(tree, headings, expected)
    for index, link in enumerate(page.document.links):
        label = _normalize(link.text)
        ancestors = [tree.blocks[bid] for bid in tree.paths[link.block_id]]
        if (not (_organization_section(label) or _OFFICIAL_DIRECTORY.fullmatch(label) or _PUBLICATIONS.fullmatch(label))
                or index not in page.hrefs or _exclude_unit(tree, link.block_id)
                or page.has_inline_exclusions(link.text_indices)
                or any(_organization_person(block) or block.block_id in other_sections or block.tag == "aside"
                       for block in ancestors)):
            continue
        in_navigation = any(block.tag == "nav" for block in ancestors)
        outline = _link_outline(page.document, tree, link, headings)
        if any(_foreign_heading(page, item, expected) for item in outline):
            continue
        if not _article_attributed(tree, link.block_id, outline[0] if outline else None):
            continue
        recognized = bool(outline and (outline[0].block_id == name_block or _organization_section(outline[0].value)))
        nested = any(block.tag in {"article", "section", "td", "tr"} for block in ancestors)
        if not recognized and not in_navigation and (nested or (outline and name_block is not None)):
            continue
        yield LinkRef(snapshot_id, index), label


def _official_pages(pages, trees, main_id, exploration, request):
    """Rebuild candidate paths from the approved Main and current link observations."""
    laboratory_id = request.approval.laboratory_id
    if main_id not in pages:
        return _LaboratoryContext(laboratory_id, None, {}, ())
    main, tree = pages[main_id], trees[main_id]
    anchor = _main_lab(main, tree)
    publishers = _publisher_names(main, tree)
    if not publishers:
        headings, _ = _document_units(tree)
        excluded = _other_lab_sections(tree, headings, None)
        for unit in _official_footer_units(main, tree, None, excluded, main=True):
            if unit.local.kind == "name":
                publishers[_normalize(unit.text)] = unit.text
    if len(publishers) > 1:
        return _LaboratoryContext(laboratory_id, None, {}, (), conflicts=1)
    main_publisher = next(iter(publishers.values()), None)
    lab_name = anchor[0] if anchor else None
    if lab_name is None:
        for sid, page in pages.items():
            if page.snapshot.parent_http_snapshot_id != main_id:
                continue
            found = _main_lab(page, trees[sid])
            if found and not _different_publisher(page, trees[sid], main_publisher):
                main_publisher = lab_name = found[0]
                break

    official = {main_id: _OrganizationPage(anchor, main_publisher)}
    queue = deque([main_id])
    pending, directories, publications = [], [], []
    conflicts = set()
    publisher_names = {main_id: publishers}
    while queue:
        snapshot_id = queue.popleft()
        current = official[snapshot_id]
        if current.incoming and all(_OFFICIAL_DIRECTORY.fullmatch(label) for label in current.incoming.values()):
            continue
        page_anchor = current.anchor
        name_block = page_anchor[1] if page_anchor else None
        for ref, label in _organization_links(pages[snapshot_id], trees[snapshot_id], snapshot_id, name_block,
                                               current.publisher):
            observation = exploration.inspect_link(request, ref)
            if observation is None:
                continue
            if _PUBLICATIONS.fullmatch(label):
                if observation.pending:
                    publications.append(ref)
                continue
            directory = bool(_OFFICIAL_DIRECTORY.fullmatch(label))
            if observation.pending:
                (directories if directory else pending).append(ref)
            destination = observation.snapshot_id
            if destination not in pages or destination in {main_id, snapshot_id}:
                continue
            page, dest_tree = pages[destination], trees[destination]
            if destination not in publisher_names:
                publisher_names[destination] = _publisher_names(page, dest_tree)
            names = publisher_names[destination]
            if _different_publisher(page, dest_tree, current.publisher, names, directory=directory):
                conflicts.add(destination)
                continue
            if destination not in official:
                publisher = next(iter(names.values()), current.publisher)
                official[destination] = _OrganizationPage(_main_lab(page, dest_tree), publisher)
                queue.append(destination)
            official[destination].incoming[ref] = label
    if main_publisher is None:
        # Competing named publishers cannot establish a shared identity for an unnamed Main.
        named = {sid for sid in official if publisher_names[sid]}
        if len({name for sid in named for name in publisher_names[sid]}) > 1:
            conflicts.update(named)
            for sid in named:
                del official[sid]
            for sid in tuple(official):
                if not _reaches_main(official, sid, main_id, excluding=None):
                    del official[sid]
                else:
                    official[sid].publisher = None
    for destination, page in official.items():
        page.incoming = {
            ref: label for ref, label in page.incoming.items()
            if _reaches_main(official, ref.snapshot_id, main_id, excluding=destination)
        }
    if lab_name is None and (main_title := _lab_title(main)):
        lab_name = next((page.anchor[0] for page in official.values()
                         if page.anchor and _normalize(page.anchor[0]) == _normalize(main_title)
                         and any(_ABOUT.fullmatch(label) for label in page.incoming.values())), None)
    # The traversal uses HTTP observations only. A DOM representation can
    # contribute local facts under the same currently valid source path.
    for sid, page in pages.items():
        parent_id = page.snapshot.parent_http_snapshot_id
        parent = official.get(parent_id)
        if parent is not None and (parent_id == main_id or parent.incoming):
            dom_tree = trees[sid]
            names = _publisher_names(page, dom_tree)
            directory = bool(parent.incoming and all(_OFFICIAL_DIRECTORY.fullmatch(label)
                                                     for label in parent.incoming.values()))
            if not _different_publisher(page, dom_tree, parent.publisher, names, directory=directory):
                publisher = next(iter(names.values()), parent.publisher)
                official[sid] = _OrganizationPage(_main_lab(page, dom_tree), publisher, parent.incoming.copy())
            else:
                conflicts.add(sid)
    current_pending = tuple(dict.fromkeys(ref for ref in pending if ref.snapshot_id in official))
    if not current_pending and not any(
        _OFFICIAL_DIRECTORY.fullmatch(label) for page in official.values() for label in page.incoming.values()
    ):
        current_pending = tuple(dict.fromkeys(ref for ref in directories if ref.snapshot_id in official))[:1]
    if not current_pending:
        current_pending = tuple(dict.fromkeys(ref for ref in publications if ref.snapshot_id in official))
    return _LaboratoryContext(laboratory_id, lab_name, official, current_pending,
                              conflicts=len(conflicts.difference(official)))


def _reaches_main(pages, source, main_id, *, excluding):
    seen = {excluding}
    pending = [source]
    while pending:
        snapshot_id = pending.pop()
        if snapshot_id in seen or snapshot_id not in pages:
            continue
        if snapshot_id == main_id:
            return True
        seen.add(snapshot_id)
        pending.extend(ref.snapshot_id for ref in pages[snapshot_id].incoming)
    return False


def _different_publisher(page, tree, lab_name, names=None, *, directory=False):
    expected = _normalize(lab_name) if lab_name else None
    if names is None:
        names = _publisher_names(page, tree)
    if len(names) > 1 or (expected and names and expected not in names):
        return True
    expected = expected or next(iter(names), None)
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    excluded = _other_lab_sections(tree, headings, expected)
    for unit in headings:
        tag = tree.blocks[unit.block_id].tag
        if (tag not in {"h1", "h2"}
                or any(tree.blocks[bid].tag in _LAB_CONTENT_SECTIONS or bid in excluded
                       for bid in tree.paths[unit.block_id])
                or _organization_section(unit.value)
                or directory and _OFFICIAL_DIRECTORY.fullmatch(unit.value)
                or _publisher_heading(unit.value, expected)):
            continue
        if tag == "h2" and not any(tree.blocks[bid].tag == "header" for bid in tree.paths[unit.block_id]) and any(
            tree.blocks[parent.block_id].tag == "h1" and (
                _publisher_heading(parent.value, expected) or _organization_section(parent.value)
            ) for parent in _scope_outline(tree, unit.block_id, headings)
        ):
            continue
        if (_other_lab_heading(unit.value, expected)
                or (not names and tag == "h1" and _foreign_heading(page, unit, expected))):
            return True
    return False


def _document_units(tree):
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    groups = defaultdict(list)
    for unit in tree.units:
        groups[unit.block_id].append(unit)
    return headings, groups


def _individual_role(value):
    return re.sub(r"\b(students|assistants|fellows|interns|researchers|professors)$",
                  lambda match: match[0][:-1], value, flags=re.I)


def _roster_role(page, tree, heading_units, region, card, subject_name, other_names):
    if card.past or card.affiliation_conflict or not card.affiliation:
        return None
    direct = tuple(span for span in card.name_refs if validate_region_evidence(page, region, span))
    if not direct or not _known_display_name("".join(span.quote for span in direct).strip(), {_normalize(subject_name)}):
        return None
    outline = _scope_outline(tree, direct[0].block_id, heading_units)
    if any(_PAST.search(title.value) or _NONMEMBER_SECTION.fullmatch(title.value)
           or title.value in other_names or re.search(r"\b(?:19|20)[0-9]{2}\b", title.value) for title in outline):
        return None
    # Only the closest role label can describe a card. A separately owned
    # person or unrelated labeled subsection cannot donate its heading.
    heading = next((title for title in outline if _role(title.value)), None)
    if (heading is None or not _ROSTER_ROLE.fullmatch(heading.value)
            or heading.block_id in card.blocks
            or card.key[1] not in heading_section(tree, heading.block_id)
            or any(_person(tree.blocks[bid]) for bid in tree.paths[heading.block_id])):
        return None
    support = _refs(page, heading.indices)
    if (not support or not set(support) <= set(card.affiliation) or page.has_inline_exclusions(heading.indices)
            or any(not page.validate(span) or _exclude_unit(tree, span.block_id) for span in support)):
        return None
    value = _individual_role(" ".join(_text(page, heading).split()))
    return value, direct, support


def _personal_field(page, tree, unit, groups, region):
    statement = _field(tree, unit, groups)
    if statement is None:
        return None, ()
    value, label, indices = statement.value, statement.label, statement.indices
    if not label and tree.blocks[unit.block_id].tag == "td":
        previous = tree.previous_siblings.get(unit.block_id)
        if (previous is not None and tree.blocks[previous].tag == "th"
                and previous not in tree.previous_siblings and unit.block_id not in tree.next_siblings
                and len(groups[previous]) == 1 and len(groups[unit.block_id]) == 1):
            label_unit, = groups[previous]
            label = label_unit.value.rstrip(":：")
            indices = label_unit.indices + unit.indices
    support_indices = tuple(index for index in indices if index not in unit.indices)
    support = _refs(page, support_indices)
    if (not label or page.has_inline_exclusions(indices)
            or any(_exclude_unit(tree, span.block_id) or not validate_region_evidence(page, region, span)
                   for span in support)):
        return None, ()
    return (label, value), support


def _personal_units(pages, trees, owned, selected, context, email):
    if selected is None:
        return
    cards = (selected.region, *selected.additional_regions)
    person_anchors = {region.key[0]: region.name_refs for region in cards}
    target_names = {_normalize(context.subject_name)}
    for link in selected.profiles:
        destination = link.destination
        person_anchors[destination.key[0]] = destination.name_refs
    for ownership_id, region in owned.items():
        page, tree = pages[region.snapshot_id], trees[region.snapshot_id]
        headings, groups = _document_units(tree)
        anchors = set(person_anchors.get(region.snapshot_id, ()))
        for card in cards:
            if card.key[0] != region.snapshot_id or region.root not in card.blocks:
                continue
            role = _roster_role(page, tree, headings, region, card, context.subject_name, context.other_names)
            if role is None:
                context.omitted["personal_roster_role_unsupported"] += 1
                continue
            value, direct, support = role
            yield Unit("personal", value, direct, support, ownership_id=ownership_id, local=Fact("role", value))
        for index in page.hrefs:
            link = page.document.links[index]
            if link.block_id not in region.blocks or _exclude_unit(tree, link.block_id):
                continue
            name = link.text.strip()
            if not _known_display_name(name, target_names):
                continue
            direct = _refs(page, link.text_indices)
            if (direct and set(direct) <= anchors and not _private_text(name)
                    and all(validate_region_evidence(page, region, span) for span in direct)):
                yield Unit("personal", name, direct, ownership_id=ownership_id, local=Fact("name", name))
        for unit in tree.units:
            if unit.block_id not in region.blocks or _exclude_unit(tree, unit.block_id):
                continue
            refs = _refs(page, unit.indices)
            if (not refs or page.has_inline_exclusions(unit.indices)
                    or not all(validate_region_evidence(page, region, span) for span in refs)):
                continue
            text = _text(page, unit)
            if set(refs) <= anchors and not _private_text(text):
                name = text.strip()
                yield Unit("personal", name, refs, ownership_id=ownership_id, local=Fact("name", name))
                continue
            if tree.blocks[unit.block_id].tag in _HEADINGS:
                continue
            outline = _scope_outline(tree, unit.block_id, headings)
            past_role_section = any(_PAST.search(item.value) for item in outline)
            title = next((item for item in outline
                          if personal_section(item.value) or _INTEREST.fullmatch(item.value)
                          or _PERSONAL_SECTION.fullmatch(item.value)), None)
            # A heading can prove a separately owned sibling's meaning, but never its ownership.
            support = _refs(page, title.indices) if title else ()
            if support and not all(span.block_id in region.blocks or span in region.ownership_refs
                                   for span in support):
                title, support = None, ()
            attribute, field_support = _personal_field(page, tree, unit, groups, region)
            structured = any(tree.blocks[bid].tag in {"li", "dd", "tr"} for bid in tree.paths[unit.block_id]
                             if bid in region.blocks)
            for sentence, spans in _segments(page, refs, text, context.subject_name):
                evidence_support = (*support, *(field_support if spans == refs else ()))
                yield Unit("personal", sentence, spans, evidence_support, title.value if title else "",
                           ownership_id, declared=attribute if spans == refs else None,
                           heading=_text(page, title) if title else None,
                           past_role_section=past_role_section, structured_item=structured)
        addresses = selected.addresses
        if region.inherited:
            section_refs = tuple(span for span in region.ownership_refs if span.snapshot_id == region.snapshot_id)
            if any(_normalize(span.quote) in {"contact me", "academic contact", "학술 연락처"} for span in section_refs):
                contact_region = replace(selected.region, blocks=region.blocks, name_refs=section_refs)
                addresses = tuple(address for address in page.addresses(allow_split_text=True)
                                  if address.address == email and _private_contact(address, contact_region))
        for address in addresses:
            if (address.exact_eligible and _safe_exact_quote(address, selected.region.names)
                    and all(validate_region_evidence(page, region, span) for span in address.refs)):
                yield Unit("personal", address.address, address.refs,
                           ownership_id=ownership_id, local=Fact("email", address.address))


def _organization_field_scope(tree, block_id, heading_id):
    heading_parent = tree.blocks[heading_id].parent_id
    division = None
    for bid in tree.paths[block_id]:
        if bid == heading_parent:
            break
        block = tree.blocks[bid]
        if block.tag in {"article", "section", "td", "tr", "li"}:
            return heading_id, bid
        if block.tag != "div":
            continue
        attrs = dict(block.attributes)
        role = _normalize(attrs.get("role") or "")
        if role in {"article", "group", "region"} or attrs.get("aria-label") or attrs.get("aria-labelledby"):
            return heading_id, division if division is not None else bid
        if "intro" in (attrs.get("class") or "").casefold().split():
            return heading_id, bid
        if division is None and role not in {"none", "presentation"}:
            division = bid
    return heading_id, division


def _research_list_item(tree, unit, heading, groups):
    path = tree.paths[unit.block_id]
    item = path[0]
    if tree.blocks[item].tag == "p" and len(path) >= 2 and tree.blocks[path[1]].tag == "li":
        item = path[1]
    if len(groups[unit.block_id]) != 1 or any(
        groups.get(bid) for bid in tree.descendants[item] - {unit.block_id}
    ):
        return False
    path = tree.paths[item]
    return (len(path) >= 3 and tree.blocks[item].tag == "li" and tree.blocks[path[1]].tag in {"ul", "ol"}
            and all(tree.blocks[bid].tag not in {"li", "ul", "ol"} for bid in path[2:])
            and tree.blocks[heading.block_id].parent_id == path[2])


def _topic_title_form(title):
    """Require positive topic syntax before a low-overlap card can supply a title fact."""
    words = _RESEARCH_WORD.findall(title)
    markers = sum(bool(_TECHNICAL_WORD.fullmatch(word) or _TOPIC_TITLE_WORD.fullmatch(word)) for word in words)
    return bool(markers >= 2 or (markers and len(words) >= 3)
                or (len(words) == 2 and _TECHNICAL_WORD.fullmatch(words[-1]))
                or (markers and _TOPIC_TITLE_CONNECTOR.search(title)))


def _research_cards(page, tree, publisher, owned_blocks, personal_names):
    """Recognize topic cards in an official research area using their own descriptions."""
    expected = _normalize(publisher) if publisher else None
    headings, groups = _document_units(tree)
    excluded = _other_lab_sections(tree, headings, expected)
    cards = {}

    def original(unit):
        refs = _refs(page, unit.indices)
        if (refs and not page.has_inline_exclusions(unit.indices)
                and all(page.validate(span) and not _exclude_unit(tree, span.block_id) for span in refs)):
            return refs
        return ()

    def words(value):
        return {word.removesuffix("s") for word in _RESEARCH_WORD.findall(value)}

    for title in headings:
        title_block = tree.blocks[title.block_id]
        if title_block.tag == "h1" or _property(title_block, "name"):
            continue
        card_id = title_block.parent_id
        outline = _scope_outline(tree, title.block_id, headings)[1:]
        if not outline:
            continue
        section = outline[0]
        section_block = tree.blocks[section.block_id]
        if (section_block.tag >= title_block.tag or not _RESEARCH.fullmatch(section.value)
                or _organization_section(title.value) or _role(title.value)
                or _foreign_heading(page, title, expected, research_card=True)
                or any(_foreign_heading(page, item, expected) or _PAST.search(item.value)
                       or _NONCURRENT_ORGANIZATION.search(item.value) for item in outline)):
            continue
        path = tree.paths[title.block_id]
        if section_block.parent_id not in path:
            continue
        containers = path[1:path.index(section_block.parent_id)]
        if (not containers or any(tree.blocks[bid].tag not in {"div", "section"} for bid in containers)
                or any(bid in excluded or tree.blocks[bid].tag == "aside"
                       or _organization_person(tree.blocks[bid], research_card=bid == card_id) for bid in path)
                or not _article_attributed(tree, title.block_id, section)
                or owned_blocks.intersection(tree.descendants[card_id])
                or any(other is not title and tree.blocks[other.block_id].parent_id == card_id for other in headings)):
            continue
        text = _text(page, title).strip()
        refs, support = original(title), original(section)
        if (not refs or not support or _private_text(text, organization_research=True) or _QUOTED_PASSAGE.search(text)
                or _NONCURRENT_ORGANIZATION.search(text)):
            continue
        descriptions = [unit for bid in sorted(tree.descendants[card_id])
                        if tree.blocks[bid].tag == "p" and tree.blocks[bid].parent_id == card_id
                        for unit in groups[bid] if unit.block_id > title.block_id]
        topic_form = _topic_title_form(title.value)
        human_verbs = r"works|joined|earned|graduated|received|contributed|shared|studies|researches|investigates|examines"
        person_subject = re.compile(rf"^{re.escape(title.value)}(?:['’]s\b| (?:{human_verbs})\b)")
        other_names = personal_names - {title.value}
        local_labels = _LAB_SELF | {expected, "our research", title.value}
        raw_descriptions = [(unit, _text(page, unit)) for unit in descriptions]
        if any(_CARD_PERSON_CUE.search(unit.value) or _CARD_OTHER_OWNER.search(unit.value)
               or _QUOTED_PASSAGE.search(description) or person_subject.match(unit.value)
               or _NONCURRENT_ORGANIZATION.search(unit.value) or _CARD_NONFACT.search(unit.value)
               or _NEGATIVE_OR_PLANNED_KOREAN.search(unit.value)
               or contains_name(unit.value, other_names)
               or any(_normalize(name.group()) not in local_labels for name in _CARD_DISPLAY_NAME.finditer(description))
               for unit, description in raw_descriptions):
            continue
        description_proof = ()
        title_words = words(title.value)
        for unit, description in raw_descriptions:
            description_refs = original(unit)
            if not description_refs:
                continue
            for sentence, spans in _segments(page, description_refs, description, publisher, organization=True):
                statement = _defined_value(sentence)
                if (statement.endswith(("?", "!")) or _ORGANIZATION_SENTENCE_BREAK.search(statement)
                        or _private_text(statement, organization_research=True)):
                    continue
                normalized = _normalize(statement)
                declaration = _organization_statement(statement, publisher, section.value)
                editorial = _CARD_EDITORIAL_RESEARCH.fullmatch(statement) or (
                    declaration and declaration[0] == "research_field"
                )
                if ((editorial and topic_form)
                        or (len(title_words & words(normalized)) >= 2 and _CARD_TOPIC_CUE.search(normalized))):
                    description_proof = spans
                    break
            if description_proof:
                break
        if not description_proof:
            continue
        cards[title.block_id] = Unit("organization", text, refs, (*support, *description_proof), section.value,
                                     organization_basis="structure", publisher=publisher)
    return cards


def _organization_field(label, section):
    return ((_ABOUT.fullmatch(section) and label in _UNIVERSITY_FIELDS | _LEADER_FIELDS)
            or ((_ABOUT.fullmatch(section) or _RESEARCH.fullmatch(section)) and label in _RESEARCH_FIELDS)
            or ((_PROJECT.fullmatch(section) or _NEWS.fullmatch(section)) and (
                label in _ACTIVITY_FIELDS or _PROFESSIONAL_EXTENSION.fullmatch(label))))


def _official_footer_units(page, tree, publisher, other_sections, *, main):
    units = list(tree.footer_units())
    candidates = []

    def original(unit):
        refs = _refs(page, unit.indices)
        if (page.has_inline_exclusions(unit.indices) or any(
            bid in other_sections or tree.blocks[bid].tag == "aside" for bid in tree.paths[unit.block_id]
        ) or any(_exclude_unit(tree, span.block_id) or not page.validate(span) for span in refs)):
            return ()
        return refs

    def clean(text):
        return bool(re.fullmatch(r"[\w][\w .&'’(),@\-]{1,179}", text)
                    and not _NONCURRENT_ORGANIZATION.search(text)
                    and not re.search(r"\b(?:copyright|all rights reserved|powered by)\b", text, re.I))

    for index, unit in enumerate(units):
        text = " ".join(_text(page, unit).split())
        refs = original(unit)
        if not refs or not clean(text):
            continue
        brand = _lab_brand(text)
        if brand is None and "," in text:
            name, affiliation = text.split(",", 1)
            if (named := _lab_brand(name)) and (parts := _affiliation_parts(affiliation.strip())):
                brand = named[0], parts
        if not brand:
            continue
        name, affiliation = brand
        if (publisher and _normalize(name) != _normalize(publisher)) or (not publisher and not main):
            continue
        parent = tree.blocks[unit.block_id].parent_id
        previous = unit.block_id
        support = ()
        department = None
        for sibling in units[index + 1:index + 3]:
            # Only adjacent lines of this same footer block can qualify the name.
            if (tree.next_siblings.get(previous) != sibling.block_id
                    or tree.blocks[sibling.block_id].parent_id != parent
                    or not (spans := original(sibling))):
                break
            value = " ".join(_text(page, sibling).split())
            if not clean(value) or _private_text(value):
                break
            if not affiliation and (parts := _affiliation_parts(value)):
                affiliation = parts
            elif department is None and _DEPARTMENT_NAME.fullmatch(value):
                department = value
            else:
                break
            support += spans
            previous = sibling.block_id
        if not publisher and not affiliation:
            continue
        candidates.append(Unit("organization", name, refs, support, local=Fact("name", name)))
        if affiliation and (department is None or affiliation[1] in {None, department}):
            candidates.extend(Unit("organization", fact.value, refs, support, local=fact)
                              for fact in _affiliation_facts((affiliation[0], department or affiliation[1])))
    if publisher or len({_normalize(unit.text) for unit in candidates if unit.local.kind == "name"}) == 1:
        yield from candidates


def _leader_key(value):
    name = _LEADER_TITLE.sub("", value)
    if pair := bilingual_name(name):
        return " / ".join(sorted(_normalize(alias) for alias in pair))
    return _normalize(name)


def _introduction_facts(text, publisher, *, implicit_lab=False):
    if _NONCURRENT_ORGANIZATION.search(text) or _NEGATIVE_OR_PLANNED_KOREAN.search(text):
        return
    if implicit_lab and (attached := _INTRODUCTION_WITH_LAB_SUBJECT.fullmatch(text)):
        text = attached["introduction"]
    if implicit_lab and (passive := _INTRODUCTION_PASSIVE.fullmatch(text)):
        leader = passive["leader"]
        if (not _private_text(leader) and _PERSON_NAME.fullmatch(leader)
                and (not passive["affiliation"] or _affiliation_parts(passive["affiliation"]))):
            yield Fact("lab_lead", re.sub(r"^Professor\s+", "", leader, flags=re.I), relation=RelationKind.LED_BY)
        return
    affiliation = _INTRODUCTION_AFFILIATION.fullmatch(text)
    match = affiliation or _INTRODUCTION_LEADER.fullmatch(text) or _LEADER_INTRODUCTION.fullmatch(text)
    if not match:
        return
    actor = _normalize(match["actor"])
    if not (_institutional_actor(actor, publisher, "about") or (publisher and (
        actor in {"the lab", "the laboratory"} or actor == "the " + _normalize(publisher)
    ))):
        return
    leader = match["leader"]
    if leader and (not _PERSON_NAME.fullmatch(leader) or _private_text(leader)):
        return
    if affiliation:
        parts = _affiliation_parts(match["affiliation"])
        if not parts or _private_text(text[:match.start("affiliation")]):
            return
        yield from _affiliation_facts(parts)
    if leader:
        yield Fact("lab_lead", leader, relation=RelationKind.LED_BY)


def _directory_units(page, tree, inherited, context):
    headings, groups = _document_units(tree)
    expected = _normalize(inherited.publisher) if inherited.publisher else None
    excluded = _other_lab_sections(tree, headings, expected)

    def in_directory(bid):
        return not (_exclude_unit(tree, bid) or any(
            parent in excluded or tree.blocks[parent].tag in {"aside", "nav", "footer"}
            for parent in tree.paths[bid]
        ))

    def verified_refs(unit):
        if not in_directory(unit.block_id) or page.has_inline_exclusions(unit.indices):
            return ()
        refs = _refs(page, unit.indices)
        return refs if all(in_directory(ref.block_id) and page.validate(ref) for ref in refs) else ()

    def external(outline):
        return any(_NONFACT_SECTION.fullmatch(item.value) or _NONMEMBER_SECTION.fullmatch(item.value)
                   for item in outline)

    for heading in headings:
        if external(_scope_outline(tree, heading.block_id, headings)):
            continue
        if _PAST.fullmatch(heading.value):
            label = "Former roster role"
        elif _PI_HEADING.fullmatch(heading.value) or _INSTITUTIONAL_ROLES.fullmatch(heading.value):
            label = "Roster role"
        else:
            continue
        if refs := verified_refs(heading):
            value = _text(page, heading).strip()
            yield Unit("organization", value, refs, local=Fact("extension", value, label=label))

    anchors = _named_anchors(page, tree, _Target(context.subject_name, context.organization))
    for bid, (anchor, _, _, _) in anchors.items():
        outline = _scope_outline(tree, bid, headings)
        if (_PI_HEADING.fullmatch(anchor.value) or _PI_ROLE.fullmatch(anchor.value)
                or external(outline) or any(_PAST.search(item.value) for item in outline)):
            continue
        name = _text(page, anchor).strip()
        if (not (_PERSON_NAME.fullmatch(name) or bilingual_name(name))
                or _private_text(name) or not (refs := verified_refs(anchor))):
            continue
        section = next((item for item in outline if _PI_HEADING.fullmatch(item.value)), None)
        support = verified_refs(section) if section is not None else ()
        if not support:
            # A role belongs to the smallest card or row with exactly this one name.
            for root in tree.roots(anchor):
                if set(anchors) & tree.descendants[root] != {bid}:
                    break
                roles = [unit for local in sorted(tree.descendants[root]) for unit in groups[local]
                         if _PI_ROLE.fullmatch(unit.value) and tree.local(unit, root)]
                if len(roles) == 1:
                    support = verified_refs(roles[0])
                    break
        if support:
            joint = ((page.snapshot.snapshot_id, section.block_id) if section is not None
                     and _JOINT_PI_HEADING.fullmatch(section.value) else None)
            yield Unit("organization", name, refs, support, local=Fact("lab_lead", name, relation=RelationKind.LED_BY),
                       joint_leadership=joint)


def _organization_units(pages, trees, official, personal_blocks, research_cards, context):
    personal_names = context.organization_other_names | {_normalize(context.subject_name)}
    for snapshot_id, inherited in official.items():
        page, tree = pages[snapshot_id], trees[snapshot_id]
        publisher = inherited.publisher
        if inherited.incoming and all(_OFFICIAL_DIRECTORY.fullmatch(label) for label in inherited.incoming.values()):
            yield from _directory_units(page, tree, inherited, context)
            continue
        expected = _normalize(publisher) if publisher else None
        headings, groups = _document_units(tree)
        anchor = inherited.anchor
        name_block = anchor[1] if anchor else None
        proof = anchor[2] if anchor else ()
        other_sections = _other_lab_sections(tree, headings, expected)
        about_page = not inherited.incoming or any(_ABOUT.fullmatch(label) for label in inherited.incoming.values())
        page_units = [
            replace(unit, local=Fact("research_field", unit.text, relation=RelationKind.RESEARCHES))
            for unit in research_cards[snapshot_id].values()
            if not contains_name(unit.text, personal_names)
            and _organization_professional_value(unit.text, context, structured_topic=True, research=True)
        ]
        introduction_names = set()
        if anchor:
            page_units.append(Unit("organization", anchor[0], proof, local=Fact("name", anchor[0])))
            heading = next(item for item in headings if item.block_id == name_block)
            brand = _lab_brand(_text(page, heading))
            page_units.extend(Unit("organization", fact.value, proof, local=fact)
                              for fact in _affiliation_facts(brand[1]))
        page_units.extend(_official_footer_units(page, tree, publisher, other_sections, main=not inherited.incoming))
        fields = []
        self_proof = {}
        for unit in tree.units:
            path = tree.paths[unit.block_id]
            block = tree.blocks[unit.block_id]
            if (unit.block_id in personal_blocks[snapshot_id] or _exclude_unit(tree, unit.block_id)
                    or any(_organization_person(tree.blocks[bid]) or bid in other_sections
                           or tree.blocks[bid].tag == "aside" for bid in path)):
                context.omitted["organization_heading_or_region"] += 1
                continue
            outline = _scope_outline(tree, unit.block_id, headings)
            if any(_foreign_heading(page, item, expected, personal_names) or _PAST.search(item.value)
                   or _NONCURRENT_ORGANIZATION.search(item.value) for item in outline):
                context.omitted["organization_heading_or_region"] += 1
                continue
            section = outline[0] if outline else None
            named = any(item.block_id == name_block for item in outline)
            parent = tree.blocks[block.parent_id] if block.parent_id is not None else None
            card = next((bid for bid in path if _project_card(tree.blocks[bid])), None)
            project = next((item for item in outline if _PROJECT.fullmatch(item.value)), None)
            if card is not None and project and card not in tree.paths[project.block_id]:
                # A project card may have its own title beneath the official Projects heading.
                section = project
            section_label = section.value if section else ""
            if not _article_attributed(tree, unit.block_id, section):
                context.omitted["organization_heading_or_region"] += 1
                continue
            unknown_section = section is not None and section.block_id != name_block and not _organization_section(
                section_label,
            )
            if section is None:
                # An explicit institutional statement can stand in the official
                # introduction body even if the document supplies no heading.
                if not (about_page and tree.blocks[unit.block_id].tag == "p"
                        and any(tree.blocks[bid].tag == "main" for bid in path)):
                    context.omitted["organization_heading_or_region"] += 1
                    continue
            elif unknown_section and not (
                not inherited.incoming and publisher and block.tag == "p"
                and any(tree.blocks[bid].tag == "main" for bid in path)
            ):
                context.omitted["organization_heading_or_region"] += 1
                continue
            if not named and _ABOUT.fullmatch(section_label) and not about_page:
                context.omitted["organization_heading_or_region"] += 1
                continue
            refs = _refs(page, unit.indices)
            if not refs or page.has_inline_exclusions(unit.indices) or any(
                _exclude_unit(tree, span.block_id) for span in refs
            ):
                context.omitted["organization_unsafe_span"] += 1
                continue
            text = _text(page, unit)
            if _QUOTED_PASSAGE.search(text):
                context.omitted["organization_unsafe_span"] += 1
                continue
            support = _refs(page, section.indices) if section and section.block_id != name_block else ()
            if support and (page.has_inline_exclusions(section.indices) or any(
                not page.validate(span) or _exclude_unit(tree, span.block_id) for span in support
            )):
                context.omitted["organization_unsafe_span"] += 1
                continue
            if unknown_section:
                # An official Main paragraph can explicitly identify the lab's
                # lead inside a descriptive opening that has no About heading.
                for sentence, spans in _segments(page, refs, text, publisher, organization=True):
                    value = _defined_value(sentence)
                    if _INTRODUCTION_WITH_LAB_SUBJECT.fullmatch(value):
                        page_units.extend(
                            Unit("organization", fact.value, spans, support, local=fact)
                            for fact in _introduction_facts(value, publisher, implicit_lab=True)
                        )
                context.omitted["organization_heading_or_region"] += 1
                continue
            if block.tag in _HEADINGS:
                if (project and card is not None and parent and parent.block_id == card
                        and not _organization_section(unit.value)
                        and not _NONFACT_SECTION.fullmatch(unit.value) and not _NONCURRENT_ORGANIZATION.search(text)
                        and _organization_professional_value(text, context)):
                    page_units.append(Unit("organization", text, refs, support, section_label,
                                           local=Fact("activity", text)))
                continue
            statement = _field(tree, unit, groups)
            attribute, field_support = None, ()
            if statement and statement.label:
                label_indices = tuple(index for index in statement.indices if index not in unit.indices)
                if label_indices and page.has_inline_exclusions(label_indices):
                    context.omitted["organization_unsafe_span"] += 1
                    continue
                field_support = _refs(page, label_indices)
                if any(not page.validate(span) or _exclude_unit(tree, span.block_id) for span in field_support):
                    context.omitted["organization_unsafe_span"] += 1
                    continue
                attribute = statement.label, statement.value
            research_item = bool(section and _RESEARCH.fullmatch(section_label)
                                 and _research_list_item(tree, unit, section, groups))
            if (_RESEARCH.fullmatch(section_label) and not research_item
                    and any(tree.blocks[bid].tag == "li" for bid in path)):
                context.omitted["organization_structured_list_excluded"] += 1
                continue
            field_scope = (_organization_field_scope(tree, unit.block_id, section.block_id)
                           if section else None)
            for sentence, spans in _segments(page, refs, text, publisher, organization=True):
                about_intro = section is None and bool(inherited.incoming)
                sentence_value = _defined_value(sentence)
                declaration = _organization_statement(sentence_value, publisher, section_label,
                                                      about_intro=about_intro)
                if declaration and declaration[0] == "name":
                    if not about_page or (section_label and not (named or _ABOUT.fullmatch(section_label))):
                        context.omitted["organization_attribution_unsupported"] += 1
                        continue
                    introduction_names.add(_normalize(declaration[1]))
                citation_support = (*support, *(proof if named else ()), *(field_support if spans == refs else ()))
                if (about_page and block.tag == "p" and (section is None or named or _ABOUT.fullmatch(section_label))):
                    page_units.extend(Unit("organization", fact.value, spans, citation_support, local=fact)
                                      for fact in _introduction_facts(
                                          sentence_value, publisher, implicit_lab=not inherited.incoming and bool(publisher)
                                      ))
                candidate = Unit(
                    "organization", sentence, spans, citation_support, section_label,
                    declared=attribute if spans == refs else None,
                    heading=_text(page, section) if support else None,
                    organization_basis="named" if named else "statement", research_item=research_item,
                    publisher=publisher, about_intro=about_intro,
                )
                if declaration:
                    page_units.append(candidate)
                    kind, value = declaration
                    if section and ((kind == "university" and _institution(value, "university"))
                                    or (kind in {"research_field", "activity"}
                                        and _organization_professional_value(value, context,
                                                                             research=kind == "research_field"))):
                        self_proof.setdefault(field_scope, spans)
                elif research_item and spans == refs:
                    page_units.append(replace(candidate, organization_basis="structure"))
                elif (section and spans == refs and attribute and _organization_field(attribute[0], section_label)):
                    about_topic = _ABOUT.fullmatch(section_label) and attribute[0] in _RESEARCH_FIELDS
                    if (field_scope[1] is None and (named or not about_topic)) or (card is not None and project):
                        page_units.append(replace(candidate, organization_basis="structure"))
                    else:
                        fields.append((field_scope, candidate))
                elif (_PROJECT.fullmatch(section_label) or _NEWS.fullmatch(section_label)) and _LAB_EVENT.fullmatch(
                    _defined_value(sentence)
                ):
                    page_units.append(candidate)
                elif named:
                    # Keep other named-region candidates subject to existing downstream checks.
                    page_units.append(candidate)
                else:
                    context.omitted["organization_attribution_unsupported"] += 1
        if len(introduction_names) > 1 or (expected and introduction_names - {expected}):
            context.omitted["organization_conflicting_publisher"] += 1
            continue
        yield from page_units
        for field_scope, candidate in fields:
            if field_scope in self_proof:
                yield replace(candidate, support=(*candidate.support, *self_proof[field_scope]),
                              organization_basis="structure")
            else:
                context.omitted["organization_attribution_unsupported"] += 1


def prepare_context(state, pages, owned, selected, *, links_only=False, profile_links=()):
    trees = {key: index_document(page.document) for key, page in pages.items()}
    request = state.exploration_request(ExplorationPurpose.ORGANIZATION_CONTEXT)
    main_id = state.exploration.main_snapshot_id()
    laboratory = _official_pages(pages, trees, main_id, state.exploration, request)
    if links_only:
        return laboratory.pending
    subject = state._subject
    target = _Target(subject.name, subject.organization)
    personal_blocks = defaultdict(set)
    for region in owned.values():
        personal_blocks[region.snapshot_id].update(region.blocks)
    anchors = {key: _named_anchors(pages[key], tree, target) for key, tree in trees.items()}
    names = {name for page_anchors in anchors.values() for _, _, aliases, _ in page_anchors.values() for name in aliases}
    known_people = names | {target.normalized}
    research_cards = {
        key: _research_cards(pages[key], trees[key], official.publisher, personal_blocks[key], known_people)
        for key, official in laboratory.pages.items()
    }
    organization_other_names = set()
    for key, tree in trees.items():
        page = pages[key]
        for unit, _, aliases, _ in anchors[key].values():
            if (unit.block_id not in research_cards.get(key, {})
                    and (key not in laboratory.pages or _project_title_container(page, tree, unit) is None)):
                organization_other_names.update(aliases)
    names.discard(target.normalized)
    if selected:
        names.difference_update(selected.region.names)
    about, news = [], []
    for sid, page in laboratory.pages.items():
        if pages[sid].snapshot.method == "http_html" and page.incoming:
            if any(_ABOUT.fullmatch(label) for label in page.incoming.values()):
                about.append(sid)
            elif any(_NEWS.fullmatch(label) for label in page.incoming.values()):
                news.append(sid)
    organization_http = (*about, *((main_id,) if main_id in laboratory.pages else ()), *news)
    prepared = PreparedContext((), laboratory.name, subject.name, subject.organization, frozenset(names),
                               laboratory.laboratory_id, organization_http,
                               organization_other_names=frozenset(organization_other_names))
    if laboratory.conflicts:
        prepared.omitted["organization_conflicting_publisher"] += laboratory.conflicts
    personal_sources = {pages[region.snapshot_id].snapshot.source_id for region in owned.values()}
    organization_units = tuple(_organization_units(
        pages, trees, laboratory.pages, personal_blocks, research_cards, prepared,
    ))
    official_sources = {
        pages[sid].snapshot.source_id for sid, item in laboratory.pages.items()
        if not item.incoming or any(not _OFFICIAL_DIRECTORY.fullmatch(label) for label in item.incoming.values())
    } | {pages[ref.snapshot_id].snapshot.source_id for unit in organization_units for ref in unit.refs}
    prepared.omitted["acquired_without_context"] = len(
        {page.snapshot.source_id for page in pages.values()} - personal_sources - official_sources
    )
    if selected is not None:
        owned_snapshots = {region.snapshot_id for region in owned.values()}
        prepared.omitted["personal_ownership_unsupported"] = len({
            observed.snapshot_id for link in profile_links
            if link.origin.key == selected.key and (observed := link.observation).snapshot_id
            and observed.snapshot_id not in owned_snapshots and observed.dom_snapshot_id not in owned_snapshots
        })
    units = tuple(dict.fromkeys((
        *_personal_units(pages, trees, owned, selected, prepared, state._email.get_secret_value()),
        *organization_units,
    )))
    return replace(prepared, units=units)


def _private_text(value, *, organization_research=False):
    checked = unquote(normalize("NFKC", value))
    return bool(contains_contact(checked) or _UNSAFE_CONTEXT.search(checked)
                or (_RESEARCH_ACCOUNT if organization_research else _ACCOUNT_PLATFORM).search(checked)
                or _THIRD_PARTY_CONTEXT.search(checked) or _OBFUSCATED_EMAIL.search(checked)
                or _DANGEROUS_TOKEN.search(checked)
                or any(ord(char) < 32 and char not in "\t\r\n" for char in checked))


def _professional_value(value, context, *, explicit_interest=False, organization=False, structured_topic=False,
                        organization_research=False):
    """Conservative text slots for topics and open-ended public activities."""
    topic = _LEADING_INITIALISM.sub("", value) if explicit_interest else value
    other_names = context.other_names
    if organization and context.organization_other_names is not None:
        other_names = context.organization_other_names
    if (not topic or len(value) > 180 or _private_text(value, organization_research=organization_research)
            or _ORG_FORBIDDEN.search(value)
            or _NEGATIVE_OR_PLANNED_KOREAN.search(topic)
            or contains_name(value, other_names)
            or not re.fullmatch(r"[\w][\w .&+()'’/-]*", value)
            or re.search(r"\b(?:I|we|he|she|they|my|his|her|their|our|no|"
                         r"am|is|are|was|were|says?|states?|research(?:es)?|works?|working|uses?|studies|from|with|"
                         r"join(?:s|ed)?|lead(?:s|ing)?|directs?|advise[sd]?|focus(?:es|ed|ing)?|"
                         r"interested|reported|according)\b", topic, re.I)):
        return False
    if structured_topic:
        return True
    # A headline or named person's statement is ambiguous in a free-form slot.
    words = _PROPER.findall(topic)
    if organization and len(words) > 1:
        return all(_TECHNICAL_WORD.fullmatch(word) for word in words)
    return len(words) <= 1 and (not words or topic.startswith(words[0]))


def _organization_professional_value(value, context, *, structured_topic=False, research=False):
    return not _NONCURRENT_ORGANIZATION.search(value) and _professional_value(
        value, context, organization=True, structured_topic=structured_topic, organization_research=research,
    )


def _gateway_text(value):
    return normalize("NFKC", unescape(unquote(unescape(value)))).casefold()


def _compact_gateway(value):
    return "".join(char for char in _gateway_text(value) if not char.isspace() and category(char) != "Cf")


def gateway_exclusions(context, email, api_key=""):
    """Check contiguous payload fragments before dropping any individual unit."""
    sensitive = {_compact_gateway(value) for value in (email, api_key, *context.other_names) if value}
    sensitive.discard("")
    split = set()

    def check(parts, *, compacted):
        offsets = [0]
        for part in parts:
            offsets.append(offsets[-1] + len(part))
        text = "".join(parts)
        matches = (
            (match for value in sensitive for match in re.finditer(re.escape(value), text))
            if compacted else
            (match for pattern in (_PHONE, _OBFUSCATED_EMAIL) for match in pattern.finditer(text))
        )
        for match in matches:
            first = bisect_right(offsets, match.start()) - 1
            last = bisect_left(offsets, match.end()) - 1
            if first != last:
                split.update(range(first, last + 1))

    texts = tuple(_compact_gateway(unit.text) for unit in context.units)
    check(texts, compacted=True)
    check([_gateway_text(unit.text) + " " for unit in context.units], compacted=False)
    reasons = []
    for index, (unit, text) in enumerate(zip(context.units, texts, strict=True)):
        heading = _compact_gateway(unit.heading or "")
        if index in split or (heading and any(
            (value in heading + text or value in text + heading)
            and value not in text and value not in heading for value in sensitive
        )):
            reasons.append("gateway_split_sensitive_value")
        else:
            reasons.append(gateway_exclusion(unit, context, email, api_key))
    return reasons


def gateway_exclusion(unit, context, email, api_key=""):
    """Check both payload fields before batching without recording their values."""
    value = unit.text.strip()
    if not value or unit.local is not None:
        return "gateway_empty_or_local_fact"
    if (unit.scope == "organization" and _RESEARCH_SELF.match(value)
            and (unit.about_intro or _RESEARCH.fullmatch(unit.section))):
        return "gateway_ambiguous_attribution"
    secrets = tuple(compact for token in (email, api_key) if (compact := _compact_gateway(token)))
    for part in (value, unit.heading or ""):
        checked = _gateway_text(part)
        compact = _compact_gateway(part)
        if any(secret in compact for secret in secrets):
            return "gateway_sensitive_value"
        if contains_name(checked, context.other_names) or any(
            alias in compact for name in context.other_names if len(alias := _compact_gateway(name)) >= 4
        ):
            return "gateway_other_person"
    if ((_private_text(value) or _private_text(_gateway_text(value)))
            and _join_event(unit, context, _defined_value(value)) is None
            or re.match(r"^(?:lab director|lab lead|principal investigator)\s*[:：]", value, re.I)
            or (unit.scope == "organization" and unit.declared and unit.declared[0] in _LEADER_FIELDS)):
        return "gateway_unsafe_text"
    if unit.heading:
        heading = _normalize(unit.heading)
        if (_private_text(unit.heading) or heading != unit.section or not (personal_section(heading) or any(
            pattern.fullmatch(heading) for pattern in (*_ORGANIZATION_SECTIONS, _INTEREST, _PERSONAL_SECTION)
        ))):
            return "gateway_unsafe_heading"
    if unit.scope == "organization" and re.search(r"\b(?:I|me|my|he|she|his|her|they|their)\b", value, re.I):
        return "gateway_ambiguous_attribution"
    # Grounded names in the request are local allowlist inputs, not payload metadata.
    unknown = value
    for name in (context.subject_name if unit.scope == "personal" else None,
                 context.lab_name, context.organization):
        if name:
            unknown = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "known name", unknown, flags=re.I)
    if re.search(r"[^\x00-\x7f]", normalize("NFKC", unknown).replace("’", "'").replace("–", "-")):
        return "gateway_text_character_policy"
    if re.search(r"\b(?:mr|ms|mrs|dr|prof)\.?\s|\b(?:named|with|and his|and her)\b", unknown, re.I):
        return "gateway_ambiguous_attribution"
    if not (unit.heading or _role(_normalize(unknown)) or re.match(
        r"(?:I |my |our |known name\b|role\s*:|affiliation\s*:|research\b|activity\s*:)", unknown, re.I
    )):
        return "gateway_ambiguous_attribution"
    proper = [match for match in _PROPER.finditer(unknown) if match[0] != "PhD"]
    if any(match.start() != 0 and not re.match(r"Research assistant\b", unknown[match.start():])
           for match in proper):
        return "gateway_ambiguous_attribution"
    return None


def _date(value):
    parts = value.split("-")
    return "-".join([parts[0], *(part.zfill(2) for part in parts[1:])])


def _time(kind, start, end=None):
    key = kind, _date(start), _date(end) if end else None
    try:
        TemporalMeaning(kind=key[0], start=key[1], end=key[2])
    except ValueError:
        return None
    return key


def _defined_value(value):
    return value.strip().removesuffix(".").strip()


def _institution(value, kind):
    return (kind == organization_subtype("", value) and not _private_text(value)
            and bool(re.fullmatch(r"[\w][\w .&'’()\-]{1,119}", value)))


def _institutional_actor(actor, lab_name, section, *, korean=False):
    actor = _normalize(actor)
    return bool((lab_name and actor == _normalize(lab_name))
                or actor in (_KOREAN_LAB_SELF if korean else _LAB_SELF)
                or (actor == "we" and _ABOUT.fullmatch(section)))


def _organization_statement(text, lab_name, section, *, about_intro=False):
    if intro := _LAB_INTRODUCTION.fullmatch(text):
        name = intro["english"] or intro["korean"]
        if _LAB_NAME.fullmatch(_normalize(name)) and not _private_text(text):
            return "name", name
        return None
    if (denial := _KOREAN_LAB_DENIAL.fullmatch(text)) and _institutional_actor(
        denial["actor"], lab_name, section, korean=True,
    ):
        university = "소속" in text
        value = re.sub(r"(?:의|에)$", "", denial["value"]) if university else denial["value"]
        return ("denied_university" if university else "denied_research"), value
    if not _NEGATIVE_OR_PLANNED_KOREAN.search(text) and (statement := _KOREAN_LAB_STATEMENT.fullmatch(text)):
        if not _institutional_actor(statement["actor"], lab_name, section, korean=True):
            return None
        value = statement["value"]
        if re.search(r"소속(?:입니다|이다|되어 있습니다)$", text):
            return "university", re.sub(r"(?:의|에)$", "", value)
        if re.search(r"연구(?:합니다|하고 있습니다|한다)$", text):
            return "research_field", value
        if _ABOUT.fullmatch(section) or _PROJECT.fullmatch(section) or _NEWS.fullmatch(section):
            return "activity", value
        return None
    if (_ABOUT.fullmatch(section) or _PROJECT.fullmatch(section) or _NEWS.fullmatch(section)) and (
        activity := _LAB_ACTIVITY.fullmatch(text)
    ):
        if _institutional_actor(activity["actor"], lab_name, section):
            return "activity", activity["value"]
    # "Our research focuses on" supplies an explicit institutional subject in
    # an attributed introduction or research region.
    match = _LAB_STATEMENT.fullmatch(text)
    if match is None:
        return None
    actor = _normalize(match["actor"])
    verb = match["verb"].casefold()
    if actor == "our research":
        if (verb not in {"focuses on", "focus on"}
                or not (about_intro or _ABOUT.fullmatch(section) or _RESEARCH.fullmatch(section))
                or _RESEARCH_METHOD.search(match["value"])):
            return None
    elif actor == "we" and (about_intro or _RESEARCH.fullmatch(section)):
        if verb in _LAB_AFFILIATION | _LAB_AFFILIATION_DENIAL or _RESEARCH_METHOD.search(match["value"]):
            return None
    elif not _institutional_actor(match["actor"], lab_name, section):
        return None
    if verb in _LAB_AFFILIATION_DENIAL:
        return "denied_university", match["value"]
    if verb.startswith(("does not ", "do not ")):
        return "denied_research", match["value"]
    return ("university" if verb in _LAB_AFFILIATION else "research_field"), match["value"]


def _join_event(unit, context, text):
    if unit.scope != "personal":
        return None
    subject = re.escape(context.subject_name)
    lab = re.escape(context.lab_name) if context.lab_name else r"[\w .&'’()-]+ (?:Lab|Laboratory)"
    match = re.fullmatch(rf"(?:I|{subject}) joined ({lab}) in ({_DATE})", text, re.I)
    if match and (temporal := _time("event", match[2])) and not _private_text(text[:match.start(2)]):
        # Only the validated calendar slot is exempt from the contact check.
        return Fact("activity", "Joined " + match[1], temporal=temporal)
    return None


def _rule_facts(unit, context):
    text = _defined_value(unit.text)
    if unit.local is not None:
        yield unit.local
        return
    if event := _join_event(unit, context, text):
        yield event
        return
    if unit.scope == "organization" and (_PROJECT.fullmatch(unit.section) or _NEWS.fullmatch(unit.section)):
        if (event := _LAB_EVENT.fullmatch(text)) and _institutional_actor(event["actor"], unit.publisher, unit.section):
            temporal = _time("event", event["date"])
            if temporal and _organization_professional_value(event["value"], context):
                yield Fact("activity", f"{event['verb'].capitalize()} {event['value']}", temporal=temporal)
            return
    strict_private = _private_text(text)
    if strict_private and (unit.scope != "organization" or _private_text(text, organization_research=True)):
        return
    label, separator, value = text.replace("：", ":", 1).partition(":")
    label = _normalize(label) if separator else ""
    value = value.strip()
    if unit.declared:
        label, value = unit.declared[0], _defined_value(unit.declared[1])
    subject = re.escape(context.subject_name)
    if unit.scope == "organization":
        if _NONCURRENT_ORGANIZATION.search(text) or _NEGATIVE_OR_PLANNED_KOREAN.search(text):
            return
        statement = _organization_statement(text, unit.publisher, unit.section, about_intro=unit.about_intro)
        if not strict_private and statement and statement[0] == "name":
            yield Fact("name", statement[1])
        if not strict_private and statement and statement[0] == "university" and _institution(statement[1], "university"):
            yield Fact("university", statement[1], relation=RelationKind.PART_OF)
        if not strict_private and _ABOUT.fullmatch(unit.section):
            if label in _UNIVERSITY_FIELDS and _institution(value, "university"):
                yield Fact("university", value, relation=RelationKind.PART_OF)
            if label in _LEADER_FIELDS and _PERSON_NAME.fullmatch(value):
                yield Fact("lab_lead", value, relation=RelationKind.LED_BY)
        if label in _RESEARCH_FIELDS and _organization_field(label, unit.section):
            topic = value
        elif statement and statement[0] == "research_field":
            topic = statement[1]
        else:
            topic = text if not (
                _LAB_STATEMENT.fullmatch(text) or _LAB_ACTIVITY.fullmatch(text) or _KOREAN_SENTENCE_END.search(text)
            ) and _RESEARCH.fullmatch(unit.section) and (
                unit.organization_basis == "named" or unit.research_item
            ) else ""
        if _organization_professional_value(topic, context, research=True):
            yield Fact("research_field", topic, relation=RelationKind.RESEARCHES)
        if strict_private:
            return
        if (_PROJECT.fullmatch(unit.section) or _NEWS.fullmatch(unit.section)) and label in _ACTIVITY_FIELDS:
            if _organization_professional_value(value, context):
                yield Fact("activity", value)
        if statement and statement[0] == "activity" and _organization_professional_value(statement[1], context):
            yield Fact("activity", statement[1])
        return

    if not unit.past_role_section and not _PROSPECTIVE_ROLE.search(text):
        if label in {"role", "position", "jobtitle", "직책"} and _role(_normalize(value)):
            yield Fact("role", _individual_role(value))
        elif _role(_normalize(text)):
            yield Fact("role", _individual_role(text))
        if (personal_section(unit.section) == "bio" and (affiliation := re.fullmatch(
            rf"(?:I am|{subject} is) (?:currently )?an? {_STUDENT_AFFILIATION}", text, re.I,
        )) and _academic_value(text, context) and _institution(affiliation["university"], "university")):
            yield Fact("role", _individual_role(affiliation["role"]))
            yield Fact("university", affiliation["university"])
    if label in {"laboratory", "lab", "연구실", "university", "대학교", "affiliation", "소속"}:
        subtype = organization_subtype(label if label != "연구실" else "laboratory", value)
        if subtype in {"laboratory", "university"} and _institution(value, subtype):
            yield Fact(subtype, value)
    if match := re.fullmatch(
        rf"(?:I am|{subject} is) (?:affiliated with|an? (?:member|student|researcher) (?:of|at|in)) (.+)", text, re.I
    ):
        subtype = organization_subtype("", match[1])
        if subtype in {"laboratory", "university"} and _institution(match[1], subtype):
            yield Fact(subtype, match[1])
    interest_label = label in {"research interests", "research interest", "interest", "연구 관심 분야"}
    interest_statement = re.fullmatch(rf"(?:I am|{subject} is) interested in (.+)", text, re.I)
    if particular := re.fullmatch(rf"(?:I am|{subject} is) particularly interested in (.+)", text, re.I):
        groups = re.split(r",\s+especially in\s+", particular[1], maxsplit=1, flags=re.I)
        for group in groups:
            for topic in re.split(r",\s+(?:and\s+)?", group, flags=re.I):
                if _professional_value(topic, context, explicit_interest=True):
                    yield Fact("interest", topic, relation=RelationKind.INTERESTED_IN)
    elif focus := re.fullmatch(r"my research interests (?:center|centre|focus) on (.+)", text, re.I):
        topic = focus[1]
        parts = re.split(r" from ", topic, maxsplit=1, flags=re.I)
        if len(topic) <= 180 and all(_professional_value(part, context, explicit_interest=True) for part in parts):
            yield Fact("interest", topic, relation=RelationKind.INTERESTED_IN)
    else:
        if interest_label:
            topic = value
        elif interest_statement:
            topic = interest_statement[1]
        else:
            topic = text if _INTEREST.fullmatch(unit.section) else ""
        if _professional_value(topic, context, explicit_interest=interest_label or interest_statement is not None):
            yield Fact("interest", topic, relation=RelationKind.INTERESTED_IN)
    if label in {"activity", "활동"} and _professional_value(value, context):
        yield Fact("activity", value)
    if match := re.fullmatch(rf"(?:I|{subject}) participated in (.+?)(?: in ({_DATE}))?", text, re.I):
        temporal = _time("event", match[2]) if match[2] else None
        if (match[2] is None or temporal is not None) and _professional_value(match[1], context):
            yield Fact("participation", match[1], temporal=temporal, relation=RelationKind.PARTICIPATED_IN)
    if match := re.fullmatch(rf"(?:I|{subject}) was an? (.+?) from ({_DATE}) to ({_DATE})", text, re.I):
        if _role(_normalize(match[1])) and (temporal := _time("period", match[2], match[3])):
            yield Fact("role", _individual_role(match[1]), temporal=temporal)
    if match := re.fullmatch(rf"As of ({_DATE}), (?:I am|{subject} is) an? (.+)", text, re.I):
        if _role(_normalize(match[2])) and (temporal := _time("as_of", match[1])):
            yield Fact("role", _individual_role(match[2]), temporal=temporal)


def _extension(unit, context):
    text = _defined_value(unit.text)
    if _private_text(text) or unit.local is not None:
        return None
    label, separator, value = text.partition(":")
    if unit.scope == "organization":
        if not separator and unit.declared:
            label, value = unit.declared
        if ((_PROJECT.fullmatch(unit.section) or _NEWS.fullmatch(unit.section))
                and _PROFESSIONAL_EXTENSION.fullmatch(label) and _organization_professional_value(value.strip(), context)):
            return Fact("extension", value.strip(), label=label)
        return None
    if (separator and _PROFESSIONAL_EXTENSION.fullmatch(label) and _professional_value(value.strip(), context)
            and unit.scope == "personal"):
        return Fact("extension", value.strip(), label=label)
    # A bounded natural-language frame captures its object, not any substring of the sentence.
    prefix = r"(?:In addition to my [\w -]+ research,\s+)?"
    actor = rf"(?:I maintain|{re.escape(context.subject_name)} maintains)"
    if unit.scope == "personal" and (match := re.fullmatch(
        rf"{prefix}{actor} (?:an? |the )?(.+?)(?: for .+)?", text, re.I
    )):
        if _professional_value(match[1], context):
            return Fact("extension", match[1], label="Maintained resource")
    return None


def _profile_timing(text):
    """Recognize explicit, visible date suffixes without treating them as values."""
    if match := _PROFILE_PERIOD.fullmatch(text):
        end = None if match["end"].casefold() == "present" else match["end"]
        return match["value"].rstrip(" ,–—"), _time("period", match["start"], end), True
    if match := _PROFILE_TIME.fullmatch(text):
        kind = "period" if match["marker"].casefold() == "since" else "event"
        return match["value"], _time(kind, match["start"]), True
    return text, None, False


def _academic_value(value, context):
    return (bool(re.fullmatch(r"[\w][\w .,&+()'’–—/-]{1,179}", value))
            and not _private_text(value) and not _NEGATIVE_OR_PLANNED_KOREAN.search(value)
            and not contains_name(value, context.other_names)
            and not re.search(r"\b(?:they|he|she|his|her|their|according to|said|says|reported)\b", value, re.I))


def _role_value(value):
    return not _PROSPECTIVE_ROLE.search(value) and (_role(_normalize(value)) or bool(_ROLE_TITLE.fullmatch(value)))


def _career_value(value, context):
    workplace = _WORKPLACE.fullmatch(value)
    return (workplace is not None and _role_value(workplace["role"])
            and _academic_value(workplace["institution"], context) and _academic_value(value, context))


def _personal_topic(value, context):
    proper = _PROPER.findall(value)
    return (_professional_value(value, context, structured_topic=True)
            and (len(proper) < 2 or all(_TECHNICAL_WORD.fullmatch(word) for word in proper)))


def _structured_personal_facts(unit, context):
    if unit.scope != "personal" or unit.local is not None:
        return
    label, value = unit.declared or ("", unit.text)
    value, temporal, dated = _profile_timing(_defined_value(value))
    if (dated and temporal is None) or not _academic_value(value, context):
        return
    section = personal_section(unit.section)
    if (label in _ROLE_LABELS and _role_value(value)
            and (not unit.past_role_section and section != "career" or temporal is not None)):
        yield Fact("role", _individual_role(value), temporal=temporal)
    if ((label in _EDUCATION_LABELS or unit.structured_item and section == "education") and _DEGREE.match(value)
            or label in _MAJOR_LABELS and _personal_topic(value, context)):
        yield Fact("extension", value, label="Education", temporal=temporal)
    if (label in _CAREER_LABELS or unit.structured_item and section == "career") and _career_value(value, context):
        yield Fact("extension", value, label="Career", temporal=temporal)
    if unit.structured_item and not label and temporal is None and section == "interest":
        if _personal_topic(value, context):
            yield Fact("interest", value, relation=RelationKind.INTERESTED_IN)
    if unit.structured_item and not label and section == "activity":
        if _personal_topic(value, context):
            yield Fact("activity", value, temporal=temporal)


def _stated_personal_facts(unit, context):
    """Validate explicit first-person or named statements in a verified region."""
    if unit.scope != "personal" or unit.local is not None:
        return
    text, temporal, dated = _profile_timing(_defined_value(unit.text))
    if dated and temporal is None:
        return
    if match := _SELF_INTEREST.fullmatch(text):
        if temporal is None and _professional_value(match["topic"], context, explicit_interest=True):
            yield Fact("interest", match["topic"], relation=RelationKind.INTERESTED_IN)
        return
    actor = re.match(rf"(?:I|{re.escape(context.subject_name)})\s+", text, re.I)
    if actor is None:
        return
    statement = text[actor.end():]
    if actor[0].strip().casefold() != "i":
        if statement.startswith("is "):
            statement = "am " + statement[3:]
        elif statement.startswith("has "):
            statement = statement[4:]
    if (match := _SELF_ROLE.fullmatch(statement)) and not unit.past_role_section:
        value = match["role"]
        if _role_value(value) and _academic_value(value, context) and (not temporal or temporal[0] == "period"):
            yield Fact("role", _individual_role(value), temporal=temporal)
    if match := _SELF_EDUCATION.fullmatch(statement):
        value = match["education"]
        if _DEGREE.match(value) and _academic_value(value, context):
            yield Fact("extension", value, label="Education", temporal=temporal)
    if match := _SELF_CAREER.fullmatch(statement):
        value = match["career"]
        if _career_value(value, context):
            yield Fact("extension", value, label="Career", temporal=temporal)
    if match := _SELF_PARTICIPATION.fullmatch(statement):
        if (not temporal or temporal[0] == "event") and _professional_value(match["event"], context):
            yield Fact("participation", match["event"], temporal=temporal, relation=RelationKind.PARTICIPATED_IN)


def rule_proposals(context, diagnostics=None):
    proposals = []
    for unit in context.units:
        records = (fact for fact in _stated_personal_facts(unit, context) if fact.kind == "extension")
        facts = tuple(dict.fromkeys((*_rule_facts(unit, context), *_structured_personal_facts(unit, context), *records)))
        if not facts and diagnostics is not None:
            diagnostics.omitted[f"{unit.scope}_no_rule_candidate"] += 1
        proposals.extend(Proposal(fact.kind, fact.value, (unit,), fact.label, fact.temporal) for fact in facts)
    return tuple(proposals)


def _match(citation, proposal, context):
    if citation.scope == "personal" and citation.local is None:
        for fact in (*_structured_personal_facts(citation, context), *_stated_personal_facts(citation, context)):
            if (fact.kind, _normalize(fact.value), fact.label, fact.temporal) == (
                proposal.kind, _normalize(proposal.value), proposal.label, proposal.temporal
            ):
                return fact
    facts = tuple(_rule_facts(citation, context))
    extension = _extension(citation, context)
    if extension is not None:
        facts += (extension,)
    return next((fact for fact in facts if (fact.kind, fact.value, fact.label, fact.temporal) ==
                 (proposal.kind, proposal.value, proposal.label, proposal.temporal)), None)


def _contradictions(context):
    """Explicit scoped denials can suppress a current fact supported elsewhere."""
    subject = re.escape(context.subject_name)
    for unit in context.units:
        text = _defined_value(unit.text)
        if unit.scope == "personal":
            if match := re.fullmatch(rf"(?:I am|{subject} is) not interested in (.+)", text, re.I):
                yield unit.scope, "interest", _normalize(match[1])
            if match := re.fullmatch(rf"(?:I am|{subject} is) (?:not|no longer) an? (.+)", text, re.I):
                if _role(_normalize(match[1])):
                    yield unit.scope, "role", _normalize(_individual_role(match[1]))
        else:
            statement = _organization_statement(text, unit.publisher, unit.section, about_intro=unit.about_intro)
            if statement:
                kind, value = statement
                if kind == "denied_research" and _organization_professional_value(
                    value, context, structured_topic=True, research=True,
                ):
                    yield unit.scope, "research_field", _normalize(value)
                elif kind == "denied_university" and _institution(value, "university"):
                    yield unit.scope, "university", _normalize(value)


def _merge_bilingual_leaders(grouped, singular, rule_keys, gateway_keys):
    slot = ("organization", "lab_lead", None)
    candidates = {key: fact for key, (_, fact, _) in grouped.items() if (key[0], key[1], key[4]) == slot}
    aliases = defaultdict(set)
    for key, fact in candidates.items():
        if pair := bilingual_name(_LEADER_TITLE.sub("", fact.value)):
            for name in pair:
                aliases[_normalize(name)].add(key)
    for key in candidates:
        matches = aliases.get(key[3], ())
        if len(matches) != 1:
            continue
        destination, = matches
        grouped[destination][2].update(grouped.pop(key)[2])
        singular[slot].discard(key[3])
        if key in rule_keys:
            rule_keys.add(destination)
        if key in gateway_keys:
            gateway_keys.add(destination)


def validate_proposals(context, pages, owned, rules, suggestions, diagnostics):
    scopes = set(context.units)
    grouped = {}
    singular = defaultdict(set)

    def validate(proposals, keys):
        for proposal in proposals:
            citations = proposal.citations
            if not citations or any(unit not in scopes for unit in citations):
                diagnostics.omitted["stale_context"] += 1
                continue
            scope = citations[0].scope
            if any(unit.scope != scope or not all(_span_valid(pages, span) for span in unit.evidence)
                   or (unit.scope == "personal" and (
                       unit.ownership_id not in owned or not all(
                           validate_region_evidence(pages[span.snapshot_id], owned[unit.ownership_id], span)
                           for span in unit.refs)))
                   for unit in citations):
                diagnostics.omitted["invalid_evidence"] += 1
                continue
            facts = tuple(_match(unit, proposal, context) for unit in citations)
            if facts[0] is None or any(fact != facts[0] for fact in facts):
                diagnostics.omitted["unsupported_candidate"] += 1
                continue

            fact = facts[0]
            latest = (fact.temporal[2] or fact.temporal[1]) if fact.temporal else None
            if latest and any(
                (captured_on := pages[span.snapshot_id].captured_on) is not None
                and latest > captured_on.isoformat()[:len(latest)]
                for unit in citations for span in unit.refs
            ):
                diagnostics.omitted["unsupported_temporal"] += 1
                continue
            value = (_leader_key(fact.value) if fact.kind == "lab_lead" else
                     fact.value if fact.kind == "email" else _normalize(fact.value))
            key = (scope, fact.kind, _normalize(fact.label or ""), value, fact.temporal, fact.relation)
            if key not in grouped:
                grouped[key] = (scope, fact, {})
            grouped[key][2].update(dict.fromkeys(citations))
            keys.add(key)
            if fact.kind in {"name", "role", "university", "laboratory", "lab_lead", "department"}:
                # Explicitly dated past roles can coexist with the current role.
                singular[(scope, fact.kind, fact.temporal)].add(value)

    rule_keys, gateway_keys = set(), set()
    validate(rules, rule_keys)
    validate(suggestions, gateway_keys)
    _merge_bilingual_leaders(grouped, singular, rule_keys, gateway_keys)
    current_slot = ("personal", "role", None)
    if any(unit.local is not None and unit.local.kind == "role" for unit in context.units):
        subject = re.escape(context.subject_name)
        for unit in context.units:
            if unit.scope != "personal" or unit.past_role_section:
                continue
            match = re.fullmatch(rf"(?:I am|{subject} is) an? (.+)", _defined_value(unit.text), re.I)
            if match and _role(_normalize(match[1])) and not _PROSPECTIVE_ROLE.search(match[1]):
                singular[current_slot].add(_normalize(_individual_role(match[1])))
    conflicts = {slot for slot, values in singular.items() if len(values) > 1}
    leader_slot = ("organization", "lab_lead", None)
    if leader_slot in conflicts:
        joint_groups = defaultdict(set)
        for key, (_, fact, units) in grouped.items():
            if fact.kind == "lab_lead":
                for unit in units:
                    if unit.joint_leadership is not None:
                        joint_groups[unit.joint_leadership].add(key[3])
        if any(values == singular[leader_slot] for values in joint_groups.values()):
            conflicts.remove(leader_slot)
    diagnostics.omitted["conflict"] += len(conflicts)
    denied = set(_contradictions(context))
    accepted = []
    for key, (scope, fact, units) in grouped.items():
        if (scope, fact.kind, fact.temporal) in conflicts:
            continue
        if fact.temporal is None and (scope, fact.kind, _normalize(fact.value)) in denied:
            diagnostics.omitted["conflict"] += 1
            continue
        accepted.append((scope, fact, tuple(units)))
        if key in gateway_keys - rule_keys:
            diagnostics.hybrid_added += 1
    return accepted


TAXONOMY = {
    "name": ("identity", "name"), "role": ("identity", "role"),
    "laboratory": ("affiliation", "laboratory"), "university": ("affiliation", "university"),
    "department": ("affiliation", None),
    "email": ("contact", "email"), "interest": ("interest", None),
    "activity": ("activity", None), "participation": ("activity", None),
    "research_field": ("interest", "research_field"), "lab_lead": ("relationship", "lab_lead"),
}
ENDPOINT_KINDS = {
    RelationKind.PART_OF: EntityKind.UNIVERSITY,
    RelationKind.LED_BY: EntityKind.PERSON,
    RelationKind.RESEARCHES: EntityKind.RESEARCH_TOPIC,
    RelationKind.INTERESTED_IN: EntityKind.RESEARCH_TOPIC,
    RelationKind.PARTICIPATED_IN: EntityKind.ACTIVITY,
}
