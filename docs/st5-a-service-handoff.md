# DFSA v0.3 ST5-A 서비스 인계

> 개발 당시 기술 인수인계 기록이다. 아래 인터페이스와 예시는 당시 연동 범위를 설명한다. 최종 v0.3의 이메일 인증, 로컬 기동 및 배포 절차는 [현재 운영 가이드](v03-demo-mode.md)를 따른다.

`dfsa.service.orchestrator_v03.OrchestratorV03`는 동기식 서비스다. API 프로세스당 인스턴스 하나를 사용한다. `owner`는 인증된 사용자 ID나 서버가 발급한 불투명한 브라우저 세션 값에서 가져온다. 같은 브라우저는 같은 소유자 값으로 호출한다.

기본 등록 범위는 `https://adsl.ssu.ac.kr/`다. 다른 연구실은 검토한 정확한 HTTPS Main URL을 서버의 `approved_scopes`에 등록한다. `/`로 끝나는 경로는 해당 하위 트리, 그 외에는 정확한 한 경로의 승인이다. 공유 호스트에는 연구실이 관리하는 경로를 등록한다. 검색 승인은 해당 세션의 후보 ID, 후보 Main URL, 검토한 범위가 일치해야 한다. 직접 승인은 등록된 URL을 Main URL과 범위에 사용한다. 승인 화면에는 실제 범위와 같은 호스트의 `/robots.txt` 확인을 표시한다.

## 서비스 함수

| 함수 | 반환 및 동작 |
| --- | --- |
| `start(subject: SubjectInput, *, owner: str, discover: bool = True)` | `SessionView`. `awaiting_laboratory_approval`, revision 0을 반환한다. `discover=False`이면 A를 건너뛰고 Discovery는 `not_run`으로 기록한다. 검색 실패와 미발견에서도 직접 URL을 승인할 수 있다. |
| `get_state(request_id: str, *, owner: str)` | `SessionView`. 현재 상태의 독립 복사본이다. 승인 대기 중 `selectable_candidate_ids`를 동작 가능한 후보로 사용하고, 검색 기록은 `state.discoverability`에서 읽는다. |
| `approve(request_id: str, approval: ApprovalInput, *, owner: str, revision: int)` | `SessionView`. 승인이 유효하면 `running`으로 전환한다. |
| `respond_confirmation(request_id: str, response: ConfirmationResponse, *, owner: str)` | `SessionView`. `defer`는 원래 게시와 만료 시각을 유지한다. `confirm`·`reject`는 `running`으로 돌아가며 다음 `advance`가 B에 응답을 전달한다. ST5-A의 `reject`는 이후 탐색·분석과 Gateway 문맥을 기관 전용으로 제한한다. |
| `advance(request_id: str, *, owner: str, revision: int)` | `SessionView`. 한 배치를 진행한다. `retry_after_seconds`가 있으면 해당 시간이 지난 뒤 최신 revision으로 호출한다. 확인 대기나 종료 상태에서는 진행 호출을 중지한다. |
| `cancel(request_id: str, *, owner: str, revision: int)` | `SessionView`. 현재 배치 경계에서 `cancelled`로 전환하고 내부 분석 상태를 해제한다. |
| `get_result(request_id: str, *, owner: str)` | `DFSAResult`. `completed` 세션의 계약 검증된 결과 복사본이다. |
| `expire_due()` | `int`. 만료 또는 삭제한 세션 수다. API lifespan에서 주기적으로 호출한다. |
| `get_diagnostics(request_id: str, *, owner: str)` | `RunDiagnostics`. 승인된 로컬 평가 실행에서 완료 결과의 집계만 가져온다. |

