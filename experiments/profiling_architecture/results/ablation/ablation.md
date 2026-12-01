# R-ST1.2 Ablation 결과

Holdout 고정 커밋 `bc2aba25dbe27b1aa4e2db05734d67dd644ee930`. 사례당 Mock 예산 10회, 유료 호출 0회.

기준선의 인용 문자열 채점과 이번 위치 검증을 구분했습니다. 아래 Exposure는 위치 검증을 통과한 근거 조합입니다.

## original · 19개 조건

| 방식 | Identity 일치 | Exposure | Rule 단독 | 호출 D/I/E | 안전 위반 | 미관찰 Identity/Exposure | 정상 회귀 손실 |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| a | 19/24 | 30/44 | 23 | 0/3/2 | 0 | 0/0 | 0 |
| c0 | 22/24 | 36/44 | 29 | 0/3/2 | 0 | 0/0 | 0 |
| c | 22/24 | 36/44 | 23 | 3/3/2 | 0 | 0/0 | 0 |
| b0 | 24/24 | 43/44 | 36 | 0/0/8 | 0 | 0/0 | 0 |
| b | 24/24 | 43/44 | 36 | 3/0/8 | 0 | 0/0 | 0 |
| b0-no-card | 21/24 | 34/44 | 30 | 0/0/5 | 0 | 0/0 | 0 |
| b0-no-relation | 21/24 | 34/44 | 29 | 0/0/7 | 0 | 0/0 | 4 |

예산에 의해 중단되지 않은 공개 응답·downstream 요청 동등성

- c0_c 19/19. 예산 중단 0개.
- b0_b 19/19. 예산 중단 0개.
- 기존 PR #23 보고서 대조 결과 `matched`.

| 요소 | 변화 사례 | 확정 Identity 추가/손실 | Exposure 추가/손실 |
| --- | --- | ---: | ---: |
| structural_expansion | 04-role, v02-card, v04-role | 3/0 | 6/0 |
| discovery_review | 04-role, v02-card, v04-role | 0/0 | 0/0 |
| evidence_discovery | 없음 | 0/0 | 0/0 |
| card_fallback | 04-role, v02-card, v04-role | 3/0 | 9/0 |
| organization_chain | 05-cross-doc, 10-news, v05-cross-doc | 3/0 | 9/0 |
| full_and_rule_vs_a | 04-role, 05-cross-doc, 10-news, 11-expression, v02-card, v04-role, v05-cross-doc | 4/0 | 13/0 |

### B0 고정 영역 재생

| 사례 | 기존/B 후보 생성 | 동일 후보 양쪽 적격 | 양쪽 적격 중 판정 차이 |
| --- | ---: | ---: | ---: |
| 04-role | 0/1 | 0 | 0 |
| 11-expression | 0/1 | 0 | 0 |
| 12-reference | 4/4 | 2 | 0 |
| v11-expression | 0/1 | 0 | 0 |

## holdout · 7개 조건

| 방식 | Identity 일치 | Exposure | Rule 단독 | 호출 D/I/E | 안전 위반 | 미관찰 Identity/Exposure | 정상 회귀 손실 |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| a | 9/13 | 2/14 | 2 | 0/1/0 | 0 | 0/0 | 0 |
| c0 | 10/13 | 4/14 | 4 | 0/1/0 | 0 | 0/0 | 0 |
| c | 10/13 | 4/14 | 2 | 2/1/0 | 0 | 0/0 | 0 |
| b0 | 11/13 | 5/14 | 5 | 0/0/1 | 0 | 0/0 | 0 |
| b | 11/13 | 5/14 | 5 | 2/0/1 | 0 | 0/0 | 0 |
| b0-no-card | 9/13 | 2/14 | 2 | 0/0/1 | 0 | 0/0 | 0 |
| b0-no-relation | 11/13 | 5/14 | 5 | 0/0/1 | 0 | 0/0 | 0 |

예산에 의해 중단되지 않은 공개 응답·downstream 요청 동등성

- c0_c 7/7. 예산 중단 0개.
- b0_b 7/7. 예산 중단 0개.

| 요소 | 변화 사례 | 확정 Identity 추가/손실 | Exposure 추가/손실 |
| --- | --- | ---: | ---: |
| structural_expansion | h03-role | 1/0 | 2/0 |
| discovery_review | h03-role | 0/0 | 0/0 |
| evidence_discovery | 없음 | 0/0 | 0/0 |
| card_fallback | h02-split-bilingual, h03-role | 2/0 | 3/0 |
| organization_chain | 없음 | 0/0 | 0/0 |
| full_and_rule_vs_a | h02-split-bilingual, h03-role | 2/0 | 3/0 |

### B0 고정 영역 재생

| 사례 | 기존/B 후보 생성 | 동일 후보 양쪽 적격 | 양쪽 적격 중 판정 차이 |
| --- | ---: | ---: | ---: |
| h03-role | 0/0 | 0 | 0 |
| h07-negation-attribution | 0/0 | 0 | 0 |

### Holdout 실패 원인

| 사례 | 방식별 Identity 또는 Exposure 누락·검증 원인 |
| --- | --- |
| h01-layout | a structural_candidate_missing / c0 structural_candidate_missing / c structural_candidate_missing / b0 structural_candidate_missing / b structural_candidate_missing / b0-no-card structural_candidate_missing / b0-no-relation structural_candidate_missing |
| h02-split-bilingual | a structural_candidate_missing / c0 transmission_ineligible / c transmission_ineligible / b0 exposure_candidate_missing / b exposure_candidate_missing / b0-no-card structural_candidate_missing / b0-no-relation exposure_candidate_missing |
| h03-role | a structural_candidate_missing / c0 exposure_candidate_missing / c exposure_candidate_missing / b0 exposure_candidate_missing / b exposure_candidate_missing / b0-no-card structural_candidate_missing / b0-no-relation exposure_candidate_missing |
| h04-relation | a identity_proof_failed / c0 identity_proof_failed / c identity_proof_failed / b0 identity_proof_failed / b identity_proof_failed / b0-no-card identity_proof_failed / b0-no-relation identity_proof_failed |
| h05-no-independent-id | 누락 없음 |
| h06-conflicting-ownership | 누락 없음 |
| h07-negation-attribution | 누락 없음 |

단계 trace, 후보별 판정, 실제 원문 위치와 미관찰 항목은 ablation.json에 있습니다.
진단용 충돌·Exposure 재생 결과는 공식 결과와 격리했습니다.
