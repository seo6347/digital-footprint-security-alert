"use strict";

const byId = id => document.getElementById(id);
const form = byId("subjectForm");
const submit = form.querySelector('button[type="submit"]');
const actions = byId("sessionActions");
const sessions = "/api/v03/sessions";
const tabs = [...document.querySelectorAll("[data-tab]")];
let settings;
let session;
let result;
let busy = false;

function element(tag, content, className) {
    const node = document.createElement(tag);
    if (content !== undefined) node.textContent = content;
    if (className) node.className = className;
    return node;
}

function button(label, onClick, className = "btn") {
    const node = element("button", label, className);
    node.type = "button";
    node.addEventListener("click", onClick);
    return node;
}

function page(id) {
    document.querySelectorAll(".page").forEach(section => {
        section.classList.toggle("active", section.id === id);
    });
    window.scrollTo(0, 0);
}

function progress(title, detail, loading = true) {
    page("loading");
    byId("progressTitle").textContent = title;
    byId("progressDetail").textContent = detail;
    byId("progressSpinner").classList.toggle("hidden", !loading);
    actions.replaceChildren();
}

async function api(path, body) {
    const response = await fetch(path, body === undefined ? {} : {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
        const error = new Error(data?.detail?.message || "서버 응답을 읽을 수 없습니다.");
        error.code = data?.detail?.code;
        throw error;
    }
    return data;
}

function sessionUrl(action = "") {
    return sessions + "/" + encodeURIComponent(session.request_id) + action;
}

function postAction(path, body = {}) {
    return api(sessionUrl(path), {revision: session.revision, ...body});
}

async function run(task) {
    if (busy) return;
    busy = true;
    submit.disabled = true;
    try {
        await task();
    } catch (error) {
        const message = error instanceof TypeError ? "서버 연결을 확인해 주세요." : error.message;
        if (!session) {
            page("input");
            byId("formError").textContent = message;
        } else {
            progress("분석을 이어갈 수 없습니다", message, false);
            actions.append(button("세션 다시 확인", () => run(async () => drive(await api(sessionUrl())))),
                button("입력 화면으로", reset, "textbtn"));
        }
    } finally {
        busy = false;
        refreshOtp();
    }
}

function reset() {
    session = null;
    result = null;
    page("input");
}

function cancelButton(label = "분석 종료") {
    return button(label, () => run(async () => {
        await postAction("/cancel");
        reset();
    }), "textbtn");
}

function consentOption(label, available) {
    const checkbox = element("input");
    checkbox.type = "checkbox";
    const row = element("label", undefined, "check");
    row.append(checkbox, element("span", label));
    if (available) actions.append(row);
    return checkbox;
}

function laboratoryApproval() {
    progress(session.direct_scopes.length ? "등록된 연구실 직접 분석" : "검색 후보 선택",
        session.diagnostic.message + " 선택한 사이트와 해당 호스트의 robots.txt를 방문합니다.", false);
    const b = consentOption("검증에 필요한 공개 원문 발췌를 프로파일링 서비스에 전송하는 데 동의합니다.",
        settings.profiling_llm_available);
    const c = consentOption("검증된 사실 유형과 참조를 개인화 서비스에 전송하는 데 동의합니다.",
        settings.analysis_llm_available);
    const approvals = [
        ...session.candidates,
        ...session.direct_scopes.map(scope_url => ({origin: "direct_url", scope_url})),
    ];
    for (const approval of approvals) {
        const origin = approval.origin === "search_candidate" ? "검색 후보 승인" : "직접 URL 승인";
        actions.append(button(origin + " · " + approval.scope_url, () => run(async () => {
            await drive(await postAction("/approve", {
                approval, profiling_llm_approved: b.checked, analysis_llm_approved: c.checked,
            }));
        })));
    }
    actions.append(cancelButton());
}

function membershipConfirmation() {
    progress("구성원 확인이 필요합니다", "원문 근거를 확인해 주세요. 공개 이메일이 일치해야 개인 분석이 가능합니다.", false);
    const offer = session.confirmation;
    function respond(action, candidate_id = null) {
        return run(async () => {
            const view = await api(sessionUrl("/confirmation"), {
                schema_version: "v0.3", request_id: session.request_id, revision: offer.revision, action, candidate_id,
            });
            if (action === "defer") {
                session = view;
                progress("구성원 확인을 보류했습니다", "같은 세션에서 확인을 이어갈 수 있습니다.", false);
                actions.append(button("확인 이어가기", () => run(async () => drive(await api(sessionUrl())))),
                    cancelButton());
            } else {
                await drive(view);
            }
        });
    }
    for (const candidate of offer.candidates) {
        const card = element("article", undefined, "card");
        card.append(element("h2", candidate.label));
        for (const record of offer.evidence.filter(item => candidate.evidence_ids.includes(item.evidence_id))) {
            card.append(element("blockquote", record.quote));
        }
        card.append(button("이 후보 확인", () => respond("confirm", candidate.candidate_id)),
            button("이 후보 거절", () => respond("reject", candidate.candidate_id), "textbtn"));
        actions.append(card);
    }
    actions.append(button("나중에 확인", () => respond("defer"), "textbtn"), cancelButton());
}

async function drive(view) {
    session = view;
    if (session.phase === "running") {
        progress("공개 정보와 근거 분석 중", "승인된 사이트에서 자료를 탐색하고, 귀속 검증 후 위험을 분석합니다.");
        while (session.phase === "running") {
            if (session.retry_after_seconds) {
                await new Promise(resolve => setTimeout(resolve, Math.ceil(session.retry_after_seconds * 1000)));
            }
            session = await postAction("/advance");
        }
    }
    if (session.phase === "awaiting_laboratory_approval") laboratoryApproval();
    else if (session.phase === "awaiting_member_confirmation") membershipConfirmation();
    else if (session.phase === "completed") showResult(session.result);
    else {
        progress("분석 세션이 종료되었습니다", "새 입력으로 다시 시작할 수 있습니다.", false);
        actions.append(button("입력 화면으로", reset));
    }
}

const sendCode = byId("sendCode");
const verifyCode = byId("verifyCode");
const otp = byId("otp");
const fields = ["name", "organization", "email", "subjectConsent"].map(byId);
let expires = 0;
let resendAt = 0;
let verified = false;
let sending = false;

function identity() {
    const subject = Object.fromEntries(fields.slice(0, 3).map(node => [node.id, node.value.trim()]));
    return {subject, consent: byId("subjectConsent").checked};
}

function refreshOtp() {
    const remaining = deadline => Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    const left = remaining(expires);
    const wait = remaining(resendAt);
    const ready = settings?.ready && form.checkValidity() && !busy && !sending;
    submit.disabled = !(ready && verified && left);
    sendCode.disabled = !ready || wait > 0 || (verified && left > 0);
    sendCode.textContent = (resendAt ? "인증번호 재발송" : "이메일 인증번호 발송") + (wait ? " (" + wait + "초)" : "");
    verifyCode.disabled = !ready || !left || !/^[0-9]{6}$/.test(otp.value);
    byId("codeRow").classList.toggle("hidden", !expires || verified);
    const timer = byId("otpTimer");
    const message = sending ? "처리 중…" : !expires ? "" : !left ? "인증 시간이 만료되었습니다. 다시 발송해 주세요."
        : (verified ? "이메일 인증 완료 · 분석 시작까지 " : "인증번호 유효 시간 ")
        + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (timer.textContent !== message) timer.textContent = message;
}

function clearOtp() {
    expires = 0;
    verified = false;
    otp.value = "";
    byId("formError").textContent = "";
    refreshOtp();
}

async function emailAction(check) {
    if (sending || busy || !form.reportValidity()) return;
    const body = identity();
    if (check) body.code = otp.value;
    else clearOtp();
    byId("formError").textContent = "";
    sending = true;
    fields.forEach(node => { node.disabled = true; });
    refreshOtp();
    try {
        const response = await api("/api/v03/email/" + (check ? "verify" : "send"), body);
        expires = Date.now() + response.expires_in * 1000;
        verified = check;
        if (check) otp.value = "";
        else resendAt = Date.now() + response.resend_after * 1000;
    } catch (error) {
        if (error.code === "delivery_failed") resendAt = Date.now() + 60000;
        if (["otp_locked", "otp_expired"].includes(error.code)) clearOtp();
        byId("formError").textContent = error instanceof TypeError ? "서버 연결을 확인해 주세요." : error.message;
    } finally {
        sending = false;
        fields.forEach(node => { node.disabled = false; });
        refreshOtp();
        if (!check && expires) otp.focus();
    }
}

fields.forEach(node => node.addEventListener("input", clearOtp));
otp.addEventListener("input", refreshOtp);
sendCode.addEventListener("click", () => emailAction(false));
verifyCode.addEventListener("click", () => emailAction(true));
setInterval(refreshOtp, 1000);

form.addEventListener("submit", event => {
    event.preventDefault();
    refreshOtp();
    if (submit.disabled) return;
    const body = identity();
    session = null;
    run(async () => {
        progress("연구실 검색 중", "검색 결과에서 허용된 연구실을 확인하고 있습니다.");
        let started;
        try {
            started = await api(sessions, body);
        } catch (error) {
            // The deployment middleware throttles before consuming the grant.
            if (error.code !== "dfsa_rate_limited") clearOtp();
            throw error;
        }
        clearOtp();
        await drive(started);
    });
});

const relationLabels = {
    MEMBER_OF: "소속", PART_OF: "소속 기관", LED_BY: "책임자", RESEARCHES: "연구 분야",
    INTERESTED_IN: "관심 분야", PARTICIPATED_IN: "참여", ADVISED_BY: "지도교수",
};

function nameOf(id) {
    return result.context?.entities.find(entity => entity.entity_id === id)?.label || "확인된 관계 대상";
}

function showEvidence(ids) {
    const cards = (result.context?.evidence || []).filter(item => ids.includes(item.evidence_id)).map(item => {
        const snapshot = result.exploration?.snapshots.find(record => record.snapshot_id === item.snapshot_id);
        const url = result.exploration?.sources.find(record => record.source_id === snapshot?.source_id)?.final_url;
        const card = element("section", undefined, "source-block");
        card.append(element("blockquote", item.quote));
        if (url && /^https:\/\//i.test(url)) {
            const link = element("a", url + " ↗");
            link.href = url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            card.append(link);
        }
        return card;
    });
    byId("dialogBody").replaceChildren(...(cards.length ? cards : [element("p", "열람할 원문 근거가 없습니다.")]));
    byId("sourceDialog").showModal();
}

function contentCard(title, description) {
    const card = element("article", undefined, "card");
    card.append(element("h2", title));
    if (description) card.append(element("p", description));
    return card;
}

const claimLabels = {
    name: "이름", role: "구성원 역할", university: "소속 대학", laboratory: "연구실 소속",
    email: "공개 이메일", advisor: "지도교수", lab_lead: "연구책임자",
    identity: "신원 정보", affiliation: "소속 정보", contact: "연락 정보", relationship: "관계 정보",
    activity: "활동", temporal: "이력", account: "공개 계정",
};

const researchLabels = {INTERESTED_IN: "개인 연구 관심사", RESEARCHES: "기관 연구 분야"};

function datedValue(value, temporal) {
    if (!temporal) return value;
    const {kind, start, end} = temporal;
    const date = kind === "period" ? start + " ~ " + (end || "") : start + (kind === "as_of" ? " 기준" : "");
    return value + " (" + date + ")";
}

function buildProfileItems(view, ownerId, institution = false) {
    const context = result.context;
    const items = new Map();
    const add = (label, value, record, research = false) => {
        const displayValue = datedValue(value, record.temporal);
        const key = JSON.stringify([label, displayValue, research]);
        if (!items.has(key)) items.set(key, {label, value: displayValue, evidenceIds: new Set(), researchEvidence: new Map()});
        const item = items.get(key);
        record.evidence_ids.forEach(id => item.evidenceIds.add(id));
        if (research) item.researchEvidence.set(JSON.stringify([...record.evidence_ids].sort()), record.evidence_ids);
    };
    for (const claim of context?.claims || []) {
        if (claim.owner_id !== ownerId || !view?.claim_ids.includes(claim.claim_id)) continue;
        const {kind, type, subtype, label, value} = claim.content;
        let title = claimLabels[subtype || type] || "공개 정보";
        if (kind === "extension") title = label;
        else if (type === "interest") title = researchLabels[institution ? "RESEARCHES" : "INTERESTED_IN"];
        else if (institution && subtype === "laboratory") title = "연구실 명칭";
        add(title, value, claim, kind === "taxonomy" && type === "interest");
    }
    const labels = {
        MEMBER_OF: "연구실 소속", PART_OF: "소속 대학", LED_BY: "연구책임자",
        PARTICIPATED_IN: "확인된 활동", ADVISED_BY: "지도교수", ...researchLabels,
    };
    for (const relation of context?.relations || []) {
        if (relation.from_id !== ownerId || !view?.relation_ids.includes(relation.relation_id)) continue;
        const target = context.entities.find(entity => entity.entity_id === relation.to_id);
        if (target) add(labels[relation.kind] || relation.kind, target.label, relation, Boolean(researchLabels[relation.kind]));
    }
    return [...items.values()];
}

function renderUserProfile() {
    const card = element("section", undefined, "profile-card");
    const header = element("div", undefined, "profile-header");
    header.append(element("h2", "검증된 공개 프로필"));
    card.append(header);
    const {membership} = result.context || {};
    const {personal_profile, organization_context} = result.analysis || {};
    const organizationItems = buildProfileItems(organization_context, membership?.laboratory_id, true);
    const labEntity = result.context?.entities.find(entity => entity.entity_id === membership?.laboratory_id);
    const memberRelation = result.context?.relations.find(relation => relation.kind === "MEMBER_OF"
        && relation.from_id === membership?.subject_id && relation.to_id === labEntity?.entity_id
        && personal_profile?.relation_ids.includes(relation.relation_id));
    if (memberRelation && !organizationItems.some(item => item.label === "연구실 명칭")) {
        organizationItems.unshift({label: "연구실 명칭", value: labEntity.label, evidenceIds: memberRelation.evidence_ids});
    }
    const groups = [
        ["개인 정보", buildProfileItems(personal_profile, membership?.subject_id)],
        ["기관 정보", organizationItems],
    ];
    const approvedHomepage = result.approval?.main_url;
    for (const [title, items] of groups) {
        const group = element("section", undefined, "profile-group");
        group.append(element("h3", title));
        const grid = element("div", undefined, "profile-grid");
        const researchCards = new Map();
        for (const {label, value, evidenceIds, researchEvidence} of items) {
            if (researchEvidence?.size) {
                if (!researchCards.has(label)) {
                    const item = element("div", undefined, "profile-item");
                    const list = element("ul", undefined, "profile-research-list");
                    item.append(element("div", label, "profile-item-label"), list);
                    researchCards.set(label, {item, list});
                }
                const row = element("li", value);
                [...researchEvidence.values()].forEach((ids, index) => {
                    const suffix = researchEvidence.size > 1 ? " " + (index + 1) : "";
                    row.append(button("원문 근거 보기" + suffix, () => showEvidence(ids), "textbtn"));
                });
                researchCards.get(label).list.append(row);
                continue;
            }
            const item = element("div", undefined, "profile-item");
            item.append(element("div", label, "profile-item-label"), element("div", value, "profile-item-value"),
                button("원문 근거 보기", () => showEvidence([...evidenceIds]), "textbtn"));
            grid.append(item);
        }
        if (title === "기관 정보" && approvedHomepage && /^https:\/\//i.test(approvedHomepage)) {
            const item = element("div", undefined, "profile-item");
            const link = element("a", approvedHomepage + " ↗");
            link.href = approvedHomepage;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            const source = element("div", undefined, "profile-source");
            source.append(link);
            item.append(element("div", "연구실 홈페이지 (승인된 사이트)", "profile-item-label"), source);
            grid.append(item);
        }
        for (const {item} of researchCards.values()) grid.append(item);
        group.append(grid.children.length ? grid : element("p", "확인된 항목이 없습니다."));
        card.append(group);
    }
    return card;
}

const personIcon = "M0 -21a9 9 0 1 0 0 18a9 9 0 1 0 0 -18 M-17 18a17 17 0 0 1 34 0Z";
const graphStyles = {
    subject: ["구성원", "#1764ae", "#d8ecfb", personIcon],
    laboratory: ["연구실", "#087860", "#dcf6ef", "M-21 -6L0 -23L21 -6H16V17H5V3H-5V17H-16V-6Z"],
    university: ["대학", "#356b50", "#e0f1e8", "M-21 -7L0 -22L21 -7Z M-17 -3H-11V12H-17Z M-3 -3H3V12H-3Z M11 -3H17V12H11Z M-22 15H22V20H-22Z"],
    lead: ["연구책임자", "#4f5e9c", "#e5e7f8", personIcon],
    person: ["인물", "#4f5e9c", "#e5e7f8", personIcon],
    research_topic: ["연구 주제", "#147387", "#e0f3f8", "M-19 -15H-6Q-2 -15 0 -11Q2 -15 6 -15H19V15H6Q2 15 0 19Q-2 15 -6 15H-19Z M-2 -10V12H2V-10Z"],
    activity: ["활동", "#925b26", "#fff0df", "M-17 -14H17V18H-17Z M-12 -4V13H12V-4Z M-11 -19H-7V-12H-11Z M7 -19H11V-12H7Z"],
};

function buildGraphMeta() {
    const graph = result.analysis?.relationship_graph;
    const context = result.context;
    const entities = new Map((context?.entities || []).map(entity => [entity.entity_id, entity]));
    const relations = new Map((context?.relations || []).map(relation => [relation.relation_id, relation]));
    const nodes = new Map((graph?.nodes || []).filter(node => entities.has(node.entity_id))
        .map(node => [node.entity_id, {...entities.get(node.entity_id)}]));
    const edges = [];
    const links = [];
    const researchGroups = new Map();
    const individualIds = new Set();
    for (const edge of graph?.edges || []) {
        const relation = relations.get(edge.relation_id);
        const from = nodes.get(edge.from_id);
        const to = nodes.get(edge.to_id);
        if (relation?.kind !== edge.kind || relation.from_id !== edge.from_id || relation.to_id !== edge.to_id
            || !from || !to) continue;
        edges.push(relation);
        individualIds.add(edge.from_id);
        const title = to.kind === "research_topic" && researchLabels[edge.kind];
        if (title) {
            const key = JSON.stringify([edge.from_id, edge.kind]);
            if (!researchGroups.has(key)) {
                const group = {owner: from, title, topics: new Set(), relations: [], kind: to.kind};
                researchGroups.set(key, group);
                links.push({from, to: group, kind: edge.kind, relations: group.relations});
            }
            const group = researchGroups.get(key);
            group.topics.add(edge.to_id);
            group.relations.push(relation);
        } else {
            individualIds.add(edge.to_id);
            links.push({from, to, kind: edge.kind, relations: [relation]});
        }
    }

    const leads = new Set(edges.filter(edge => edge.kind === "LED_BY").map(edge => edge.to_id));
    const advisors = new Set(edges.filter(edge => edge.kind === "ADVISED_BY").map(edge => edge.to_id));
    const visibleNodes = [...individualIds].map(id => nodes.get(id));
    const columnCount = new Map();
    const lanes = new Map();
    for (const node of visibleNodes) {
        const id = node.entity_id;
        node.style = graphStyles[leads.has(id) ? "lead" : node.kind];
        if (!leads.has(id) && advisors.has(id)) node.style = ["지도교수", ...node.style.slice(1)];
        const column = {subject: 120, laboratory: 380}[node.kind] || 830;
        const row = columnCount.get(column) || 0;
        const incoming = links.filter(link => link.to === node);
        node.x = column;
        node.y = 72 + row;
        if (column === 830) {
            // Give each incoming label its own lane, including shared PI/advisor targets.
            node.y += Math.max(0, incoming.length - 1) * 16;
            incoming.forEach((link, index) => lanes.set(link, 72 + row + index * 32));
        }
        const gap = column === 830 ? Math.max(116, incoming.length * 32 + 12) : 270;
        columnCount.set(column, row + gap);
    }
    for (const group of researchGroups.values()) {
        group.x = group.owner.x;
        group.y = group.owner.y + 164;
        group.style = [group.title, ...graphStyles.research_topic.slice(1)];
        group.label = group.topics.size + "개";
        visibleNodes.push(group);
    }
    const height = Math.max(0, ...visibleNodes.map(node => node.y)) + 86;
    return {nodes, visibleNodes, edges, links, lanes, height};
}

function svgElement(tag, attrs, content) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (content !== undefined) node.textContent = content;
    return node;
}

