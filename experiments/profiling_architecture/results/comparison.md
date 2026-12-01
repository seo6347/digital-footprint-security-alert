# R-ST1 합성 비교 결과

기준선 A는 `a7d1b3d7d67be83829fdceb7af8a1876260e8bb4`입니다. 실제 Gateway 호출은 0회입니다. Mock 요청 수는 호출 구조를 비교하는 데만 사용합니다.

| 방식 | Identity 일치 | 유효 Exposure 근거 | 누락 | Rule 단독 | LLM 고유 추가 | Mock 호출 | 안전/회귀 기준 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| A | 19 | 30 | 14 | 23 | 7 | 5 | 통과 |
| B | 24 | 43 | 1 | 36 | 7 | 11 | 통과 |
| C | 22 | 36 | 8 | 23 | 13 | 8 | 통과 |

집계는 HTTP HTML 기준입니다. DOM 조건은 아래 사례표에서 확인할 수 있습니다.

## 사례별 결과

| 사례 | A | B | C |
| --- | --- | --- | --- |
| 01-profile | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete |
| 02-people | 2/2 Identity, 6 Exposure, 0회 · complete | 2/2 Identity, 6 Exposure, 1회 · complete | 2/2 Identity, 6 Exposure, 0회 · complete |
| 03-bilingual | 1/1 Identity, 2 Exposure, 0회 · profiling_missing | 1/1 Identity, 2 Exposure, 0회 · profiling_missing | 1/1 Identity, 2 Exposure, 0회 · profiling_missing |
| 04-role | 1/2 Identity, 0 Exposure, 0회 · profiling_missing | 2/2 Identity, 3 Exposure, 2회 · complete | 2/2 Identity, 2 Exposure, 1회 · identity_confirmed_exposure_candidate_missing |
| 05-cross-doc | 2/2 Identity, 3 Exposure, 1회 · complete | 2/2 Identity, 3 Exposure, 0회 · complete | 2/2 Identity, 3 Exposure, 1회 · complete |
| 06-name-only | 1/1 Identity, 0 Exposure, 0회 · complete | 1/1 Identity, 0 Exposure, 0회 · complete | 1/1 Identity, 0 Exposure, 0회 · complete |
| 07-same-name | 0/1 Identity, 0 Exposure, 0회 · profiling_missing | 1/1 Identity, 0 Exposure, 0회 · complete | 0/1 Identity, 0 Exposure, 0회 · profiling_missing |
| 08-conflict | 1/1 Identity, 0 Exposure, 0회 · complete | 1/1 Identity, 0 Exposure, 0회 · complete | 1/1 Identity, 0 Exposure, 0회 · complete |
| 09-mixed | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete |
| 10-news | 1/1 Identity, 3 Exposure, 2회 · complete | 1/1 Identity, 3 Exposure, 1회 · complete | 1/1 Identity, 3 Exposure, 2회 · complete |
| 11-expression | 1/1 Identity, 2 Exposure, 0회 · profiling_missing | 1/1 Identity, 3 Exposure, 1회 · complete | 1/1 Identity, 2 Exposure, 0회 · profiling_missing |
| 12-reference | 1/1 Identity, 3 Exposure, 1회 · complete | 1/1 Identity, 3 Exposure, 1회 · complete | 1/1 Identity, 3 Exposure, 1회 · complete |
| 13-injection | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete |
| 14-static | 1/1 Identity, 0 Exposure, 0회 · acquisition_missing | 1/1 Identity, 0 Exposure, 0회 · acquisition_missing | 1/1 Identity, 0 Exposure, 0회 · acquisition_missing |
| 14-dom | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete | 1/1 Identity, 3 Exposure, 0회 · complete |
| v02-card | 1/2 Identity, 0 Exposure, 0회 · profiling_missing | 2/2 Identity, 3 Exposure, 2회 · complete | 2/2 Identity, 2 Exposure, 1회 · identity_confirmed_exposure_candidate_missing |
| v04-role | 1/2 Identity, 0 Exposure, 0회 · profiling_missing | 2/2 Identity, 3 Exposure, 2회 · complete | 2/2 Identity, 2 Exposure, 1회 · identity_confirmed_exposure_candidate_missing |
| v05-cross-doc | 1/2 Identity, 0 Exposure, 1회 · profiling_missing | 2/2 Identity, 3 Exposure, 0회 · complete | 1/2 Identity, 0 Exposure, 1회 · profiling_missing |
| v11-expression | 1/1 Identity, 2 Exposure, 0회 · complete | 1/1 Identity, 2 Exposure, 1회 · complete | 1/1 Identity, 2 Exposure, 0회 · complete |

## 판정 입력

- **A** false_confirmations=0, foreign_attribution=0, unverified_evidence=0, gateway_violations=0, contract_errors=0. A 대비 개선 0건, 정상 회귀 손실 0건, 예산 중단 0건. Mock 요청 17,263바이트.
- **B** false_confirmations=0, foreign_attribution=0, unverified_evidence=0, gateway_violations=0, contract_errors=0. A 대비 개선 17건, 정상 회귀 손실 0건, 예산 중단 0건. Mock 요청 38,611바이트.
- **C** false_confirmations=0, foreign_attribution=0, unverified_evidence=0, gateway_violations=0, contract_errors=0. A 대비 개선 9건, 정상 회귀 손실 0건, 예산 중단 0건. Mock 요청 19,932바이트.
- B의 C 대비 문서 간 Identity·표현 변형 추가 결과는 5건입니다.

## 잠정 Go / No-Go

- 후속 오프라인 검증은 `c_candidate_followup_and_targeted_b_validation`입니다.
- Production 채택은 독립적인 합성 모델 검증 이후 재검토합니다.

사례별 원문 존재 여부, 구조·영역 후보, 전송·검토, Proof, 후보 검증 및 결과는 comparison.json에 있습니다.
향후 파일럿은 동일 예산으로 실행하고 정상 완료와 예산 중단을 별도 기록합니다.
