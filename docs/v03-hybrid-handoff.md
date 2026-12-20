# DFSA v0.3 Hybrid 연동 및 Live Test

> 개발 당시 기술 인수인계 기록이다. 아래 인터페이스와 예시는 당시 연동 범위를 설명한다. 최종 v0.3의 이메일 인증, 로컬 기동 및 배포 절차는 [현재 운영 가이드](v03-demo-mode.md)를 따른다.

## UI 연동

`OrchestratorV03` 인스턴스와 서버가 발급한 `owner`를 세션 요청 간에 유지한다.

1. 검색 전송 동의 후 `start(subject, owner=owner, discover=True, use_analysis_llm=enable_c)`를 호출한다. 동의가 없으면 `discover=False`로 시작하고 검토한 URL의 직접 승인을 제공할 수 있다.
2. `view.selectable_candidate_ids`로 승인 가능한 검색 후보를 표시한다. `approve(request_id, approval, owner=owner, revision=view.state.revision, profiling_llm_approved=consent_b, analysis_llm_approved=consent_c)`로 연구실과 전송 승인을 제출한다. `ApprovalInput`은 기존 `search_candidate` 또는 `direct_url` 구조를 사용한다.
3. B 사용 설정과 B 전송 승인을 모두 받은 경우에만 `consent_b=True`를 전달한다. 새 어댑터는 매번 명시적인 bool을 전달한다. 레거시 호출에서 이 인자를 생략하면 호출자가 이미 승인한 용도로 주입한 B Gateway를 사용한다. C는 시작 설정과 C 전송 승인 모두 필요하다. 환경변수와 연구실 URL 승인은 별개의 조건이다.
4. `running`에서 `retry_after_seconds`를 기다린 뒤 최신 `revision`으로 `advance`를 호출한다. `awaiting_member_confirmation`이면 `state.confirmation`의 후보와 Evidence를 표시하고 해당 revision을 사용해 `respond_confirmation`에 `confirm`, `reject`, `defer` 중 하나를 보낸다. `defer`는 확인 대기를 유지한다. 나머지 응답 뒤에는 같은 세션에서 `advance`를 재개한다. 409 응답 시 `get_state`로 갱신한다.
5. `completed`에서 `get_result` 및 `get_diagnostics`를 호출한다. 검색 결과와 직접 승인 여부는 `discoverability`, `approved_target_match`, `approval.origin`, `affiliated_laboratory_discovered`에서 읽는다. `context.claims`는 `owner_id`와 `evidence_ids`로 구분하고 `context.evidence`, `exploration.snapshots`, `exploration.sources`로 근거를 연결한다. `analysis`가 있으면 `personal_profile`, `organization_context`, `relationship_graph`, `security_risk_awareness`, `security_recommendations`를 표시한다. `stages`, `profiling_errors`, `errors`로 부분 성공도 표시한다.

공용 Pydantic 계약은 그대로 사용한다. 기존 `/api/analyze`는 레거시 경로다. v0.3 HTTP 어댑터에서 검색, 연구실 URL, B 원문 발췌, C의 Fact Token 요청에 대한 승인을 구분한다. C의 `status=success`에는 Rule fallback도 포함될 수 있다.

## PowerShell

저장소 루트의 대화형 PowerShell에서 실행한다. 기존 `.codex-local/eval/step3-live` 실행기와 `.venv`를 사용한다. Live 실행 전에 사용자가 외부 호출을 승인하고, 각 자격증명은 발급된 모듈에 따로 설정한다. B와 C는 같은 FactChat 엔드포인트에 Bearer 인증을 쓰지만, 각각 독립적인 키와 모델 접근 권한을 확인한다.

```powershell
Set-Location 'C:\Users\user\Desktop\digital-footprint-security-alert\DFSA'
$dfsaPython = (Resolve-Path '.venv\Scripts\python.exe').Path
$dfsaRunner = (Resolve-Path '.codex-local\eval\step3-live\runner.py').Path
$dfsaWorktree = (Resolve-Path '.codex-local\v03-final-hybrid-integration').Path
$dfsaSha = (git -C $dfsaWorktree rev-parse HEAD).Trim()

function Read-DfsaKey($label) {
    $secret = Read-Host $label -AsSecureString
    [pscredential]::new('dfsa', $secret).GetNetworkCredential().Password
}
$env:DFSA_LLM_API_KEY = Read-DfsaKey 'Module B key'
$env:DFSA_LLM_MODEL = 'gpt-6.2-sol'
& $dfsaPython -B $dfsaRunner --repo $dfsaWorktree --expected-sha $dfsaSha --mode gateway-check --gateway-b

$env:DFSA_C_FACTCHAT_API_KEY = Read-DfsaKey 'Module C key'
$env:DFSA_C_FACTCHAT_MODEL = 'gpt-6.2-sol'
& $dfsaPython -B $dfsaRunner --repo $dfsaWorktree --expected-sha $dfsaSha --mode gateway-check --gateway-c
```

B 기본값은 `claude-sonnet-5-5`와 `DFSA_LLM_MAX_COMPLETION_TOKENS=4096`이다. C 기본값은 `claude-haiku-5-5`이며 기존 Adapter는 `max_tokens=8192`와 30초 타임아웃을 사용한다. 위의 C 모델 오버라이드는 접근 검증용이다. 모델 접근이 거절되면 합성 검증으로 사용 가능한 C 모델을 확인한 뒤 전체 시연에 사용한다.

합성 사전 검증 후, 실제 사이트·검색·Gateway 호출을 별도 승인한 세션에서 다음을 한 번 실행한다.

```powershell
$env:SERPAPI_API_KEY = Read-DfsaKey 'SerpApi key'
& $dfsaPython -B $dfsaRunner --repo $dfsaWorktree --expected-sha $dfsaSha --mode full --site-url 'https://adsl.ssu.ac.kr/' --gateway-b --gateway-c --review
```

`--review`는 실제 근거와 출력을 로컬 터미널에서 보여 준다. 확인 화면에서 ADSL 후보를 선택하거나 검색 실패 시 직접 승인을 선택한다. 실행기는 두 경우를 구별한다. B 승인 화면은 실제 전송 발췌를 보여 주고, C는 검증 사실의 유형과 참조 및 Rule 문구로 구성한 요청을 사용한다. 결과에서는 검색 및 사이트 요청 수, B 신규 검증 사실과 Gateway 시도 수, C 구조 응답과 검증 및 적용 여부, 단계별 시간을 확인한다. C가 적용되면 같은 요청의 Rule 출력을 로컬에서 비교한다. `--export-analysis`는 별도 파일 저장 동의를 물은 뒤 ignored 경로에 실제 JSON을 저장한다. `replay_module_c.py`는 Rule-only 재현을 실행한다.
