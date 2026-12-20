# DFSA 평가 및 검증 기록

## v0.3 최종 검증

| 기록 | 실행 기준과 해석 |
| --- | --- |
| [PR #53 오프라인 회귀](https://github.com/seo6347/digital-footprint-security-alert/pull/53) | 최종 병합 기준선은 `4530b690674f2f6673f01277c8eb2d048f319175`다. PR 후보 Git 트리에서 외부 네트워크와 실제 서비스 환경변수를 차단해 **3,201건 통과, 1건 건너뜀**을 기록했다. |
| [v0.3 오프라인 E2E 및 계약 검증](../tests/e2e/README.md#v03-오프라인-검증) | 합성 입력과 Mock 호출로 인증·탐색·귀속·Hybrid 검증 및 Rule fallback을 확인한다. 실제 모델의 정확도는 이 실행으로 측정하지 않는다. |
| [최종 ADSL 실환경 검증](https://github.com/seo6347/digital-footprint-security-alert/pull/53) | 팀은 ADSL 실환경에서 이메일 인증, 공개 정보 탐색, 정보 귀속 검증, Module B·C의 Hybrid 분석, 최종 결과 표시가 정상적으로 동작하는 것을 확인했다. 이 실환경 검증은 해당 연구실에서의 기능 동작을 확인한 기록이다. 실행 커밋과 단계별 수치는 공개 기록에서 확인되지 않아 정보 추출 정확도나 다른 연구실에서의 성능은 집계하지 않는다. |

## 개발 단계별 평가 이력

- [R-ST1 합성 비교](../experiments/profiling_architecture/results/comparison.md)는 고정 기준선 `a7d1b3d7d67be83829fdceb7af8a1876260e8bb4`에 대한 규칙과 Mock Gateway 후보 비교를 기록한다. 실제 Gateway 호출은 0회다.
- [R-ST3·R-ST4 오프라인 재생](../docs/profiling-identity-r-st3-r-st4.md#오프라인-재생과-결과)은 합성 입력, 고정 Git 객체, Mock, 근거 채점의 재현 범위를 기록한다.
- [ST3 학교 LLM 합성 파일럿](../docs/legacy-execution-guide.md#st3-학교-llm-합성-파일럿-v4)은 합성 Identity·Extraction 입력, 채점 규칙과 실행 명령의 개발 기록이다.
- [v0.3 ST4 동일 원문 검증](../tests/e2e/README.md#v03-st4-동일-원문-검증)은 고정 SHA와 같은 Snapshot을 이용하는 Rule-only B→C 비교 절차다. 관측 시 승인된 실제 사이트를 사용하며 최종 이메일 인증·Hybrid 검증과 실행 범위가 다르다.

## v0.1·v0.2 평가 개발 이력

이 디렉터리는 v0.1의 Module별·E2E Evaluation 준비 기록이다. 당시 Dataset, Metric,
평가 코드와 절차는 확정되지 않았으며 폴더만 마련했다. [v0.1 팀 개발 명세서 §39](../docs/team-development-spec-v0.1.md)

v0.2에서는 별도 정량 Evaluation을 수행하지 않는다. 합성 fixture 기반 기능·회귀 검증과
별도 승인하에 수행하는 Live E2E를 적용한다. [v0.2 팀 개발 명세서 §13](../docs/team-development-spec-v0.2.md#13-테스트-및-definition-of-done)

## v0.1 평가 준비 당시 목적과 담당

| 위치 | 목적 | 담당 |
| --- | --- | --- |
| `module_a/` | 검색·수집 결과의 품질 평가 | Module A 정유채 |
| `module_b/` | 동일인 검증·Exposure 추출 결과의 품질 평가 | Module B 서동균 |
| `module_c/` | Risk 분석·설명·대응 방안 결과의 품질 평가 | Module C 강영림 |
| `e2e/` | 전체 Pipeline 결과의 품질 평가 | 팀 공동 협의; 단독 Owner는 미확정 |

## tests와의 차이

- `tests/contract/`: Public Contract의 구조·타입·validation 회귀 검증.
- `tests/modules/`: 각 Module의 동작·오류 처리 회귀 검증.
- `tests/integration/`: Orchestrator 호출 흐름·상태·결과 조합 검증.
- `evaluation/`: v0.1에서 별도 품질 평가를 위해 마련한 위치.

pytest는 기능과 동작의 회귀를 검증한다. `RiskPath.evaluation`은 v0.1 Contract의
응답 필드이며 이 폴더의 Dataset / Metric 설계와 구분한다.

## v0.1 당시 미결 사항

Module A/B/C 및 E2E Evaluation의 Dataset, Metric, 절차, 정량 평가 기준과 E2E 단독 담당자는 당시 미확정이었다. 팀 협의에서 확정하기 전에는 지표, threshold, 점수 및 평가 실행 명령을 정하지 않기로 했다.

## 데이터와 API Key

- API Key는 코드·Dataset·평가 결과에 넣지 않고 환경변수 또는 Git에서 제외된 `.env`로 관리한다.
- 개인정보·원문 수집 데이터·민감 로그를 commit하지 않는다. 공유 자료는 합성 또는 비식별 자료를 우선한다.
- 향후 평가 산출물 추가 전 민감 정보와 비밀값 포함 여부를 확인하고 필요한 제외 설정을 검토한다.
