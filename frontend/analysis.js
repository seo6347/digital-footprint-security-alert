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
let moduleCOutcome;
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

// Running views expose no module boundaries. Only the terminal result has stages.
let searchRoute = "";
const steps = [...document.querySelectorAll(".progress-list li")];
const heading = byId("analysisProgress").querySelector("h1");
const detail = byId("analysisProgress").querySelector(".sub");
const runningTitle = heading.textContent;
const runningDetail = detail.textContent;

function setStep(index, status, note) {
    const labels = {
        waiting: "", success: "완료", current: "진행 중", partial_success: "일부 완료", failed: "실패",
        skipped: "미실행", not_started: "미실행", limited: "제한", not_run: "검색 미사용",
    };
    const step = steps[index];
    step.className = status === "success" ? "done" : status === "current" ? "current"
        : status === "waiting" ? "" : "limited";
    step.querySelector("span").textContent = note ?? labels[status] ?? "확인 불가";
}

function showAnalysis(state, searching = false) {
    const found = searchRoute === "search_candidate";
    byId("sessionPrompt").classList.add("hidden");
    byId("analysisProgress").classList.remove("hidden", "finished");
    byId("analysisState").textContent = state;
    heading.textContent = runningTitle;
    detail.textContent = runningDetail;
    if (!session) steps.forEach((_, index) => setStep(index, "waiting"));
    if (searching) setStep(0, "current");
    else if (found) setStep(0, "success");
    else if (searchRoute === "direct_url") setStep(0, "not_run", "직접 확인");
    else if (!settings.search_available) setStep(0, "not_run");
    if (searchRoute && !searching) setStep(1, "current");
    actions.replaceChildren();
    page("loading");
}

async function finishAnalysis(data) {
    const {stages = {}, context, analysis} = data;
    const verified = context?.membership.status === "verified";
    const recommendations = analysis?.security_recommendations || [];
    // Rule recommendations also use the personalized audience for evidence links.
    const hasGuide = verified && recommendations.some(item => item.audience === "personalized");
    const generalOnly = recommendations.length > 0 && recommendations.every(item => item.audience === "general");
    const outcome = session?.module_c_outcome;
    const guideNote = generalOnly ? "기본 수칙만 제공" : outcome !== "applied" && usesRuleGuide(analysis)
        ? "기본 수칙 적용" : undefined;
    const guideStatus = (!hasGuide || personalizationFailed(outcome)) && ["success", "partial_success"].includes(stages.analysis)
        ? "limited" : stages.analysis;
    const outcomes = [
        data.discoverability?.status,
        stages.exploration === "success" && !verified ? "limited" : stages.exploration,
        stages.profiling,
        stages.analysis,
        guideStatus,
    ];
    const direct = data.approval?.origin === "direct_url";
    const complete = data.status === "success" && outcomes.slice(1).every(status => status === "success")
        && (direct || !["failed", "partial_success"].includes(outcomes[0]));
    const failed = data.status === "failed";

    showAnalysis("분석 결과 확인 중");
    if (direct) setStep(0, "not_run", "직접 확인");
    else setStep(0, outcomes[0]);
    for (let i = 1; i < steps.length; i++) {
        if (outcomes[i] === "success") {
            setStep(i, "current");
            await new Promise(resolve => setTimeout(resolve, 240));
        }
        setStep(i, outcomes[i], i === 4 ? guideNote : undefined);
    }
    byId("analysisProgress").classList.add("finished");
    byId("analysisState").textContent = complete ? "분석 완료" : failed ? "분석 실패" : "분석 제한";
    heading.textContent = complete ? "분석이 완료되었습니다!" : failed ? "분석을 완료하지 못했습니다."
        : "일부 분석에 제한이 있었습니다.";
    detail.textContent = complete ? "확인된 공개 정보와 보안 가이드를 준비했습니다."
        : failed ? "결과 화면에서 분석 상태를 확인해 주세요." : "확인할 수 있었던 정보와 분석 제한 사항을 보여 드립니다.";
    await new Promise(resolve => setTimeout(resolve, 500));
    showResult(data, outcome);
}

