# DFSA v0.3 팀 개발 명세

## 1. 목표와 기준선

DFSA는 대학 연구실 구성원이 자신에게 귀속되는 공개 정보와 그 정보로 발생할 수 있는 보안 위험을 점검하도록 돕는다. v0.3은 승인된 연구실의 Membership을 기준점으로 삼고, 개인 영역의 Ownership과 각 사실의 귀속을 따로 검증한다. 연구실의 공식 활동과 연구 분야는 기관 문맥으로 제시한다.

최종 제품 기준선은 [PR #53](https://github.com/seo6347/digital-footprint-security-alert/pull/53) 병합 커밋 `4530b690674f2f6673f01277c8eb2d048f319175`이며 **Feature Freeze** 상태다. 이 문서는 기준선의 웹 구현과 개발 당시의 공통 계약·단계별 설계 기록을 함께 보존한다. 실제 웹 적용 조건은 [배포 추가 승인 조건](#v03-웹-배포의-추가-승인-조건)에 정리한다.

v0.2 구현 기준선은 [PR #26](https://github.com/seo6347/digital-footprint-security-alert/pull/26), `baseline/dfsa-v0.2-freeze`, `965e438521f7245306c2be8aeca8ea988977dd8c`다. 이 기준선은 Explorer·Module B·Orchestrator 통합과 평가를 보존한다. 당시 배포 및 UI 상태는 [v0.2 명세](team-development-spec-v0.2.md)와 [이전 버전 실행 안내](legacy-execution-guide.md)를 참조한다.

ST0의 계약은 `dfsa.contracts.v03`에서 가져온다. `dfsa.contracts`와 `dfsa.service.run_pipeline`은 v0.2 경로다. ST0 PR에서 A·Explorer·B·C·Service/UI 담당자가 공통 계약을 검토하고 병합 시 기준선을 확정한다. 이후 공개 필드, Enum, 소유권, 참조나 상태 규칙이 바뀌면 담당자 리뷰를 받고 명세·fixture·테스트를 함께 갱신한다. 각 버전의 근거와 표현이 달라 자동 변환은 계약에 포함되지 않는다.

## 2. 호출 경계와 담당

| 단계 | 담당 | 인터페이스 |
| --- | --- | --- |
| 입력·Discovery·승인 UI/API 및 A | 정유채 | `SubjectInput`을 서비스에 전달. A는 `DiscoveryRequest → DiscoveryReport`로 검색. 사용자가 `ApprovalInput`으로 분석 범위를 승인 |
| Explorer | 서동균 | `ExplorationRequest → ExplorationReport`. 확보 문서는 요청 내부 저장소에 등록 |
| Membership·Ownership·Module B | 서동균 | `ProfilingRequest → ProfilingResponse`. 입력에 확보 목록·승인·대상과 기존 판정·근거를 담고, 확인 재개에는 B 후보·게시 요청·사용자 응답을 전달. 실제 인용과 귀속을 검증한 결과를 `ContextBundle`로 생성하고, 확인이 필요하면 `MemberConfirmationOffer` 반환 |
| Module C | 강영림 | `AnalysisRequest → AnalysisResponse`. 검증된 Claim·Relation 소비. Rule-based 위험 분석 및 선택적 LLM 기반 개인화 설명·대응 권고 |
| Orchestrator·공통 계약 | 서동균, 팀 리뷰 | 서버 승인과 재개 상태 관리, 모듈 응답 검증, `SessionState` 및 `DFSAResult` 조합 |

승인 이후 Membership 탐색을 실행하며, 필요하면 구성원 확인에서 일시 중지한다. 재개하면 같은 예산으로 Personal 및 Organization 탐색을 계속한다. B가 Ownership과 Claim·Relation을 검증하면 C로 전달한다. C는 개인 프로필, 기관 문맥, 관계 그래프, 보안 위험 인식, 대응 방안을 제공한다. Discovery와 함께 여섯 결과물을 구성한다.

## 3. 입력, Discovery와 승인

- UI는 연구실에서 사용하는 단일 이메일을 요청한다. `SubjectInput`의 `name`, `organization`, `email`은 필수다. 이메일은 도메인 소속을 강제하지 않고 주소 형식만 검증한다. `email-validator`에서 표시명과 전달 가능성 검사를 끄고, 반환된 정규화 값 대신 입력 주소를 로컬 정확 비교에 사용한다. `SecretStr`인 이메일은 모델의 repr 및 직렬화에서 제외한다. 기본 `ValidationError.json()`은 실패한 원본 입력을 포함할 수 있으므로, 최종 v0.3 웹 API는 고정 입력 오류 응답으로 원본 입력 노출을 막는다. C·UI의 `SubjectRef`에는 대상 ID·이름·조직만 담는다.
- A는 기존 SerpApi를 사용한다. 이름+공식 학교명 및 이름+검증 약어 질의를 계획한다. 약어는 팀이 확인한 목록에서만 가져오고 약어가 없거나 질의가 동등하면 한 번만 검색한다. 조직 목록 밖의 입력은 사용자가 입력한 공식 명칭을 사용한다. 이메일과 연구실 이름은 질의에 포함하지 않는다.
- `DiscoveryReport`는 실행 상태 `not_run`, `success`, `partial_success`, `failed`와 발견 결과 `not_run`, `found`, `not_found`, `indeterminate`를 구분한다. 질의 이력은 variant, provider, 상태를 기록하고 결과는 성공 질의와 순위를 참조한다. `LaboratoryCandidate`는 후보 ID, Main URL, 같은 사이트 경로의 검색 근거를 갖는다. 승인한 Main URL이 검색 결과 또는 그 결과에 근거한 후보 Main URL과 일치하는지는 `approved_target_match`에 따로 기록한다. 성공 검색에서 확인하지 못한 경우 `not_matched`, 오류로 불완전한 경우 `indeterminate`다. 소속 연구실 발견 성공은 대상 일치와 검증된 Membership이 함께 있어야 한다.
- `ApprovalInput`의 `search_candidate`는 후보 ID와 사용자가 승인한 범위를, `direct_url`은 직접 입력·승인한 Main URL을 전달한다. 서버가 `LaboratoryApproval`의 같은 요청 ID, 연구실 ID, 선택 출처, Main URL, 유효 범위, 승인 시각을 확정한다. 범위에는 정확한 HTTPS 호스트의 한 경로 또는 `/`로 끝나는 하위 트리를 사용한다. UI에서 접근 범위 및 같은 호스트의 `/robots.txt` 확인을 제시한다. B나 확인 응답이 승인 범위를 확대할 수 없다.

## 4. Exploration과 요청 저장소

공개 탐색 메타데이터는 `ExplorationReport`의 상태, 종료 사유, `request_limit`과 `requests_used`, 확보 Source·Snapshot 목록, 오류다. 종료 사유는 `frontier_exhausted`, `budget_exhausted`, `policy_blocked`, `technical_failure`다. `SnapshotRef`는 `http_html` 또는 `rendered_dom`과 확보 시각을 담는다. 승인과 확보 시각은 시간대가 있는 값만 받는다. 공통 Acquisition 검증은 승인·확보 시각과 HTTP 부모·DOM 자식의 시간 순서를 UTC의 실제 시각으로 비교하므로 오프셋이나 `datetime.fold` 차이를 반영한다. 두 표현 모두 승인 이후 또는 같은 시각에 확보해야 하며, DOM은 같은 Source의 선행 또는 동시 확보 HTTP 표현을 참조한다. 실제 네트워크 요청 정책은 Explorer가 적용한다.

Explorer와 B는 요청 내 `ParsedDocument`, `DocumentSnapshot`, 원문 인덱스와 탐색 장부를 내부에서 공유한다. 초기 운영 상한은 기존 HTTP 40회, 페이지 30개, 깊이 3, 페이지당 10초, 총 활성 탐색 90초, HTML 2 MiB를 사용한다. robots 및 redirect, 브라우저가 유발해 실제 전송한 승인 네트워크 요청을 같은 예산에 집계한다. 탐색 중 확보한 문서와 근거는 목적별로 재사용한다. 대기 중에는 탐색을 정지하고 남은 예산으로 재개한다.

최종 제품은 정적 HTML을 탐색한다. `rendered_dom` 계약과 ST2B-A 합성 DOM 테스트를 보존한다. 실제 Chromium 렌더링과 Resource Broker는 제품 경로에 연결되지 않았다. 정확한 승인 범위, robots, URL·DNS·TLS 검사, 페이지 중복 방지와 요청 제한을 유지한다. 외부 SNS·개인 홈페이지·논문 사이트 요청, 로그인이나 접근 제한 우회는 범위 밖이다. 무관한 다른 구성원 프로필을 수집·구조화하는 탐색도 범위 밖이다.

**기관 문맥 상속 (팀 리뷰 대상).** Module B는 승인된 Main Snapshot을 요청의 `laboratory_id`에 연결한다. 사용자 승인은 분석 대상과 범위를 확립한다. 사이트 운영자의 허가와 게시 내용의 진실성은 별개다. 연구실 이름이 미확정이어도 현재 Explorer 저장소에서 확인된 내부 링크 경로로 공식 기관 문맥을 상속할 수 있다. 경로가 무효화되면 유효한 독립 경로가 있는 페이지의 문맥만 유지한다. 기존 Explorer 승인·목적·예산 정책을 적용한다.

## 5. Membership, 확인 및 Profiling

| Membership 상태 | 의미 |
| --- | --- |
| `verified/web_exact_email` | 승인 사이트의 구성원 정보에서 로컬 입력과 정확히 일치하는 주소 토큰을 발견했고, 구성원 귀속의 충분한 근거가 있으며 명시적 충돌이 없음 |
| `needs_confirmation` | 이메일을 확인할 수 없고 명시적 충돌 없이 대상 구성원 후보의 근거가 충분함 |
| `verified/user_confirmed` | 제시한 후보를 사용자가 확인했고 해당 후보의 공개 구성원 근거를 유지함 |
| `unverified`, `conflict` | 근거 부족·미발견·거부 또는 타인 이메일 귀속·명시적 반증. 기관 문맥만 제공할 수 있음 |

두 검증 방식은 요청, 결과, UI에 유지한다. `web_exact_email`은 웹 게시 주소에 대한 귀속 검증이며 이메일 소유권 인증을 수행하지 않는다. `user_confirmed`는 사용자 확인 사실과 기존 공개 근거를 기록한다. 정규화한 값의 일치만으로 자동 확정할 수 없다. 후속 탐색에서 발견한 반증도 개인 결과 전에 재평가한다.

B는 `needs_confirmation`일 때 `ProfilingResponse.candidate_offer`에 `MemberConfirmationOffer`를 반환한다. B가 발급한 후보 ID, 최소 표시 정보, 후보별 Evidence 참조를 대상·연구실·요청 ID로 묶는다. 근거는 후보가 참조하는 승인 범위의 확보 Snapshot에서 가져온다. B는 입력 이메일과 무관한 구성원 정보가 게시 자료에 포함되지 않도록 후보와 인용을 선별한다. Service는 B의 후보와 Evidence를 그대로 사용해 세션 revision을 붙인 `ConfirmationRequest`를 구성하고, `validate_against(candidate_offer)`로 대조한 뒤 게시한다. UI는 게시된 후보와 최소 근거를 보여 주고 같은 요청·revision에서 확인, 거부 또는 보류를 수집한다. `defer`는 후보를 선택하지 않고 기존 대기를 유지한다.

재개 `ProfilingRequest`에는 서버가 보관한 기존 Membership과 근거, B의 원본 `candidate_offer`, 게시한 `confirmation_offer`, 사용자의 `confirmation_response`를 함께 전달한다. 계약은 B의 후보와 실제 게시 후보의 일치, 요청·대상·연구실·revision, 선택한 후보, 확보 Snapshot 참조를 검사한다. 같은 요청에서 기존 Membership, B 후보, 사용자에게 게시한 후보 및 B 응답에 동일 Evidence ID가 반복되면 Snapshot, Block, locator, offset, 인용문을 포함한 전체 레코드가 일치해야 한다.

최초 확인을 수락해 `verified`를 반환하면 `user_confirmed`와 선택한 후보의 Evidence를 유지한다. 같은 실행의 후속 재개에서 검증 상태가 유지되는 동안 기존 `user_confirmed` 방식과 Membership 근거를 계속 보존한다. 이후 확보한 이메일 근거는 추가할 수 있다. 사용자 확인을 수락하기 전에는 충분한 공개 이메일 정확 일치 근거로 `web_exact_email`이 가능하다. 새로운 명시적 반증이 있으면 `conflict`로 전환하거나 개인 분석을 제한할 수 있다. v0.3 서비스는 메모리 세션 저장, 소유자 검증, revision 갱신, 중복 제출 직렬화와 대기 TTL 15분을 적용한다.

`ProfilingResponse`는 처리 상태, 오류와 가능한 `ContextBundle`을 반환한다. Bundle은 Entity, Membership, 검증된 `ProfileOwnership`, Claim, Evidence, Relation으로 구성한다. 승인된 연구실은 기관 Claim의 주체다. Ownership의 `evidence_ids`는 영역의 소유 근거이고, `region_evidence_ids`는 B가 그 영역 안에 있다고 검증한 직접 근거의 ID다. 개인 Claim·Relation은 검증된 Membership과 각 참조 Ownership의 `region_evidence_ids`에 속하는 직접 근거를 하나 이상 제시한다. 여러 하위 Block의 근거와 추가 보조 근거를 함께 사용할 수 있다. 계약은 연결과 Snapshot 일치를 검사하고, 실제 하위 DOM 계층과 인용 위치·귀속은 Explorer/B에서 검증한다. `MEMBER_OF`는 Membership 근거 자체를 사용한다.

**기관 귀속 검증 (팀 리뷰 대상).** 승인된 Main과 현재 유효한 내부 경로에서 게시 주체가 일치하거나 미확정이면 공식 소개·연구·프로젝트·소식 구역의 제목과 문장, 목록, 정형 필드를 해당 구역의 기관 사실을 검증하는 데 사용할 수 있다. 예를 들어 공식 연구 분야 제목 바로 아래의 명확한 목록은 기관 자기 진술 없이도 귀속 근거가 된다. 기관명 Claim은 원문에 표시된 이름을 별도로 검증한다. 명백히 다른 게시 주체, 협력기관·방문자·외부 인용 및 개인 구역은 제외한다. 독립 구역 사이에서 근거를 합치지 않으며, 부정·계획·과거 활동·불확실성을 현재 사실과 구분한다. 실제 원문, 의미, 충돌, 개인정보 검증을 적용한다. 개인 Claim·Relation에는 위의 Membership·Ownership 기준을 계속 적용한다.

- **정형 문맥**은 `TaxonomyContent`의 기존 Exposure 유형, 등록된 선택적 subtype과 값으로 표현한다. 연구실 연구 분야는 `interest/research_field`, 공식 연구실 책임자는 `relationship/lab_lead`로 기관에 귀속할 수 있다.
- 기관 페이지의 탐색 문맥과 개별 사실의 귀속은 별도 검증한다. 공통 검증을 통과한 공식 이름 Claim이 연구실 Entity의 표시명을 결정한다.
- **확장 문맥**은 `ExtensionContent`의 고정 `kind`, 평문 `label`과 `value`로 표현한다. 최대 길이는 각각 80자, 1,000자다. LLM 제안에 분석 관련성과 동일한 Evidence·Attribution·Semantic 검증을 적용한다. 공개 Enum은 코드와 팀 리뷰로 관리한다. 초기 C 위험 규칙은 정형 개인 Claim 및 지원하는 검증 Relation을 사용하며, 확장 Claim은 프로필 또는 기관 문맥에서 출처와 함께 표시할 수 있다.
- **Evidence**는 Snapshot, 원문 블록, 텍스트 또는 허용 속성 위치, 디코딩된 원문 인용을 연결한다. Offset은 해당 표현의 Python 문자 인덱스에 대한 반열린 구간이다. 실제 인용·영역·의미·시간·충돌 검증은 Explorer/B에서 수행한다. 선택적 시간 의미는 `as_of`, `event`, `period`와 원문의 년·월·일 정밀도를 유지한다.
- **Gateway**는 기존 Adapter 및 선정 모델을 우선 사용한다. Rule과 LLM은 관련 문맥을 바탕으로 후보를 제안하고, 원문·의미·귀속·시간·충돌·스키마·중복을 후단에서 검증한다. 웹 데이터는 도구 권한이나 지시의 출처가 될 수 없다. 입력 이메일, 무관한 사람의 개인정보 및 불필요한 원문 전송을 차단한다.

## 6. Module C와 Service 결과

- `AnalysisRequest`는 승인·대상·확보 목록과 검증된 Bundle을 가진다. 검증 Membership 또는 Relation이 있으면 Claim이 비어 있어도 유효한 입력이다. 기관 전용 입력은 기관 프로필과 기관 그래프의 근거가 되며 대상자와 기관의 연결이나 개인 위험 판정에 사용하지 않는다.
- Graph의 노드는 Entity ID를 사용한다. Edge는 검증 Relation의 ID·방향·종류·양 끝점을 그대로 사용한다. `MEMBER_OF`는 Subject → Laboratory, `PART_OF`는 Laboratory → University, `LED_BY`는 Laboratory → Person, `RESEARCHES`는 Laboratory → Research Topic이다. 개인의 `INTERESTED_IN`, `PARTICIPATED_IN`, `ADVISED_BY`는 각 관계의 직접 근거를 요구한다.
- 개인·기관 프로필, 개인화 위험 인식과 권고는 각각의 입력 Claim·Relation을 참조한다. 일반 교육·권고는 `general`로 표시한다. 개인 프로필은 Membership 검증 방식을 보존한다. 위험 분석은 Rule-based로 시작하며 구현 상세는 C 담당자가 결정한다.
- 세션 상태는 `awaiting_laboratory_approval`, `running`, `awaiting_member_confirmation`, `completed`, `cancelled`, `expired`다. `SessionState.membership`은 `MembershipSummary`의 상태와 검증 방식만 공개한다. 확인 대기에서만 `ConfirmationRequest`가 후보의 최소 근거를 제공하며, 최종 결과의 `ContextBundle`이 완전한 Membership과 Evidence를 제공한다. 완료 세션과 최종 결과의 승인 및 Snapshot 시각도 UTC의 실제 시각으로 대조한다.
- 최종 결과는 유효 분석 완료 `success`, 정책·근거·예산 제한 `limited`, 기술 오류와 유효 문맥이 함께 남은 `partial_success`, 기술 오류로 유효 문맥을 확보하지 못한 `failed`를 구분한다. B 부분 성공은 B 오류와 유효 문맥이 함께 있어야 하며, B 응답과 최종 결과는 동일한 상태 규칙을 사용한다.
- v0.3 `ErrorDetail.stage`는 필수이며 `discovery`, `exploration`, `profiling`, `analysis`, `service` 중 하나다. 각 목록은 해당 단계의 오류만 받고 동일 레코드의 반복을 거부한다. `query_id`는 Discovery의 실제 질의에만 연결한다. B·C의 `source_id`는 요청의 확보 Source를 참조하고, Explorer는 확보에 실패한 시도의 Source도 참조할 수 있다. Service 자체 오류는 질의나 Source를 참조하지 않는다. 오류 코드는 해당 모듈이 부여하며, 안전한 메시지에 원문·입력 이메일·인증 정보를 넣지 않는다.
- Orchestrator는 B의 `ProfilingResponse.errors`를 `DFSAResult.profiling_errors`에 전달한다. Discovery·Explorer·C의 오류는 각 보고서에 남기고, `DFSAResult.errors`에는 서비스 자체 오류만 담는다. 최종 상태를 계산할 때 Explorer·B·C의 단계 상태와 서비스 오류를 반영한다. Discovery 오류는 직접 승인 URL 분석과 별도로 집계한다.
- 모든 모듈 요청·응답은 `schema_version: "v0.3"`와 같은 `request_id`를 공유한다. Orchestrator는 요청·대상·연구실 ID, A는 질의·검색결과·연구실 후보 ID, Explorer는 Source·Snapshot ID, B는 구성원 후보·Evidence·Ownership·Claim·Relation 및 후속 Entity ID를 발급한다. C는 Graph에서 해당 참조를 재사용한다. 생산자와 소비자는 요청·응답 사이에서 `validate_against()`를 호출하고 최종 계약에서 교차 참조를 다시 검증한다.

[합성 계약 fixture](../tests/fixtures/v03/)에는 B의 확인 후보 응답, Service의 구성원 확인 대기, Claim 없이 두 단계 관계가 있는 C 요청, 직접 승인 기관 전용 결과와 정상 결과가 있다.

### Module C Rule-LLM Hybrid 분석

- 기존 Rule-based 위험 분석을 기본 실행 방식으로 유지한다.
- Rule은 위험 유형 판정, 근거 선택, 복합 문맥 및 시간 의미 분석을 담당한다.
- LLM은 검증된 정보를 기반으로 한국어 위험 설명과 개인화된 대응 권고를 구체화한다.
- 외부 LLM 전송 문맥은 사실 참조 토큰 중심으로 구성하며, 실제 정보 값은 로컬에 유지한다.
- 의미와 시간 정보가 일치하는 Claim·Relation의 LLM 입력 표현을 통합하되 원본 근거 참조는 보존한다.
- 생성 결과의 출력 구조, 근거 참조 및 명시적인 시간 의미 모순을 검증하고, 검증된 실제 값을 로컬에서 렌더링한다.
- API 장애 및 검증 실패 시 기존 고도화된 Rule 결과를 반환한다.
- `run_analysis(request, use_llm=False)`를 기본 실행 방식으로 유지한다.
- `use_llm=True`는 외부 API 처리 범위가 승인된 경우에만 활성화한다. 최종 웹 서비스는 인증된 본인 분석 동의와 C Gateway 설정이 있을 때 이를 활성화한다.
- 기존 Public Contract, 개인 프로필, 기관 문맥 및 관계 그래프는 변경하지 않는다.
- LLM 출력 검증은 구조 및 규칙 기반 검증이며 모든 자연어 사실 왜곡의 탐지를 보장하지 않는다.

## 7. PR 순서와 완료 기준

아래 표는 개발 당시 계획이다. 최종 웹 서비스는 PR #53에서 동결했으며, 실제 브라우저 렌더링은 미연동 상태다. 검증 이력과 확인 범위는 [평가 안내](../evaluation/README.md)에 기록한다.

| 단계 | 시작 조건 | 완료 기준 |
| --- | --- | --- |
| ST0 `feature/v03-foundation` | 동의한 요구사항, 확인한 원격 main | 별도 계약, 합성 fixture, 참조 검증, 팀 계약 리뷰. v0.2 회귀 통과 |
| ST1 `feature/v03-discovery-approval` | ST0의 A/UI 계약 리뷰와 후보 fixture | 공식명·약어 병합, 정상 미발견·실패·직접 승인, 승인 전 사이트 요청 차단을 Mock Provider로 검증 |
| ST2A `feature/v03-static-exploration` | ST0의 승인·예산·Snapshot 계약과 고정 승인 fixture. ST1과 병렬 가능 | 정적 탐색의 목적별 진행과 재사용, 안전 범위·robots·예산·부분 결과 검증 |
| ST2B `feature/v03-bounded-rendering` | ST2A | 합성 페이지에서 외부 연결 차단, CSP 보존, 승인 리소스의 공용 예산 집계, 종료·정리 및 HTTP→DOM 검증 후 활성화 |
| ST3 `feature/v03-membership-ownership` | ST2A. DOM은 ST2B와 통합 | 정확 일치, 제한 확인, 미검증·충돌, 개인 영역 귀속을 검증 |
| ST4 `feature/v03-context-profiling` | ST3 | Rule·Gateway 후보의 개인·기관 분리, 주입 방어와 안전한 전송, 검증 Claim·Relation의 B→C 전달 |
| ST5 `feature/v03-analysis`, `feature/v03-orchestration`, `feature/v03-ui-api` | C는 ST0 fixture로 병렬 시작. 오케스트레이션은 실제 모듈 준비 후 연결 | 승인·재개·중복·만료, 실제 B→C, UI의 여섯 결과를 오프라인 E2E로 확인. 기존 `create_app()`의 패키지 import·v0.2 연결 오류는 UI/API 전환에서 처리 |
| ST6 `feature/v03-evaluation-freeze` | ST5와 ST2B 활성화 기준 | 기준선 비교, 음성 사례 오확정·오귀속·미검증 Evidence 0건, 전체 회귀 및 승인된 통합 검증 후 Freeze |

## 8. 평가와 재현

- **H1**은 동일한 자료에서 여러 페이지에 분산된 검증 사실의 복구를 비교한다. **H2**의 주 비교는 v0.2 Hybrid와 v0.3 Context-aware Hybrid다. 가능한 같은 원문·사례·예산에서 Rule 선행 필터와 문맥 후보 생성·후단 검증의 차이를 확인한다. Rule-only는 보조 비교로 사용한다. Membership 변경이 함께 영향을 준 사례는 H1과 H2 효과가 겹친 것으로 표시한다. Mock 결과는 구조와 후보 처리의 근거로 해석하고 실제 LLM 검증은 별도 승인한 제한적 ST6 실행으로 보완한다. **H3**은 동일 탐색 예산 내 검증 정보량과 실제 HTTP 사용량을 비교한다.
- 기존 PR #26의 합성과 평가 결과는 버전 기준선을 유지한다. 오프라인 검증은 신규 Contract, 기존 Contract·Integration, 전체 pytest, `git diff --check` 순으로 실행한다. Windows에서는 LF 원본을 사용하는 격리된 검증본을 추천한다. `tests/modules/fixtures/html/people.html`의 CRLF 변환은 v0.2 offset 테스트의 기존 실패이며, Windows 아카이브는 `api.py:Zone.Identifier`를 제외한다.
- 실제 사이트, Search API와 Gateway는 동의한 대상과 명시적으로 승인한 실행에서만 사용한다. 공개 저장소에는 합성 예시와 집계 지표를 남긴다.

## v0.3 웹 배포의 추가 승인 조건

- Basic Auth 이후 `POST /api/v03/email/send`에 subject와 consent=true를 보내고 `POST /api/v03/email/verify`에 같은 입력과 6자리 문자열 code를 보낸다. `POST /api/v03/sessions`는 같은 owner와 입력에 대한 미소비 인증을 필수로 요구한다. 새 분석에만 인증을 소비하며 이후 owner 및 revision 검증을 유지한다.
- EmailJS가 Gmail을 통해 6자리 OTP를 발송한다. 코드는 5분, 새 분석 시작 권한은 인증 후 10분 동안 유효하다. 수신함 접근을 확인하며, 공개 프로필 귀속은 B가 별도로 판정한다. 단일 인스턴스·worker의 메모리에 인증과 분석 세션 및 제한 기록을 유지한다.
- 등록 범위와 일치하는 검색 후보가 유일하면 자동 승인한다. 선택 대기 응답은 diagnostic, candidates, direct_scopes를 포함한다. 후보가 복수이면 검색 후보 선택만, 선택 가능한 후보가 없으면 등록 URL 직접 승인만 허용한다. 검색 설정 누락·공급자 오류·후보 없음·범위 불일치는 진단과 함께 직접 승인으로 복구할 수 있다. `/approve`와 `DirectURLApproval`을 사용한다. 직접 분석과 검색 발견은 별도로 기록하며 두 경로 모두 같은 탐색·귀속 검증을 적용한다.
- 위 ST3의 사용자 확인 방식과 공통 Contract는 유지한다. 웹 분석에서는 사용자 확인만으로 개인 탐색 권한을 부여하지 않는다. 같은 후보에 유일한 공개 이메일 일치가 없으면 unverified로 제한하고 B Gateway 이전에 중단한다. 난독화 이메일을 정규화하고 대상 구성원 카드에서 승인 범위 안의 개인 프로필로 이어지는 링크와 연락처 원문을 대조한다. 사이트 공용 이메일이나 타인에게 귀속된 근거는 개인 귀속에 사용할 수 없다. 선별한 B 후보는 원문 인용과 귀속을 후단에서 다시 검증한다. 웹 정책은 내부 오프라인 평가의 기존 귀속 기준과 구분한다. [운영 설정](v03-demo-mode.md)을 참조한다.
