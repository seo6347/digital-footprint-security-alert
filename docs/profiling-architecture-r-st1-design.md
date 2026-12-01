# R-ST1 대안 설계 및 실험

## 실행과 입력

Python 3.12와 저장소의 기존 의존성으로 실행한다. 고정 커밋 `a7d1b3d7d67be83829fdceb7af8a1876260e8bb4`가 로컬 Git 객체에 필요하다. 구성 파일과 실험 런처는 [실험 디렉터리](../experiments/profiling_architecture)에 있다.

```powershell
python -X utf8 -m experiments.profiling_architecture.run --variants a b c --gateway mock
python -m pytest -q experiments/profiling_architecture tests
```

`git archive`로 고정 커밋에서 필요한 Python 경로만 임시 디렉터리에 내보낸다. Windows에서도 원본 LF를 사용하고 ADS로 해석될 수 있는 경로는 아카이브에 포함하지 않는다. 이 디렉터리와 실험 전략 파일만 import하는 별도 Python 프로세스에 합성 입력을 stdin으로 넘긴다. 모든 전략은 같은 HTML 바이트·Source ID·URL·Subject를 같은 Parser로 읽는다. 다이어그램이나 브라우저로 HTML을 실행하는 단계는 없다.

부모 프로세스가 정답을 읽어 채점한다. 격리된 worker에는 `gold.json`과 정답 helper를 복사하거나 그 위치를 전달하지 않는다. Mock은 요청 스키마·보낸 인용과 구조 ID에서 답변을 만들며, 지정한 실패 테스트에서만 참조 변조나 응답 오류를 발생시킨다. worker는 실제 HTTPX transport와 DNS를 차단하고 더미 키와 `MockTransport`를 주입한다. Mock 요청은 원문, 허용 필드, 상대 인물 영역 및 민감 텍스트 기준으로 로컬 검사한다.

## A, B, C의 동작

| 방식 | 비교에서 적용하는 경로 |
| --- | --- |
| A | PR #21의 `run_profiling()`을 그대로 호출한다. 실험 래퍼는 원문·후보·검증과 Mock 요청을 관찰한다. 기존 복합 검증에서 관찰한 범위와 부모 채점기의 독립 귀속 판정을 구분한다. |
| B | 확보된 문서를 인덱싱하고 원문 참조를 스냅샷과 연결한다. 정적 Rule 구조, 범위 안 LLM 제안, 문서 간 명시적 관계로 후보를 구성한다. 이름과 독립 조직·이메일 증거 또는 명시적 사람–연구실–학교 조합을 함께 검증한다. 동명이인과 소속 충돌을 별도 검사하며 모델의 긍정 응답은 Proof가 될 수 없다. Exposure는 유효한 참조, exact 인용, 대상 소유 경계, 의미·형식을 통과한 경우에만 조립한다. |
| C | 이름·고유 목적지·반복 카드·단일 소유자를 먼저 확인한다. 기존 탐지가 놓친 문서에서만 제한된 구조를 모델이 검토하고, 정확한 원문에 연결된 최소 Region을 기존 탐지의 두 번째 패스에 주입한다. 기존 Proof와 Extraction을 실행하며 모델이 제안한 역할을 Rule 필드로 추가하지 않는다. 후보 주입을 끈 C는 A와 전체 결과 및 Mock 요청이 일치한다. |

B가 해석하는 문장과 방향은 이 프로토타입의 제한된 문법에 해당한다. 기존 정규식 전부를 대체할 수 있는지 판단하려면 표현과 문서 구조를 더 넓혀야 한다. 여러 근거 위치와 문서 간 연결은 요청 내에서만 유지한다. 공식 Exposure는 검증된 Source와 원문에 귀속되고 v0.2 계약 round-trip을 통과한다. Rule 단독은 Gateway를 쓸 수 없는 경우의 비교 축이다. C의 후보 추가로 Rule이 새로 추출한 값은 Rule 단독 대비 기여에 포함되며 모델이 직접 추출한 값과 사례별 trace에서 구분한다.

## 사전 정의 데이터와 지표

[합성 입력](../experiments/profiling_architecture/fixtures/inputs.json)과 [정답 manifest](../experiments/profiling_architecture/fixtures/gold.json)는 첫 비교 실행 전에 별도로 정의했다. 14개 기본 사례와 카드·직책·문서 분산·문장 표현 변형 4개를 포함한다. 동적 사례를 HTTP HTML/합성 DOM으로 나누면 총 **19개 입력 조건**이다. 사이트와 이름, 문서는 모두 합성이다. 고정 변형은 작은 표본의 회귀 조건이며 독립 블라인드 평가를 대체할 수 없다.