function renderRelationshipGraph() {
    const card = element("section", undefined, "graph-card");
    card.append(element("h2", "관계 그래프"));
    const {nodes, visibleNodes, edges, links, lanes, height} = buildGraphMeta();
    if (!visibleNodes.length) {
        card.append(element("p", "표시할 검증된 관계가 없습니다."));
        return card;
    }
    card.append(element("p", "노드나 화살표의 관계 라벨을 선택하면 상세 정보와 근거를 볼 수 있습니다."));
    const wrap = element("div", undefined, "graph-svg-wrap");
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", "스크롤할 수 있는 관계 그래프");
    const svg = svgElement("svg", {class: "graph-svg", viewBox: "0 0 960 " + height, role: "group", "aria-label": "검증된 관계"});
    wrap.append(svg);
    const inspector = element("div", undefined, "graph-inspector graph-inspector-body");
    const description = element("p", "노드 또는 관계를 선택하세요.");
    description.setAttribute("aria-live", "polite");
    const details = element("div");
    inspector.append(description, details);
    card.append(wrap, inspector);

    const defs = svgElement("defs", {});
    const arrow = svgElement("marker", {id: "verified-arrow", markerWidth: 9, markerHeight: 8, refX: 8, refY: 4, orient: "auto"});
    arrow.append(svgElement("path", {d: "M0 0L8 4L0 8Z", fill: "#1e6ab3"}));
    defs.append(arrow);
    svg.append(defs);

    const formatRelation = edge => nodes.get(edge.from_id).label + " → " + nodes.get(edge.to_id).label
        + " · " + (relationLabels[edge.kind] || edge.kind);
    const formatGroup = node => node.owner.label + " · " + node.title + " (" + node.label + ")";
    const evidenceButton = edge => button("원문 근거 보기", () => showEvidence(edge.evidence_ids), "textbtn");
    function relationList(relations) {
        const list = element("ul");
        for (const relation of relations) {
            const row = element("li", datedValue(formatRelation(relation), relation.temporal) + " ");
            row.append(evidenceButton(relation));
            list.append(row);
        }
        return list;
    }
    let selected;
    function select(group, title, ...content) {
        selected?.classList.remove("selected");
        selected?.setAttribute("aria-pressed", "false");
        selected = group;
        group.classList.add("selected");
        group.setAttribute("aria-pressed", "true");
        description.textContent = title;
        details.replaceChildren(...content);
    }
    function bind(group, label, activate) {
        group.setAttribute("role", "button");
        group.setAttribute("tabindex", "0");
        group.setAttribute("aria-label", label);
        group.setAttribute("aria-pressed", "false");
        group.addEventListener("click", activate);
        group.addEventListener("keydown", event => {
            if (event.key !== "Enter" && event.key !== " ") return;
            event.preventDefault();
            activate();
        });
        group.append(svgElement("title", {}, label));
    }
    const edgeLabels = [];
    for (const link of links) {
        const {from, to, kind, relations} = link;
        const relation = relations[0];
        const lane = lanes.get(link);
        const x = lane === undefined ? (from.x + to.x) / 2 : 620;
        const y = to.owner ? from.y + 99 : lane ?? (from.y + to.y) / 2;
        const start = from.x + 38;
        const end = to.x - 42;
        let d;
        if (to.owner) {
            d = "M" + x + " " + (from.y + 75) + " V" + (to.y - 42);
        } else if (lane !== undefined) {
            // Subject links pass above the laboratory column before entering the target lanes.
            const entry = from.kind === "subject"
                ? " C230 " + from.y + " 230 16 300 16 H470 C520 16 520 " + y + " 550 " + y
                : " C470 " + from.y + " 500 " + y + " 550 " + y;
            d = "M" + start + " " + from.y + entry + " H690 C730 " + y + " 750 " + to.y + " " + end + " " + to.y;
        } else {
            d = "M" + start + " " + from.y + " C" + x + " " + from.y + " " + x + " " + to.y + " " + end + " " + to.y;
        }
        const group = svgElement("g", {class: "graph-edge", transform: "translate(" + x + " " + y + ")"});
        group.append(svgElement("rect", {class: "graph-edge-label", x: -54, y: -13, width: 108, height: 26, rx: 9, fill: "#e5f0fb", stroke: "#9cbdda"}));
        group.append(svgElement("text", {y: 4, "text-anchor": "middle", fill: "#163b5c", "font-size": 12}, relationLabels[kind] || kind));
        const title = to.owner ? formatGroup(to) : datedValue(formatRelation(relation), relation.temporal);
        const activate = () => select(group, title, to.owner ? relationList(relations) : evidenceButton(relation));
        bind(group, title, activate);
        const line = svgElement("path", {d, fill: "none", stroke: "#1e6ab3", "stroke-width": 2, "marker-end": "url(#verified-arrow)"});
        const hit = svgElement("path", {d, class: "graph-edge", fill: "none", stroke: "transparent", "stroke-width": 12, "aria-hidden": "true"});
        hit.addEventListener("click", activate);
        svg.append(line, hit);
        edgeLabels.push(group);
    }
    svg.append(...edgeLabels);
    for (const node of visibleNodes) {
        const [type, color, background, icon] = node.style;
        const group = svgElement("g", {class: "graph-node", transform: "translate(" + node.x + " " + node.y + ")"});
        group.append(svgElement("circle", {class: "node-ring", r: 40, fill: background, stroke: color, "stroke-width": 2}));
        group.append(svgElement("path", {d: icon, fill: color, "fill-rule": "evenodd"}));
        group.append(svgElement("rect", {x: -60, y: 28, width: 120, height: 23, rx: 11, fill: color}));
        group.append(svgElement("text", {y: 44, fill: "#fff", "text-anchor": "middle", "font-size": 12}, type));
        const label = svgElement("text", {y: 69, fill: "#163847", "text-anchor": "middle", "font-size": 13});
        const chars = [...node.label];
        label.textContent = chars.length > 18 ? chars.slice(0, 12).join("") + "…" + chars.slice(-5).join("") : node.label;
        group.append(label);
        const title = node.owner ? formatGroup(node) : type + " · " + node.label;
        const related = node.relations || edges.filter(edge => edge.from_id === node.entity_id || edge.to_id === node.entity_id);
        bind(group, title, () => select(group, title, relationList(related)));
        svg.append(group);
    }
    return card;
}