function progress(title, detail) {
    byId("analysisProgress").classList.toggle("hidden", true);
    byId("sessionPrompt").classList.toggle("hidden", false);
    page("loading");
    byId("progressTitle").textContent = title;
    byId("progressDetail").textContent = detail;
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
        const messages = {
            otp_invalid: "인증번호가 일치하지 않습니다. 다시 확인해 주세요.",
            otp_expired: "인증 시간이 지났거나 입력 정보가 변경되었습니다. 새 인증번호를 받아 주세요.",
            mail_limit: "잠시 후 인증번호를 다시 요청해 주세요.",
            delivery_failed: "인증 메일을 보내지 못했습니다. 잠시 후 다시 시도해 주세요.",
            dfsa_rate_limited: "서비스 이용 요청이 많습니다. 잠시 후 다시 시도해 주세요.",
            invalid_owner: "처음 인증한 브라우저에서 다시 시도해 주세요.",
            invalid_subject: "이름과 학교명을 확인해 주세요. 이메일 주소는 이메일 입력란에만 적어 주세요.",
            invalid_organization: "학교 검색 설정을 확인할 수 없습니다. 운영자에게 문의해 주세요.",
            invalid_approval: "목록에서 확인할 연구실을 선택해 주세요.",
            setup_failed: "분석을 시작하지 못했습니다. 잠시 후 다시 시도해 주세요.",
            invalid_confirmation: "선택한 프로필을 다시 확인해 주세요.",
            confirmation_mismatch: "현재 표시된 프로필과 선택한 정보가 다릅니다. 분석 상태를 다시 확인해 주세요.",
            session_not_found: "진행 중인 분석을 찾을 수 없습니다.",
            session_gone: "분석이 종료되었습니다. 입력 화면에서 다시 시작해 주세요.",
            session_conflict: "분석 상태가 변경되었습니다. 현재 상태를 다시 확인해 주세요.",
        };
        const error = new Error(messages[data?.detail?.code] || data?.detail?.message || "서버 응답을 읽을 수 없습니다.");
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
            progress("분석을 이어갈 수 없습니다", message);
            if (["session_gone", "session_not_found"].includes(error.code)) {
                actions.append(button("입력 화면으로", reset));
                return;
            }
            actions.append(button("분석 상태 다시 확인", () => run(async () => drive(await api(sessionUrl())))),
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

function cancelButton(label = "분석 취소") {
    return button(label, () => run(async () => {
        await postAction("/cancel");
        reset();
    }), "textbtn");
}

function laboratoryApproval() {
    const direct = session.direct_scopes.length > 0;
    const missing = ["demo_lab_not_found", "demo_lab_scope_mismatch"].includes(session.diagnostic.code);
    const reason = missing ? "검색 결과에서 지원 대상 연구실을 찾지 못했습니다." : session.diagnostic.message;
    progress(direct ? "연구실 홈페이지에서 직접 확인할까요?" : "연구실 선택",
        direct ? reason + " 등록된 연구실 홈페이지에서 공개 정보를 직접 확인할 수 있습니다."
            : "검색 결과에서 본인의 연구실을 선택해 주세요.");
    const approvals = [
        ...session.candidates,
        ...session.direct_scopes.map(scope_url => ({origin: "direct_url", scope_url})),
    ];
    for (const approval of approvals) {
        const site = element("section", undefined, "lab-choice");
        const url = new URL(approval.scope_url);
        const name = url.origin === "https://adsl.ssu.ac.kr" ? "Advanced Data Science Lab (ADSL)" : url.hostname;
        site.append(element("h2", name), element("p", approval.scope_url));
        site.append(button(direct ? "연구실 정보 확인하기" : "이 연구실 선택하기", () => run(async () => {
            searchRoute = direct ? "direct_url" : "";
            showAnalysis("연구실 선택 확인 중");
            // Select the site only. The server retains the consent bound to this session.
            const approved = await postAction("/approve", {approval});
            searchRoute = approval.origin;
            await drive(approved);
        })));
        actions.append(site);
    }
    actions.append(element("p", "선택한 사이트의 수집 허용 기준을 확인한 뒤 공개 정보를 살펴봅니다.", "member-note"));
    actions.append(cancelButton());
}

const memberRoles = new Map([
    ["student", "학생"], ["undergraduate student", "학부생"], ["graduate student", "대학원생"],
    ["master's student", "석사과정"], ["phd student", "박사과정"], ["doctoral student", "박사과정"],
    ["research assistant", "연구 보조원"], ["research intern", "연구 인턴"], ["researcher", "연구원"],
    ["undergraduate researcher", "학부 연구생"], ["graduate researcher", "대학원 연구원"],
    ["postdoctoral researcher", "박사후 연구원"], ["postdoctoral fellow", "박사후 연구원"],
    ["professor", "교수"], ["assistant professor", "조교수"], ["associate professor", "부교수"],
    ["faculty", "교원"], ["staff", "직원"], ["member", "구성원"], ["lab member", "연구실 구성원"],
    ["current member", "현재 구성원"], ["masters student", "석사과정"], ["master student", "석사과정"],
]);

function memberRoleText(value) {
    const key = value.toLowerCase().replaceAll(".", "").replace("’", "'").replace(/^postdoc /, "postdoctoral ");
    return memberRoles.get(key) || memberRoles.get(key.replace(/(student|researcher|professor|assistant|intern|fellow)s$/, "$1"))
        || (/^(학부생|대학원생|박사과정|석사과정|연구원|교수)$/.test(value) ? value : "");
}

function candidateSummary(label, records) {
    // The offer appends a role or roster heading to the submitted name.
    const submitted = byId("name").value.trim();
    const hasSuffix = submitted && label.startsWith(submitted + " (") && label.endsWith(")");
    const name = hasSuffix ? submitted : label;
    const suffix = hasSuffix ? label.slice(name.length + 2, -1).trim() : "";
    const role = memberRoleText(suffix);
    const summary = element("div", undefined, "member-summary");
    summary.append(element("h2", name));
    // Only display an alternate spelling explicitly paired with this name.
    const aliases = new Set();
    for (const record of records) {
        const pair = record.quote.trim().match(/^([^()（）]+?)\s*[(（]([^()（）]+)[)）]$/);
        if (!pair) continue;
        const [left, right] = pair.slice(1).map(part => part.trim());
        const other = left === name ? right : right === name ? left : "";
        if (/^[가-힣]{2,8}(?: [가-힣]{1,6})?$/.test(name)
            && /^[A-Za-z][A-Za-z.'’-]*(?:[ ,]+[A-Za-z][A-Za-z.'’-]*){1,4}$/.test(other)
            && other.toLowerCase() !== suffix.toLowerCase() && !memberRoleText(other)
            && !/\b(?:students?|members?|interns?|fellows?|assistants?|researchers?|lab|laboratory|university|team)\b/i.test(other)) {
            aliases.add(other);
        }
    }
    if (aliases.size === 1) summary.append(element("p", [...aliases][0], "member-alias"));
    if (role) summary.append(element("span", role, "member-role"));
    return summary;
}

function membershipConfirmation() {
    progress("이 정보가 본인과 일치하나요?", "입력하신 정보를 바탕으로 공개 프로필을 찾았습니다. 본인이 맞는지 확인해 주세요.");
    const offer = session.confirmation;
    function respond(action, candidate_id = null) {
        return run(async () => {
            if (action !== "defer") showAnalysis("프로필 선택 확인 중");
            const view = await api(sessionUrl("/confirmation"), {
                schema_version: "v0.3", request_id: session.request_id, revision: offer.revision, action, candidate_id,
            });
            if (action === "defer") {
                session = view;
                progress("프로필 확인을 보류했습니다", "분석이 종료되기 전까지 이 브라우저에서 이어서 확인할 수 있습니다.");
                actions.append(button("확인 이어가기", () => run(async () => drive(await api(sessionUrl())))),
                    cancelButton());
            } else {
                await drive(view);
            }
        });
    }
    for (const candidate of offer.candidates) {
        const card = element("article", undefined, "member-card");
        const records = offer.evidence.filter(item => candidate.evidence_ids.includes(item.evidence_id));
        card.append(candidateSummary(candidate.label, records));
        if (records.length) {
            const details = element("details", undefined, "member-evidence");
            details.append(element("summary", "원문 근거 보기"));
            for (const record of records) details.append(element("blockquote", record.quote));
            card.append(details);
        }
        const choices = element("div", undefined, "member-choices");
        choices.append(button("네, 본인이 맞습니다", () => respond("confirm", candidate.candidate_id)),
            button("아니요, 다른 사람입니다", () => respond("reject", candidate.candidate_id), "btn secondary"));
        card.append(choices);
        actions.append(card);
    }
    const footer = element("div", undefined, "member-footer");
    footer.append(button("확인 보류", () => respond("defer"), "textbtn"), cancelButton());
    actions.append(element("p", "정확한 분석을 위해 인증된 이메일과 공개 프로필의 일치 여부를 확인합니다.", "member-note"), footer);
}

async function drive(view) {
    session = view;
    if (session.phase === "running") {
        showAnalysis("분석 진행 중");
        while (session.phase === "running") {
            if (session.retry_after_seconds) {
                await new Promise(resolve => setTimeout(resolve, Math.ceil(session.retry_after_seconds * 1000)));
            }
            session = await postAction("/advance");
        }
    }
    if (session.phase === "awaiting_laboratory_approval") laboratoryApproval();
    else if (session.phase === "awaiting_member_confirmation") membershipConfirmation();
    else if (session.phase === "completed" && session.result?.subject && session.result.status) {
        await finishAnalysis(session.result);
    } else {
        const title = session.phase === "expired" ? "분석 시간이 만료되었습니다."
            : session.phase === "cancelled" ? "분석을 취소했습니다." : "분석 결과를 확인할 수 없습니다.";
        progress(title, "입력 화면에서 다시 시작해 주세요.");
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
    sendCode.textContent = (resendAt ? "인증번호 다시 받기" : "인증번호 받기") + (wait ? " (" + wait + "초)" : "");
    verifyCode.disabled = !ready || !left || !/^[0-9]{6}$/.test(otp.value);
    byId("codeRow").classList.toggle("hidden", !expires || verified);
    const timer = byId("otpTimer");
    const message = sending ? "처리 중…" : !expires ? "" : !left ? "인증 시간이 지났습니다. 새 인증번호를 받아 주세요."
        : (verified ? "이메일 인증이 완료되었습니다. 분석 시작까지 " : "입력하신 이메일로 인증번호를 보냈습니다. 남은 시간 ")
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
        searchRoute = "";
        showAnalysis(settings.search_available ? "공개 정보 검색 중" : "분석 준비 중", settings.search_available);
        let started;
        try {
            started = await api(sessions, body);
        } catch (error) {
            // The deployment middleware throttles before consuming the grant.
            if (error.code !== "dfsa_rate_limited") clearOtp();
            throw error;
        }
        clearOtp();
        if (started.phase === "running" && settings.search_available) searchRoute = "search_candidate";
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

function rosterRole({kind, label, value}) {
    if (kind !== "extension") return "";
    if (label === "Former roster role") {
        return /^(alumni|alumnae|졸업생)$/i.test(value) ? "졸업 구성원" : "이전 구성원";
    }
    if (label !== "Roster role") return "";
    if (/^(principal investigators?|p\.?i\.?s?|연구실 책임자|연구책임자)$/i.test(value)) return "연구책임자";
    if (/^co-principal investigators?$/i.test(value)) return "공동 연구책임자";
    if (/^undergraduate interns?$/i.test(value)) return "학부 인턴";
    const role = memberRoleText(value) || value;
    return /^(석사|박사) ?과정$/.test(role) ? role.replace(" ", "") + " 학생" : role;
}

function isLabName(content) {
    return content.kind === "taxonomy" && ["name", "laboratory"].includes(content.subtype);
}

function datedValue(value, temporal) {
    if (!temporal) return value;
    const {kind, start, end} = temporal;
    const date = kind === "period" ? start + " ~ " + (end || "") : start + (kind === "as_of" ? " 기준" : "");
    return value + " (" + date + ")";
}

function buildProfileItems(view, ownerId, institution = false) {
    const context = result.context;
    const items = new Map();
    const add = (label, value, record, grouped = false) => {
        const displayValue = datedValue(value, record.temporal);
        const key = JSON.stringify([label, displayValue, grouped]);
        if (!items.has(key)) items.set(key, {label, value: displayValue, evidenceIds: new Set(), sources: new Map()});
        const item = items.get(key);
        record.evidence_ids.forEach(id => item.evidenceIds.add(id));
        if (grouped) {
            // A roster row has one combined source list. Research keeps each citation group.
            if (label === "연구실 구성") item.sources.set("roster", [...item.evidenceIds]);
            else item.sources.set(JSON.stringify([...record.evidence_ids].sort()), record.evidence_ids);
        }
        return item;
    };
    const claims = (context?.claims || []).filter(claim =>
        claim.owner_id === ownerId && view?.claim_ids.includes(claim.claim_id));
    const hasRoster = institution && claims.some(claim => rosterRole(claim.content));
    // Only a lab_lead claim or LED_BY relation links a person to a roster role.
    const leadNames = new Set();
    const addLead = (name, record) => {
        leadNames.add(name);
        const item = add("연구실 구성", "연구책임자", record, true);
        item.value = "연구책임자 · " + [...leadNames].join(", ");
    };
    for (const claim of claims) {
        const {kind, type, subtype, label, value} = claim.content;
        const role = institution && rosterRole(claim.content);
        if (role) {
            add("연구실 구성", role, claim, true);
            continue;
        }
        if (hasRoster && subtype === "lab_lead" && !claim.temporal) {
            addLead(value, claim);
            continue;
        }
        let title = claimLabels[subtype || type] || "공개 정보";
        if (kind === "extension") title = label;
        else if (type === "interest") title = researchLabels[institution ? "RESEARCHES" : "INTERESTED_IN"];
        else if (institution && isLabName(claim.content)) title = "연구실 명칭";
        const display = !institution && subtype === "role" ? memberRoleText(value) || value : value;
        add(title, display, claim, kind === "taxonomy" && type === "interest");
    }
    const labels = {
        MEMBER_OF: "연구실 소속", PART_OF: "소속 대학", LED_BY: "연구책임자",
        PARTICIPATED_IN: "확인된 활동", ADVISED_BY: "지도교수", ...researchLabels,
    };
    for (const relation of context?.relations || []) {
        if (relation.from_id !== ownerId || !view?.relation_ids.includes(relation.relation_id)) continue;
        const target = context.entities.find(entity => entity.entity_id === relation.to_id);
        if (!target) continue;
        if (hasRoster && relation.kind === "LED_BY" && !relation.temporal) addLead(target.label, relation);
        else add(labels[relation.kind] || relation.kind, target.label, relation, Boolean(researchLabels[relation.kind]));
    }
    return [...items.values()];
}

function renderUserProfile() {
    const card = element("section", undefined, "profile-card");
    const header = element("div", undefined, "profile-header");
    header.append(element("h2", "공개 프로필"));
    card.append(header);
    const {membership} = result.context || {};
    const {personal_profile, organization_context} = result.analysis || {};
    const organizationItems = buildProfileItems(organization_context, membership?.laboratory_id, true);
    const labEntity = result.context?.entities.find(entity => entity.entity_id === membership?.laboratory_id);
    const memberRelation = result.context?.relations.find(relation => relation.kind === "MEMBER_OF"
        && relation.from_id === membership?.subject_id && relation.to_id === labEntity?.entity_id
        && personal_profile?.relation_ids.includes(relation.relation_id));
    if (memberRelation) {
        const names = organizationItems.filter(item => item.label === "연구실 명칭");
        const sameName = names.find(item => item.value === labEntity.label);
        if (sameName) memberRelation.evidence_ids.forEach(id => sameName.evidenceIds.add(id));
        else if (!names.length) {
            organizationItems.unshift({label: "연구실 명칭", value: labEntity.label, evidenceIds: memberRelation.evidence_ids});
        }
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
        const listCards = new Map();
        for (const {label, value, evidenceIds, sources} of items) {
            if (sources?.size) {
                if (!listCards.has(label)) {
                    const item = element("div", undefined, "profile-item");
                    const list = element("ul", undefined, "profile-research-list");
                    item.append(element("div", label, "profile-item-label"), list);
                    listCards.set(label, {item, list});
                }
                const row = element("li", value);
                [...sources.values()].forEach((ids, index) => {
                    const suffix = sources.size > 1 ? " " + (index + 1) : "";
                    row.append(button("원문 근거 보기" + suffix, () => showEvidence(ids), "textbtn"));
                });
                listCards.get(label).list.append(row);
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
        for (const {item} of listCards.values()) grid.append(item);
        group.append(grid.children.length ? grid : element("p", "확인 가능한 공개 정보가 충분하지 않습니다."));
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
    card.append(element("p", "그림이나 화살표 위의 글자를 선택하면 자세한 내용과 근거를 볼 수 있습니다."));
    const wrap = element("div", undefined, "graph-svg-wrap");
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", "스크롤할 수 있는 관계 그래프");
    const svg = svgElement("svg", {class: "graph-svg", viewBox: "0 0 960 " + height, role: "group", "aria-label": "검증된 관계"});
    wrap.append(svg);
    const inspector = element("div", undefined, "graph-inspector graph-inspector-body");
    const description = element("p", "확인할 항목이나 관계를 선택해 주세요.");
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

// Translate only fixed security copy. Source text and personalized content stay intact.
const ruleCopy = new Map([
    ["Identity impersonation risk", "이름과 역할을 이용한 사칭 가능성"],
    ["Public identity information may increase exposure to impersonation. Familiar names and roles do not establish authenticity.", "공개된 신원 정보가 사칭에 이용될 수 있습니다. 익숙한 이름과 직책만으로는 상대방의 신원을 확인하기 어렵습니다."],
    ["Verify identities independently.", "다른 경로로 상대방의 신원을 확인해 주세요."],
    ["Do not trust requests based only on names or roles.", "이름이나 직책만 보고 요청을 신뢰하지 마세요."],
    ["Public contact information risk", "연락처 공개 시 주의할 점"],
    ["Public contact information may increase exposure to unwanted or fraudulent communication.", "공개된 연락처로 원치 않는 연락이나 사기성 메시지를 받을 수 있습니다."],
    ["Review publicly available contact information.", "외부에 공개된 연락처를 점검해 주세요."],
    ["Report suspicious communication.", "의심스러운 연락은 신고해 주세요."],
    ["Organization impersonation risk", "소속 기관 사칭 가능성"],
    ["Publicly verified affiliation information may increase exposure to institutional impersonation.", "공개된 소속 정보가 기관을 사칭하는 데 이용될 수 있습니다."],
    ["Verify requests through official channels.", "공식 창구를 통해 요청을 확인해 주세요."],
    ["Check the authenticity of institutional messages.", "기관에서 보낸 메시지가 맞는지 확인해 주세요."],
    ["Trust relationship risk", "신뢰 관계를 이용한 접근 가능성"],
    ["Publicly documented personal relationships may increase exposure to trust-based social engineering.", "공개된 인적 관계가 신뢰를 얻어 상대를 속이는 데 이용될 수 있습니다."],
    ["Independently confirm unexpected requests.", "예상하지 못한 요청은 다른 경로로 확인해 주세요."],
    ["Do not rely solely on claimed relationships.", "상대가 언급한 관계만으로 신뢰하지 마세요."],
    ["Public interest information risk", "연구 관심사 공개 시 주의할 점"],
    ["Public research interests may increase exposure to personalized fraudulent communication.", "공개된 연구 관심사를 활용한 맞춤형 사기 메시지를 받을 수 있습니다."],
    ["Verify unfamiliar research-related communications.", "낯선 연구 관련 연락은 사실 여부를 확인해 주세요."],
    ["Avoid opening unverified links or attachments.", "확인되지 않은 링크나 첨부 파일은 열지 마세요."],
    ["Public activity information risk", "활동 내역 공개 시 주의할 점"],
    ["Public activity records may reveal more personal context than intended.", "공개된 활동 기록에서 의도한 것보다 더 많은 개인 정보가 드러날 수 있습니다."],
    ["Review publicly shared activity details.", "공개한 활동 내용을 점검해 주세요."],
    ["Verify unexpected activity-related communications.", "예상하지 못한 활동 관련 연락은 사실 여부를 확인해 주세요."],
    ["Online account exposure risk", "온라인 계정 정보 공개 시 주의할 점"],
    ["Public account information may increase exposure to account-related security threats.", "계정 정보가 공개되면 계정을 노린 보안 위협에 노출될 가능성이 커질 수 있습니다."],
    ["Enable multi-factor authentication.", "다중 인증을 설정해 주세요."],
    ["Access accounts through official websites.", "공식 웹사이트를 통해 계정에 접속해 주세요."],
    ["Public temporal information risk", "날짜와 기간 공개 시 주의할 점"],
    ["Publicly documented dates and periods may reveal personal history or activity patterns. Historical records do not establish current availability or schedules.", "공개된 날짜와 기간에서 개인 이력이나 활동 패턴을 짐작할 수 있습니다. 과거 기록만으로는 현재 일정이나 가능한 시간을 알 수 없습니다."],
    ["Review the visibility of dated personal records.", "날짜가 포함된 개인 기록의 공개 범위를 확인해 주세요."],
    ["Avoid unnecessary real-time information disclosure.", "실시간 정보는 필요한 만큼만 공개해 주세요."],
    ["Verify personal identity", "상대방의 신원 확인하기"],
    ["Independently verify unexpected requests. Do not rely solely on familiar names or publicly documented roles.", "예상하지 못한 요청은 다른 경로로 확인해 주세요. 익숙한 이름이나 공개된 직책만으로 상대를 신뢰하지 마세요."],
    ["Minimize public contact exposure", "연락처 공개 범위 줄이기"],
    ["Review publicly available contact information and remove unnecessary personal details. Use institutional contact channels when appropriate.", "공개된 연락처를 점검하고 불필요한 개인 정보는 삭제해 주세요. 상황에 따라 기관의 공식 연락처를 이용해 주세요."],
    ["Verify institutional requests", "기관의 요청 확인하기"],
    ["Confirm unexpected institutional requests through established official communication channels.", "예상하지 못한 기관의 요청은 기존에 알고 있던 공식 창구를 통해 확인해 주세요."],
    ["Verify trust-based requests", "신뢰 관계를 내세운 요청 확인하기"],
    ["Independently confirm unusual requests involving academic relationships before sharing information or taking action.", "학교나 연구 관계를 언급하며 평소와 다른 요청을 받았다면 정보를 공유하거나 행동하기 전에 다른 경로로 확인해 주세요."],
    ["Verify research-related communication", "연구 관련 연락 확인하기"],
    ["Check the legitimacy of unfamiliar links, attachments, and invitations even when they appear relevant to research interests.", "연구 관심사와 관련이 있어 보여도 낯선 링크, 첨부 파일, 초대는 신뢰할 수 있는지 확인해 주세요."],
    ["Review public activity information", "공개된 활동 내역 점검하기"],
    ["Regularly review publicly shared activity records and limit unnecessary disclosure.", "공개한 활동 기록을 주기적으로 점검하고 불필요한 내용은 공개 범위를 줄여 주세요."],
    ["Strengthen account security", "계정 보안 강화하기"],
    ["Enable multi-factor authentication, use unique passwords, and review account privacy and security settings.", "다중 인증을 설정하고 계정마다 다른 비밀번호를 사용하세요. 공개 범위와 보안 설정도 확인해 주세요."],
    ["Limit unnecessary temporal disclosure", "일정 공개 범위 줄이기"],
    ["Review publicly available dated records and limit unnecessary disclosure of current schedules or availability.", "날짜가 포함된 공개 기록을 점검하고 현재 일정이나 가능한 시간은 필요한 만큼만 공개해 주세요."],
    ["Combined Personal Information Exposure", "신원 정보와 연락처가 함께 공개된 경우"],
    ["The verified public context contains both identity and contact information. Review whether the combined disclosure is necessary for its intended purpose.", "공개 자료에서 신원 정보와 연락처가 함께 확인되었습니다. 두 정보를 함께 공개할 필요가 있는지 목적에 맞게 점검해 주세요."],
    ["Review the scope of publicly available personal information.", "개인 정보의 공개 범위를 확인해 주세요."],
    ["Remove unnecessary personal details where appropriate.", "불필요한 개인 정보는 상황에 따라 삭제해 주세요."],
    ["Communication Channel Verification", "연락 경로 확인하기"],
    ["Verified contact and affiliation information is present in the public context. Public contact details alone do not authenticate an incoming request.", "공개 자료에서 연락처와 소속이 확인되었습니다. 공개된 연락처만으로는 받은 요청이 진짜인지 판단하기 어렵습니다."],
    ["Verify unexpected requests through an independently trusted official channel.", "예상하지 못한 요청은 별도로 확인한 공식 창구를 통해 검증해 주세요."],
    ["Confirm sensitive requests before responding.", "민감한 요청은 답하기 전에 사실 여부를 확인해 주세요."],
    ["Relationship-based Request Verification", "아는 사람을 언급한 요청 확인하기"],
    ["The verified context contains advisor-related information. A reference to a known relationship does not establish the authenticity of a request or its sender.", "공개 자료에서 지도교수 관련 정보가 확인되었습니다. 아는 사람을 언급했다는 사실만으로는 요청이나 발신자의 신원을 확인하기 어렵습니다."],
    ["Independently verify requests referring to known professional relationships.", "업무상 아는 사람을 언급한 요청은 다른 경로로 확인해 주세요."],
    ["Do not treat familiarity as authentication.", "익숙하다는 이유만으로 상대방의 신원이 확인됐다고 판단하지 마세요."],
    ["Historical Activity Context", "과거 활동 기록의 의미"],
    ["The verified context contains historical activity records. These records do not establish current participation, availability, or an ongoing schedule.", "공개 자료에서 과거 활동 기록이 확인되었습니다. 이 기록만으로는 현재 참여 여부나 가능한 시간, 진행 중인 일정을 알 수 없습니다."],
    ["Distinguish historical records from current activities.", "과거 기록과 현재 활동을 구분해 주세요."],
    ["Review outdated public information where appropriate.", "필요하면 오래된 공개 정보를 점검해 주세요."],
    ["Future-dated Activity Disclosure", "예정된 활동 정보 공개"],
    ["The verified context contains future-dated activity information. The recorded dates do not guarantee that the activity will take place as described.", "공개 자료에서 앞으로의 활동 일정이 확인되었습니다. 기록된 날짜에 실제로 활동이 진행된다고 단정할 수는 없습니다."],
    ["Review whether future activity details need to remain public.", "예정된 활동 정보를 계속 공개할 필요가 있는지 점검해 주세요."],
    ["Confirm event information through official sources.", "공식 안내를 통해 행사 정보를 확인해 주세요."],
    ["Uncertain Temporal Context", "현재도 유효한지 알기 어려운 정보"],
    ["The verified context contains temporal information whose current validity cannot be determined from the available dates. An incomplete date or missing end date does not establish continuity.", "공개 자료에 적힌 날짜만으로는 현재도 유효한 정보인지 확인하기 어렵습니다. 날짜가 불완전하거나 종료일이 없더라도 활동이 계속된다고 단정할 수 없습니다."],
    ["Check whether the public information is still accurate.", "공개 정보가 지금도 정확한지 확인해 주세요."],
    ["Avoid treating incomplete dates as confirmed current information.", "불완전한 날짜만으로 현재 상황을 판단하지 마세요."],
    ["Public Account Privacy", "공개 계정의 개인 정보 보호"],
    ["The verified context includes public account information. Its presence does not establish account ownership beyond the verified claim or indicate compromise.", "공개 자료에서 계정 정보가 확인되었습니다. 이 사실만으로는 확인된 범위를 넘어 계정 소유자를 단정하거나 계정이 침해됐다고 판단할 수 없습니다."],
    ["Review public account visibility settings.", "계정의 공개 범위를 점검해 주세요."],
    ["Enable available account security controls.", "사용할 수 있는 계정 보안 기능을 켜 주세요."],
    ["Minimize Combined Personal Disclosure", "신원 정보와 연락처의 공개 범위 줄이기"],
    ["Review identity and contact information published across approved public sources. Retain only details necessary for legitimate professional communication and request removal of unnecessary information where appropriate.", "분석 대상 사이트에 공개된 신원 정보와 연락처를 점검해 주세요. 업무상 연락에 필요한 정보만 남기고 불필요한 정보는 필요에 따라 삭제를 요청해 주세요."],
    ["Verify Official Communication Channels", "공식 연락 경로 확인하기"],
    ["Independently verify unexpected requests using a previously trusted official channel. Do not rely solely on publicly listed contact details or claimed institutional affiliation to authenticate a sender.", "예상하지 못한 요청은 기존에 신뢰하던 공식 창구로 따로 확인해 주세요. 공개된 연락처나 상대방이 밝힌 소속만으로 발신자를 판단하지 마세요."],
    ["Verify Relationship-based Requests", "아는 사람을 내세운 요청 확인하기"],
    ["Confirm requests that refer to advisors or known professional relationships through an independently trusted communication channel before sharing sensitive information or performing requested actions.", "지도교수나 업무상 아는 사람을 언급한 요청은 민감한 정보를 공유하거나 행동하기 전에 별도로 신뢰할 수 있는 경로로 확인해 주세요."],
    ["Review Historical Activity Records", "과거 활동 내역 점검하기"],
    ["Clearly distinguish past activities from current roles and commitments. Review outdated public records and request correction or clarification when appropriate.", "과거 활동과 현재 역할 및 일정을 구분해 주세요. 오래된 공개 기록을 점검하고 필요하면 수정이나 추가 설명을 요청해 주세요."],
    ["Review Future Activity Disclosure", "예정된 활동의 공개 범위 점검하기"],
    ["Evaluate whether future-dated activity information needs to remain publicly accessible. Confirm event details through official sources and avoid unnecessary disclosure of additional personal details.", "앞으로의 일정을 계속 공개할 필요가 있는지 점검해 주세요. 행사 내용은 공식 안내로 확인하고 추가 개인 정보는 필요한 만큼만 공개해 주세요."],
    ["Clarify Uncertain Temporal Information", "불확실한 날짜 확인하기"],
    ["Review records with incomplete dates or unspecified end dates. Clarify their validity through authoritative sources rather than assuming that historical information remains current.", "날짜가 불완전하거나 종료일이 없는 기록을 점검해 주세요. 과거 정보가 지금도 유효한지는 공신력 있는 출처에서 확인해 주세요."],
    ["Strengthen Public Account Privacy", "공개 계정의 개인 정보 보호 강화하기"],
    ["Review public account visibility, profile information, and available security settings. Enable multi-factor authentication where supported and remove unnecessary public personal information.", "계정의 공개 범위와 프로필, 보안 설정을 확인해 주세요. 지원되는 경우 다중 인증을 설정하고 불필요하게 공개된 개인 정보는 삭제해 주세요."],
    ["Public identity information may enable impersonation.", "공개된 신원 정보가 사칭에 이용될 수 있습니다."],
    ["Public contact information may expose users to unwanted or fraudulent communication.", "공개된 연락처로 원치 않는 연락이나 사기성 메시지를 받을 수 있습니다."],
    ["Public affiliation information may enable institutional impersonation.", "공개된 소속 정보가 기관 사칭에 이용될 수 있습니다."],
    ["Public professional relationships may expose users to trust-based social engineering.", "공개된 업무 관계가 신뢰를 얻어 상대를 속이는 데 이용될 수 있습니다."],
    ["Public account information may increase exposure to account-related threats.", "공개된 계정 정보로 인해 계정을 노린 위협에 노출될 가능성이 커질 수 있습니다."],
    ["Published dates and periods may reveal personal history or activity patterns.", "공개된 날짜와 기간에서 개인 이력이나 활동 패턴을 짐작할 수 있습니다."],
    ["The verified context contains both identity and contact information.", "신원 정보와 연락처가 함께 확인되었습니다."],
    ["Verified contact and affiliation information is present in the public context.", "공개 자료에서 연락처와 소속 정보가 확인되었습니다."],
    ["Familiar names, roles, contact details, and claimed affiliations do not authenticate a sender.", "익숙한 이름과 직책, 연락처, 상대방이 밝힌 소속만으로는 발신자의 신원을 확인하기 어렵습니다."],
    ["Advisor-related information does not establish the authenticity of a request.", "지도교수 관련 정보를 알고 있다는 사실만으로는 요청이 진짜인지 판단하기 어렵습니다."],
    ["Historical records do not establish current participation, availability, or schedules.", "과거 기록만으로는 현재 참여 여부나 가능한 시간, 일정을 알 수 없습니다."],
    ["Future-dated activity records do not guarantee that the activity will occur as described.", "예정된 활동이 기록된 대로 진행된다고 단정할 수는 없습니다."],
    ["Incomplete dates or missing end dates do not establish that information remains current.", "날짜가 불완전하거나 종료일이 없으면 해당 정보가 지금도 유효한지 단정하기 어렵습니다."],
    ["Public account information does not establish ownership beyond the verified claim or indicate compromise.", "공개된 계정 정보만으로는 확인된 범위를 넘어 계정 소유자를 단정하거나 계정이 침해됐다고 판단할 수 없습니다."],
    ["Verify unexpected or sensitive requests through an independently trusted official channel.", "예상하지 못했거나 민감한 요청은 별도로 확인한 공식 창구를 통해 검증해 주세요."],
    ["Remove unnecessary public contact details and use institutional channels when appropriate.", "불필요하게 공개된 연락처는 삭제하고 상황에 따라 기관의 공식 연락처를 이용해 주세요."],
    ["Retain only personal information necessary for legitimate professional purposes.", "정당한 업무 목적에 필요한 개인 정보만 남겨 주세요."],
    ["Report suspicious communications.", "의심스러운 연락은 신고해 주세요."],
    ["Confirm relationship-based requests before sharing sensitive information or taking action.", "아는 사람을 언급한 요청은 민감한 정보를 공유하거나 행동하기 전에 확인해 주세요."],
    ["Review public activity records regularly and limit unnecessary disclosure.", "공개된 활동 기록을 정기적으로 점검하고 불필요한 내용은 공개 범위를 줄여 주세요."],
    ["Independently verify unexpected activity-related communications.", "예상하지 못한 활동 관련 연락은 다른 경로로 확인해 주세요."],
    ["Distinguish historical records from current activities and request corrections when needed.", "과거 기록과 현재 활동을 구분하고 필요하면 수정을 요청해 주세요."],
    ["Limit unnecessary disclosure of current schedules or availability.", "현재 일정이나 가능한 시간은 필요한 만큼만 공개해 주세요."],
    ["Review the need for public future activity details and confirm them through official sources.", "앞으로의 활동을 공개할 필요가 있는지 점검하고 공식 안내를 통해 세부 내용을 확인해 주세요."],
    ["Clarify uncertain dates and record validity through authoritative sources.", "불확실한 날짜와 기록의 유효 여부는 공신력 있는 출처에서 확인해 주세요."],
    ["Review public account visibility and privacy settings.", "계정의 공개 범위와 개인 정보 보호 설정을 점검해 주세요."],
    ["Enable multi-factor authentication where available and use unique passwords.", "지원되는 경우 다중 인증을 설정하고 계정마다 다른 비밀번호를 사용해 주세요."],
    ["Personal Disclosure and Request Verification", "개인 정보 공개와 요청 확인"],
    ["Professional Relationship Security", "업무 관계를 이용한 접근에 대비하기"],
    ["Activity and Temporal Information", "활동 기록과 일정 정보"],
    ["Public Account Security", "공개 계정 보안"],
]);

function fixedRuleText(text) {
    if (ruleCopy.has(text)) return ruleCopy.get(text);
    // Combined rules join complete template sentences with spaces.
    const sentences = text.split(/(?<=\.) /);
    return sentences.every(sentence => ruleCopy.has(sentence))
        ? sentences.map(sentence => ruleCopy.get(sentence)).join(" ") : null;
}

function isRuleCopy(item) {
    const body = item.description === undefined ? [item.explanation, ...item.safety_checks] : [item.description];
    return ruleCopy.has(item.title) && body.every(text => fixedRuleText(text) !== null);
}

function usesRuleGuide(analysis) {
    const linked = (analysis?.security_recommendations || []).filter(item => item.audience === "personalized");
    return linked.length > 0 && linked.every(isRuleCopy);
}

function personalizationFailed(outcome) {
    return outcome === "rule_fallback" || outcome === "validated_no_change";
}

function renderRecommendation(item, outcome) {
    if (item.audience === "general" && item.recommendation_id === "rec_general"
        && item.title === "Maintain general security awareness"
        && item.description === "Keep software updated, review privacy settings regularly, and report suspicious communications through official channels.") {
        return contentCard("기본 보안 수칙 지키기",
            "소프트웨어를 최신 상태로 유지하고, 개인정보 공개 설정을 정기적으로 점검하세요. "
            + "의심스러운 연락을 받은 경우 공식 창구에 신고해 주세요.");
    }
    if (outcome === "applied" || !isRuleCopy(item)) return contentCard(item.title, item.description);
    return contentCard(ruleCopy.get(item.title), fixedRuleText(item.description));
}

function renderClaims(context) {
    const labId = context?.membership.laboratory_id;
    const groups = new Map();
    for (const claim of context?.claims || []) {
        const {content, owner_id, temporal} = claim;
        const institution = owner_id === labId;
        const role = institution && rosterRole(content);
        const labName = institution && isLabName(content);
        const key = role ? "roster" : labName ? JSON.stringify(["lab", content.value, temporal]) : claim;
        const owner = labName ? "연구실 명칭" : nameOf(owner_id);
        if (!groups.has(key)) groups.set(key, {owner, values: new Set(), ids: new Set()});
        const group = groups.get(key);
        const value = content.subtype === "role" ? memberRoleText(content.value) || content.value : content.value;
        group.values.add(datedValue(role || value, temporal));
        claim.evidence_ids.forEach(id => group.ids.add(id));
    }
    return [...groups].map(([key, {owner, values, ids}]) => {
        const text = [...values].join(" · ");
        const card = key === "roster" ? contentCard("연구실 구성", owner + " · " + text) : contentCard(text, owner);
        card.classList.add("claim-card");
        card.append(button("원문 근거 보기", () => showEvidence([...ids]), "claim-evidence"));
        return card;
    });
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
        cards = renderClaims(context);
        if (cards.length) {
            const grid = element("div", undefined, "claim-grid");
            grid.append(...cards);
            cards = [grid];
        }
    } else if (tab === "risk") {
        cards = (result.analysis?.security_risk_awareness || []).map(item => {
            const display = moduleCOutcome !== "applied" && isRuleCopy(item) ? fixedRuleText : text => text;
            const card = contentCard(display(item.title), display(item.explanation));
            const checks = element("ul");
            checks.append(...item.safety_checks.map(check => element("li", display(check))));
            card.append(checks);
            return card;
        });
        if (cards.length) {
            cards.unshift(element("aside",
                "아래 내용은 공개 정보를 바탕으로 예상한 보안 위험이며, 실제 피해가 발생했다는 의미는 아닙니다.",
                "risk-notice"));
        }
    } else {
        const recommendations = result.analysis?.security_recommendations || [];
        cards = recommendations.map(item => renderRecommendation(item, moduleCOutcome));
        if (cards.length && moduleCOutcome !== "applied") {
            if (personalizationFailed(moduleCOutcome)) {
                cards.unshift(element("aside",
                    "맞춤형 보안 가이드를 제공하지 못해 확인된 정보에 따른 기본 보안 수칙을 안내합니다.", "guide-notice"));
            } else if (usesRuleGuide(result.analysis) || recommendations.every(item => item.audience === "general")) {
                cards.unshift(element("aside", "확인된 공개 정보를 바탕으로 기본 보안 수칙을 안내합니다.", "guide-notice"));
            }
        }
    }
    panel.replaceChildren(...(cards.length ? cards : [contentCard("확인 가능한 공개 정보가 충분하지 않습니다.")]));
}

function showResult(data, outcome) {
    result = data;
    moduleCOutcome = outcome;
    byId("subjectLabel").textContent = "분석 대상 · " + data.subject.name + " · " + data.subject.organization;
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
    const membership = data.context?.membership.status;
    const direct = data.approval?.origin === "direct_url";
    let summary = direct ? "연구실 홈페이지의 공개 정보를 바탕으로 분석했습니다."
        : "확인된 공개 정보를 바탕으로 분석한 결과입니다.";
    if (data.status === "failed") summary = "분석을 완료하지 못했습니다.";
    else if (membership && membership !== "verified") summary = "본인의 공개 프로필을 충분히 확인할 수 없어 개인 분석을 제한했습니다.";
    else if (data.status !== "success") summary = "확인 가능한 공개 정보를 바탕으로 분석했습니다. 일부 정보는 포함되지 않았습니다.";
    byId("resultNotice").textContent = summary;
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
        byId("formNotice").textContent = "AI 서비스가 설정되지 않은 단계에서는 기본 분석 기준을 적용합니다.";
    }
}).catch(() => {
    byId("formNotice").textContent = "분석 서버에 연결할 수 없습니다.";
});