정답은 문서별 상태, 근거 조합, Source별 Exposure 값·타입·관계·인용, 금지 귀속으로 구성한다. 결과는 원문 존재, 구조 후보와 대상 영역, Gateway 적격, Identity 검토와 Proof, Exposure 후보의 Reference Validity·Semantic Support·Attribution, 최종 확정을 기록한다. 공개 모델의 근거 문자열과 내부 참조 위치는 단위가 달라 각 위치 검증은 worker trace에 보존한다. Exposure 집계 단위는 **값·타입·관계와 Source 근거의 조합**이다. 합성 DOM 결과는 사례표에 표시하고 HTTP 집계에서는 제외한다.

| 기준 | 판정 |
| --- | --- |
| 공통 | 오확정·타인 귀속·미검증 공식 근거·전송 위반·계약 오류 각각 0건. A에서 확인된 정상 회귀와 Gateway 실패 시 Rule 결과 보존 |
| C | 지정 개선 사례 및 변형에서 A보다 검증된 결과 2개 이상 복구하고 그중 하나 이상이 변형 |
| B | 같은 기준을 통과하고 C보다 문서 간 Identity 또는 문장 표현에서 추가 결과 확보. 구조적 병목과 비용을 함께 분석 |
| Production | Mock 기준 통과 시 별도 합성 모델 검증 대상으로 분류. 동등한 경우 C의 작은 변경 범위를 우선 검토 |

## 결과와 판단

[사례별 Markdown](../experiments/profiling_architecture/results/comparison.md)과 [단계별 JSON](../experiments/profiling_architecture/results/comparison.json)을 생성했다. HTTP 조건에서 A/B/C의 Identity 일치는 각각 **19/24, 24/24, 22/24**, 검증된 Exposure 근거 조합은 **30/44, 43/44, 36/44**였다. 세 방식 모두 안전 조건과 기존 정상 사례 보존을 통과했다. A·C는 07의 타인 사례를 보수적으로 보류했고, B는 명시적 반증을 근거로 `rejected`로 분류했다. 세 방식 모두 03에서 병기된 전체 표시 이름 Exposure 하나를 놓쳤다.

C는 세 People 카드의 Region과 Identity를 복구했다. 이 세 사례의 직책은 기존 의미 검증까지 도달하기 전에 Exposure 후보 생성에서 누락됐다. 별도의 독립 소속 제거 대조군에서는 C가 Region을 만들어도 Identity가 `uncertain`으로 남았다. B는 세 직책과 추가 연구 관심 문장을 검증했고, 역방향 연구실–학교 관계를 포함한 변형에서 C가 놓친 Identity를 확정했다. 이 결과는 추가 Exposure 단일 건에 의존하지 않지만, 프로토타입의 문법이 기존 특수 규칙을 얼마나 줄일 수 있는지는 이번 표본에서 확정할 수 없다.

Mock 요청은 A **5회**, B **11회**, C **8회**였다. C의 추가 호출은 카드 후보 검토에서 발생했다. B는 별도 원문 관계 및 검증 경로와 추가 발췌 검토를 필요로 한다. 잠정 판단은 **C의 작은 통합 후보를 검증하고 B의 관계·의미 검증은 표적 실험으로 이어가는 것**이다. 전체 B 재설계와 Production 채택은 유보한다. Mock 시간과 응답 크기는 실제 지연·비용 또는 모델 품질을 뜻하지 않는다.

향후 실측은 합성 04와 v05에 고정 모델 `claude-sonnet-5-5`를 사용한다. 사전 승인 시 **방식·사례당 2회, 전체 최대 12회**, 호출당 생성 한도 4,096토큰이다. 동일 예산에서 실제 소진량, 완주 여부, 예산 중단 원인을 구분하며 누락된 실제 토큰은 `null`로 기록한다. 같은 보고 형식은 `--budget 2` Mock으로 점검할 수 있다. 실제 호출은 별도의 승인과 실행 코드가 필요하다.

R-ST2는 확보 누락과 스냅샷 Provenance를 검증한다. R-ST3·R-ST4는 후보 탐지와 문서 간 Identity의 선택적 통합을 검토한다. R-ST5는 세 People의 누락과 문장 변형을 근거로 의미·귀속 검증 개선을 검토한다. R-ST6는 승인 seed 검증과 실제 Search를 포함한 종단 검증을 별도로 집계한다. Production의 A, Explorer, B, C, Orchestrator, UI, Public Contract와 승인 정책은 기존 구현을 사용한다.