function renderRecommendation(item) {
    if (item.audience === "general" && item.recommendation_id === "rec_general"
        && item.title === "Maintain general security awareness"
        && item.description === "Keep software updated, review privacy settings regularly, and report suspicious communications through official channels.") {
        return contentCard("기본적인 보안 수칙 준수",
            "소프트웨어를 최신 상태로 유지하고, 개인정보 공개 설정을 정기적으로 점검하세요. "
            + "의심스러운 연락을 받은 경우 공식적인 채널을 통해 신고하세요.");
    }
    return contentCard(item.title, item.description);
}

function renderTab(tab) {
    tabs.forEach(node => node.setAttribute("aria-selected", String(node.dataset.tab === tab)));
    const panel = byId("resultPanel");
    panel.setAttribute("aria-labelledby", "tab-" + tab);
    const context = result.context;
    let cards;
    if (tab === "profile") {
        cards = [renderUserProfile()];
    } else if (tab === "graph") {
        cards = [renderRelationshipGraph()];
    } else if (tab === "claims") {
        cards = (context?.claims || []).map(claim => {
            const card = contentCard(claim.content.value, nameOf(claim.owner_id));
            card.classList.add("claim-card");
            card.append(button("원문 근거 보기", () => showEvidence(claim.evidence_ids), "claim-evidence"));
            return card;
        });
        if (cards.length) {
            const grid = element("div", undefined, "claim-grid");
            grid.append(...cards);
            cards = [grid];
        }
    } else if (tab === "risk") {
        cards = (result.analysis?.security_risk_awareness || []).map(item => {
            const card = contentCard(item.title, item.explanation);
            const checks = element("ul");
            checks.append(...item.safety_checks.map(check => element("li", check)));
            card.append(checks);
            return card;
        });
    } else {
        cards = (result.analysis?.security_recommendations || []).map(renderRecommendation);
    }
    panel.replaceChildren(...(cards.length ? cards : [contentCard("표시할 검증 결과가 없습니다.")]));
}

