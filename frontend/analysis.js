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
        throw new Error(data?.detail?.message || "서버 응답을 읽을 수 없습니다.");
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
        submit.disabled = !settings?.ready;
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
    progress("탐색 범위를 확인해 주세요", "승인한 사이트와 해당 호스트의 robots.txt를 방문합니다.", false);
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
    progress("구성원 확인이 필요합니다", "아래 후보와 원문 근거를 확인한 뒤 선택해 주세요.", false);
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

form.addEventListener("submit", event => {
    event.preventDefault();
    if (!settings?.ready || busy) return;
    const subject = Object.fromEntries(["name", "organization", "email"].map(key => [key, byId(key).value.trim()]));
    if (Object.values(subject).some(value => !value)) {
        byId("formError").textContent = "이름·대학교·이메일을 모두 입력해 주세요.";
        return;
    }
    const search_approved = settings.mode === "normal" && settings.search_available
        && window.confirm("연구실 검색을 위해 이름과 학교를 외부 검색 서비스에 전송할까요? 취소하면 직접 URL 승인으로 진행합니다.");
    session = null;
    byId("formError").textContent = "";
    run(async () => {
        const searching = settings.mode === "demo" || search_approved;
        progress(searching ? "연구실 검색 중" : "분석 준비 중",
            searching ? "검색 결과에서 허용된 연구실을 확인하고 있습니다." : "승인 가능한 사이트를 확인하고 있습니다.");
        const body = settings.mode === "normal" ? {subject, search_approved} : {subject};
        await drive(await api(sessions, body));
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
    const cards = result.context.evidence.filter(item => ids.includes(item.evidence_id)).map(item => {
        const snapshot = result.exploration?.snapshots.find(record => record.snapshot_id === item.snapshot_id);
        const url = result.exploration?.sources.find(record => record.source_id === snapshot?.source_id)?.final_url;
        const card = element("section", undefined, "source-block");
        card.append(element("blockquote", item.quote));
        if (url && /^https:\/\//i.test(url)) {
            const link = element("a", "공개 출처 열기 ↗");
            link.href = url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            card.append(link);
        }
        return card;
    });
    byId("dialogBody").replaceChildren(...cards);
    byId("sourceDialog").showModal();
}

function contentCard(title, description) {
    const card = element("article", undefined, "card");
    card.append(element("h2", title));
    if (description) card.append(element("p", description));
    return card;
}

function renderTab(tab) {
    tabs.forEach(node => node.setAttribute("aria-selected", String(node.dataset.tab === tab)));
    const panel = byId("resultPanel");
    panel.setAttribute("aria-labelledby", "tab-" + tab);
    const context = result.context;
    let cards;
    if (tab === "graph") {
        cards = (result.analysis?.relationship_graph.edges || []).map(edge => {
            const row = element("div", undefined, "card relationship-edge");
            const relation = context.relations.find(item => item.relation_id === edge.relation_id);
            row.append(element("span", nameOf(edge.from_id), "chip"),
                button((relationLabels[edge.kind] || edge.kind) + " →", () => showEvidence(relation.evidence_ids)),
                element("span", nameOf(edge.to_id), "chip"));
            return row;
        });
    } else if (tab === "claims") {
        cards = (context?.claims || []).map(claim => {
            const card = contentCard(claim.content.value, nameOf(claim.owner_id));
            card.append(button("원문 근거 보기", () => showEvidence(claim.evidence_ids), "textbtn"));
            return card;
        });
    } else if (tab === "risk") {
        cards = (result.analysis?.security_risk_awareness || []).map(item => {
            const card = contentCard(item.title, item.explanation);
            const checks = element("ul");
            checks.append(...item.safety_checks.map(check => element("li", check)));
            card.append(checks);
            return card;
        });
    } else {
        cards = (result.analysis?.security_recommendations || []).map(item => contentCard(item.title, item.description));
    }
    panel.replaceChildren(...(cards.length ? cards : [contentCard("표시할 검증 결과가 없습니다.")]));
}

function showResult(data) {
    result = data;
    byId("subjectLabel").textContent = data.subject.name + " · " + data.subject.organization;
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
    byId("resultNotice").textContent = status[data.status]
        + (membership && membership !== "verified" ? " 개인 귀속은 확정되지 않았습니다." : "");
    renderTab("graph");
    page("result");
}

tabs.forEach(tab => tab.addEventListener("click", () => renderTab(tab.dataset.tab)));
byId("closeDialog").addEventListener("click", () => byId("sourceDialog").close());
document.querySelectorAll("[data-go]").forEach(node => node.addEventListener("click", () => {
    if (!busy && (!session || session.phase === "completed")) page(node.dataset.go);
}));
api("/api/v03/config").then(config => {
    settings = config;
    submit.disabled = !settings.ready;
    if (settings.mode === "normal") {
        byId("consentRow").classList.remove("hidden");
        byId("subjectConsent").required = true;
    }
    if (!settings.ready) {
        byId("formNotice").textContent = settings.mode === "demo"
            ? "검색 서비스가 설정되지 않았습니다. 운영자에게 문의해 주세요."
            : "분석 가능한 대상이 설정되지 않았습니다. 운영자에게 문의해 주세요.";
    } else if (settings.mode === "demo" && !(settings.profiling_llm_available && settings.analysis_llm_available)) {
        byId("formNotice").textContent = "서버 설정이 없는 개인화 단계는 규칙 기반으로 실행합니다.";
    }
}).catch(() => {
    byId("formNotice").textContent = "분석 서버에 연결할 수 없습니다.";
});