`SessionView.state`는 공통 `SessionState`다. 진행 요청에는 최신 revision을 사용하고 확인 응답에는 게시된 `ConfirmationRequest.revision`을 사용한다. 서비스는 같은 revision의 실행을 세션 잠금으로 직렬화한다. 확인은 최초 게시 후 15분에 만료된다. 승인 전과 진행 중 세션은 15분 유휴 시 만료되며 완료·취소·만료 상태는 15분 동안 조회할 수 있다. 상태 종료 시 입력 이메일, Explorer 저장소와 B 내부 상태를 해제한다.

## API 연결 예시

```python
from dfsa.contracts.v03 import ConfirmationResponse, DirectURLApproval, SubjectInput
from dfsa.service.orchestrator_v03 import OrchestratorV03

service = OrchestratorV03(approved_scopes=("https://adsl.ssu.ac.kr/",))

def start_direct(subject: SubjectInput, server_owner: str):
    return service.start(subject, owner=server_owner, discover=False)

def approve_direct(request_id: str, revision: int, server_owner: str):
    return service.approve(
        request_id, DirectURLApproval(origin="direct_url", scope_url="https://adsl.ssu.ac.kr/"),
        owner=server_owner, revision=revision,
    )

def confirm(request_id: str, revision: int, candidate_id: str, server_owner: str):
    reply = ConfirmationResponse(
        schema_version="v0.3", request_id=request_id, revision=revision,
        action="confirm", candidate_id=candidate_id,
    )
    return service.respond_confirmation(request_id, reply, owner=server_owner)
```

검색 경로는 `discover=True`로 시작하고 사용자가 후보와 접근 범위를 승인한 뒤 `SearchCandidateApproval(origin="search_candidate", candidate_id=..., scope_url=...)`을 전달한다. `running` 응답의 최신 revision으로 `advance`를 호출한다. 확인 대기는 `state.confirmation`, 완료는 `get_result`를 사용한다.

- FastAPI에서는 동기 핸들러 또는 스레드풀에서 서비스 호출 전체를 실행한다. `ContextGateway`는 동기 호출 안에서 자체 이벤트 루프를 연다.
- `SessionError.status_code`, `code`, `message`로 안전한 API 오류를 구성한다. `404`는 없는 세션 또는 다른 소유자, `409`는 stale revision·상태 충돌·미완료 결과, `410`은 취소·만료, `422`는 잘못된 입력 또는 승인 범위다. 프레임워크의 요청 검증 오류는 입력값과 예외 문맥을 제거한 뒤 반환한다.
- 모든 세션 및 결과 응답에 `Cache-Control: no-store`를 넣는다. 요청 본문, 원본 예외, 승인 대상의 원문, 인증 정보를 서버 로그에 남기지 않는다. 승인된 공개 Evidence는 소유자 전용 최종 결과에 포함될 수 있다.

## 담당자 전달 및 Live Pilot

Module A의 v0.3 호출은 `SerpApiProvider(follow_redirects=False)`를 사용한다. 리디렉션은 A의 실패 보고서에 남고, 직접 승인 흐름은 계속 사용할 수 있다. Provider의 기존 기본값을 사용하는 v0.1·v0.2 호출 경로는 이를 그대로 사용한다.

ADSL Pilot은 동의와 승인 범위를 확인한 뒤 직접 URL·Rule-only로 먼저 실행한다. Hybrid는 Gateway 전송 승인과 키 설정을 확인한 별도 실행에서 서버가 `ContextGateway()`를 주입한다. `get_diagnostics`에서 검색 이력의 개수, 승인 대상 일치, Membership 방식, 실제 Explorer 전송 및 Snapshot, 개인·기관 Claim, Relation·Evidence, Gateway 전송 시도·보고된 토큰, 단계 시간과 확인·pacing 대기, C 결과 및 오류 코드를 집계한다. Explorer 시간에는 배치 내부 pacing이 포함되며, pacing 수치는 내부 대기와 배치 사이의 지정 대기를 별도로 집계한 값이다. 미실행 또는 미보고 수치는 `None`이다. 집계에 이메일, 원문, 인증 정보나 분석 객체를 저장하지 않는다.