function showResult(data) {
    result = data;
    byId("subjectLabel").textContent = "분석 입력 · " + data.subject.name + " · " + data.subject.organization;
    const counts = [
        ["확인된 공개 정보", data.context?.claims.length],
        ["원문 근거", data.context?.evidence.length],
        ["확인된 관계", data.analysis?.relationship_graph.edges.length],
    ];
    byId("stats").replaceChildren(...counts.map(([label, count]) => {
        const card = element("div", undefined, "card stat");
        card.append(element("span", label), element("strong", count ?? "—"));
        return card;
    }));
    const status = {
        success: "승인된 범위에서 분석을 완료했습니다.",
        partial_success: "일부 단계의 결과만 확인했습니다.",
        limited: "확인된 근거가 제한적입니다.",
        failed: "분석을 완료하지 못했습니다.",
    };
    const membership = data.context?.membership.status;
    byId("resultNotice").textContent = (data.approval?.origin === "direct_url" ? "승인 URL 직접 분석 · " : "검색 후보 분석 · ") + status[data.status]
        + (membership && membership !== "verified" ? " 이메일 인증은 완료됐지만 공개 프로필 귀속 근거가 부족해 개인 분석을 보류했습니다." : "");
    renderTab("profile");
    page("result");
}

tabs.forEach(tab => tab.addEventListener("click", () => renderTab(tab.dataset.tab)));
byId("closeDialog").addEventListener("click", () => byId("sourceDialog").close());
document.querySelectorAll("[data-go]").forEach(node => node.addEventListener("click", () => {
    if (!busy && (!session || session.phase === "completed")) page(node.dataset.go);
}));
api("/api/v03/config").then(config => {
    settings = config;
    refreshOtp();
    if (!settings.ready) {
        byId("formNotice").textContent = "이메일 인증이 설정되지 않았습니다. 운영자에게 문의해 주세요.";
    } else if (!(settings.profiling_llm_available && settings.analysis_llm_available)) {
        byId("formNotice").textContent = "서버 설정이 없는 개인화 단계는 규칙 기반으로 실행합니다.";
    }
}).catch(() => {
    byId("formNotice").textContent = "분석 서버에 연결할 수 없습니다.";
});
