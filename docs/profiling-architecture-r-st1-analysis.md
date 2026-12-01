# R-ST1 기존 아키텍처 분석

## 비교 기준

2026-12-02 KST에 확인한 원격 main은 `5f69c74da41ed3f4e075676363d87cbe24961e6b`이다. Search, Explorer, Analysis의 v0.2 callable과 ST3 학교 Gateway Adapter가 있다. ST4·ST5는 열린 PR #21의 `a7d1b3d7d67be83829fdceb7af8a1876260e8bb4`에 있다. 비교 실험은 이 커밋에 고정하며 PR 브랜치의 후속 변경과 독립적으로 재현한다. 두 커밋의 diff에는 A·C 기능, Orchestrator, Public Contract 변경이 없다. [main](https://github.com/seo6347/digital-footprint-security-alert/commit/5f69c74da41ed3f4e075676363d87cbe24961e6b) · [PR #21 What / Why / Test](https://github.com/seo6347/digital-footprint-security-alert/pull/21)

v0.1에서는 B가 HTML 확보부터 동일인·노출 검증까지 담당했고 실제 모듈 Offline E2E가 이를 검증했다. v0.2에서는 Explorer가 승인된 문서를 확보하고 B는 전달받은 문서를 분석한다. Orchestrator는 Source ID와 최종 URL을 문서와 대조하고, C에는 검증된 Exposure만 넘긴다. main의 HTTP API 기본 연결에는 기존 패키지 import와 `run_risk` wiring이 남아 있다. 모듈 구현, 단계별 Live Runner, HTTP API 준비 상태는 개별적으로 확인해야 한다. [v0.1 명세](team-development-spec-v0.1.md) · [v0.2 명세](team-development-spec-v0.2.md) · [API 연결 코드](https://github.com/seo6347/digital-footprint-security-alert/blob/5f69c74/src/dfsa/service/api.py)

## PR #21의 실제 경로

Explorer는 정적 HTML의 블록·텍스트·링크·원문 위치를 `ParsedDocument`로 전달한다. B의 `_prepare()`는 구조와 이름, 별칭, 소속을 먼저 검토한다. 기존 규칙이 가능한 영역을 좁히면 적격한 일부 원문으로 LLM Identity 검토를 실행한다. 유일한 실제 링크와 목적지의 대상 원문을 가진 경우 기존 Region 없이 최소 Proof를 검토하는 경로도 있다. 별도로 이미 확정된 프로필의 정확한 URL과 이름에 연결되는 유일한 로컬 후보를 충돌 검사 후 확정할 수 있다. 뉴스의 사람–연구실과 Footer의 연구실–학교 원문을 연결하는 다중 문서 Proof도 존재한다. [기존 Identity](https://github.com/seo6347/digital-footprint-security-alert/blob/a7d1b3d/src/dfsa/modules/profiling/identity_v2.py) · [준비 및 검증](https://github.com/seo6347/digital-footprint-security-alert/blob/a7d1b3d/src/dfsa/modules/profiling/pipeline_v2.py#L270)

Identity가 확정된 영역에서 규칙이 명시적 필드를 추출하고, LLM이 제출한 추가 후보는 인용 위치·원문·보낸 근거 집합으로 검증한다. 기존 문장 검증기는 주어·값·표현 패턴, 부정이나 상충 표현을 확인한다. 최종 `ExposureSource`는 `source_id`와 인용문을 노출하며 내부 블록·텍스트 위치는 공개 결과에 포함되지 않는다. [Extraction 검증](https://github.com/seo6347/digital-footprint-security-alert/blob/a7d1b3d/src/dfsa/modules/profiling/extraction_v2.py#L345) · [Profiling 계약](https://github.com/seo6347/digital-footprint-security-alert/blob/5f69c74/src/dfsa/contracts/profiling.py)

## 관찰과 구조적 원인

| 사례 | 확인 범위 | 아키텍처에 주는 근거 |
| --- | --- | --- |
| People | 반복 카드와 유일한 목적지 이후 이름 링크 옆 `Undergrad Intern`이 역할 정규식에 실패한다. `inline_remainder_role_mismatch`에서 후보 영역 생성이 중단된다. | 직책 의미와 귀속 경계의 판단을 분리할 필요가 있다. C안에서 후보 삽입 효과를 직접 검증한다. |
| Personal Profile | 정적 파서는 script를 건너뛴다. 운영자가 기록한 JS `textContent` 사례에서 이름은 가시 텍스트 파싱 입력에 없다. JSON-LD 등 대체 구조가 없었다는 내용은 운영자 진단에 근거한다. | 입력의 수집 누락과 분석 누락을 분리한다. 합성 DOM은 입력 변화의 효과만 측정한다. |
| News | PR 기록에서 필수 저작권 인용 1개 누락으로 Proof가 실패했다. 필수 인용 위치를 Prompt에 추가한 뒤 승인된 seed 검증에서 통과했다. | 기존 다중 문서 Proof는 일부 동작한다. 인용 completeness와 의미·귀속 판단을 구분해 기록해야 한다. |
| Exposure | `unsupported_statement`에는 형식, 부정, 원문 값과 문장 패턴 등 여러 원인이 모인다. 과거 LLM 후보 네 건의 응답은 이 조사에 없다. | 후보 미생성과 후보 검증 실패를 구분한다. 과거 네 후보의 개별 원인은 미확정이다. |

[카드 Region 진입 조건](https://github.com/seo6347/digital-footprint-security-alert/blob/a7d1b3d/src/dfsa/modules/profiling/identity_v2.py#L1089) · [정적 파싱](https://github.com/seo6347/digital-footprint-security-alert/blob/a7d1b3d/src/dfsa/modules/explorer/parsing.py) · [Live 관찰과 테스트 기록](https://github.com/seo6347/digital-footprint-security-alert/pull/21)

## 비교에서 사용할 검증 근거

ST3 v4는 실제 Parser로 처리한 합성 문서를 쓰며, Identity와 확인 영역이 미리 주어진 Extraction을 나누어 검증한다. PR #20의 근거 조합과 귀속 판정 방식을 참고한다. 이 비교에서는 같은 모델 ID를 설정한 Mock과 동일 합성 입력으로 후보 탐지부터 최종 검증까지 측정한다. ST3의 과거 응답 재현 및 PR #21의 seed 결과는 새로운 실측과 구분한다. [ST3 파일럿 v4](https://github.com/seo6347/digital-footprint-security-alert/pull/20) · [R-ST1 설계](profiling-architecture-r-st1-design.md)
