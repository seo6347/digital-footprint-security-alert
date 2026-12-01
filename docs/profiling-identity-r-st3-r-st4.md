# R-ST3·R-ST4 Production Module B

## Baseline Migration

#24의 `c39095c983fa1473bf1ee06f896c32d3b0c99e8f`에서 #21의 `a7d1b3d7d67be83829fdceb7af8a1876260e8bb4`를 기능별로 이전했다.

| 영역 | 이전 범위 |
| --- | --- |
| Production B | `run_profiling()`, 개인 프로필·News, 기존 Identity·Proof, 원문과 이미지 속성 검사, 추출과 중복 제거, Gateway Adapter 및 승인·제한 |
| Parser와 HTTPS 전송 | 이미지 시작 태그 위치와 승인 Gateway Runner의 POST 연결. 기존 Explorer GET 경로 유지 |
| Live Runner | 승인 Gateway, seed, 로컬 Identity 진단·조직 별칭 및 기존 테스트. #21의 Explorer 전용 링크 진단 연결은 보류 |
| Explorer | #21의 News 우선순위, 뉴스 방문 상한, 큐 및 전용 진단은 보류. B는 기존 Explorer가 확보한 News에 대해 동일한 처리 경로를 가진다. 실제 News 확보 차이는 별도 승인 Live 검증 항목이다. |

LF 체크아웃에서 B·Explorer·오케스트레이션·Contract·Live Runner 오프라인 회귀 1,310건 통과.

## R-ST3 Local Candidate Discovery

`identity_v2._directory_card()`가 원문 이름 링크와 반복 개인 경계를 찾고 `_directory_fields()`가 기존 규칙으로 필드를 해석한다. 인라인 이름 조각과 명시적 한영 병기를 원문 순서로 비교하며 서로 다른 래퍼를 같은 상위 목록 안에서 비교할 수 있다. 링크 관계에는 승인 범위와 유일하게 확보된 final URL이 필요하다. 명시적인 다른 인물 표지와 중첩 소유 경계는 제외하고 해석할 수 없는 역할은 사실로 출력하지 않는다. 후보 발견은 로컬에서 실행한다.

LF 집중 회귀 1,311건 통과.

## R-ST4 Identity Resolution

`pipeline_v2._region_identity()`에서 개인 영역별 관계와 반증을 원문에 연결한다. 명시적인 소속 또는 입력 이메일, 승인 문서의 독립 연구실–대학 관계, 개인 이름 링크와 목적지의 직접 소속을 판정에 사용한다. `identity_v2.proof()`는 필요한 인용을 모두 요구한다. 프로필 연결은 목적지의 원문을 읽고 문서별로 판단하므로 앞서 확정된 상태나 링크 순환을 근거로 삼지 않는다. 동명이인 소속 충돌과 상충하는 로컬 근거는 보류하고, 일관된 명시적 반증은 거절한다. News의 복합 조직·로고 Proof 경로와 Gateway 제한을 유지한다.

LF 집중 회귀 1,313건 통과.

## Static Provenance

`run_profiling()` 입력에서 Source별 HTTP 표현 하나를 등록한다. Snapshot의 nonce와 해시는 Source, 원래 URL과 final URL, 인코딩, 획득 방법과 부모, 디코딩된 HTML, 블록·텍스트·링크 색인을 묶는다. 원래 문서 객체는 복사하지 않는다. 등록 시 전체 검증을 하고 이후 참조는 같은 요청의 고정 문서에서 ID, 정확한 문자 위치와 디코딩 인용을 대조한다. 새 표현은 이전 검증 결과를 사용할 수 없다.

속성이 근거로 쓰이는 문서에 한해 기존 정적 Parser로 태그 위치를 한 번 찾아 재사용한다. 링크 인용은 유일한 원본 `href`와 대응하며 조직 로고는 해당 `img` 시작 태그의 `alt` 및 `src`를 사용한다. 확인할 수 없는 상대 base, 중복 속성, 위치나 문서가 다른 인용은 폐기한다. 태그 인덱스는 요청 내부에 두어 ParsedDocument의 계약 필드를 유지한다. 해시는 이 경계의 표현 일관성을 검증한다. 외부 웹사이트의 진본성이나 인용된 정보의 사실 여부는 별도의 문제다.

LF 집중 회귀 1,317건 통과.

## 오프라인 재생과 결과

아래 명령은 #23의 고정 Git 객체에서 합성 입력, 정답, Mock, 채점기를 읽는다. 사례별 점수와 안전성 검사에만 관찰 코드를 사용하고 신규 구현에서는 실제 `run_profiling()`을 호출한다. Mock은 서비스 내부 Snapshot 컨텍스트 밖에서 원래 규칙을 실행한다. 각 실행은 같은 입력 해시와 사례당 최대 10회 Mock 호출을 사용한다.

```console
python evaluation/module_b/profiling_identity_offline.py --report profiling-replay.json
python -m pytest
git diff --check c39095c HEAD
```

| 비교 | 기존 Identity / Exposure | Holdout Identity / Exposure |
| --- | --- | --- |
| A 및 Baseline Migration · Mock Hybrid | 19/24 · 30/44 | 9/13 · 2/14 |
| A 및 Baseline Migration · Rule-only | 17/24 · 23/44 | 9/13 · 2/14 |
| C0 · Mock Hybrid | 22/24 · 36/44 | 10/13 · 4/14 |
| B0 · Mock Hybrid | 24/24 · 43/44 | 11/13 · 5/14 |
| Production · Mock Hybrid | 24/24 · 39/44 | 11/13 · 5/14 |
| Production · Rule-only | 24/24 · 36/44 | 11/13 · 5/14 |

- Baseline Migration은 26개 조건에서 A의 공개 응답과 모드별 채점을 재현했다. 신규 구현의 대상 후보 Source 수는 기존 19→22개, Holdout 3→6개다. 후보가 있는 Source 중 Mock Hybrid 확정은 전자 12→16개, 후자 1→3개다.
- R-ST3 카드 경계가 `04-role`, `v02-card`, `v04-role`, `h02-split-bilingual`, `h03-role`의 Identity를 복구했다. R-ST4 로컬 Proof는 `05-cross-doc`, `v05-cross-doc`, `10-news`에서 기존 Rule 추출을 열었고 `07-same-name`의 명시적 반증을 처리했다.
- 새롭게 Rule로 확정된 Source에서 기존 추출로 확보한 근거 조합은 기존 13건, Holdout 3건이다. Mock Hybrid는 기존 세트에서 두 번의 Extraction 호출로 Rule-only에 3건을 더했다. Holdout은 Identity 1회, Extraction 0회였다. 두 데이터셋의 Discovery 호출과 예산 중단은 0건이다.
- 26개 조건에서 오확정, 타인 정보 오귀속, 미검증 공식 Evidence, Gateway 전송 위반, 계약 오류, 정상 기능 회귀는 모두 0건이다. LF 전체 pytest 1,909건이 통과했다. 텍스트 파일을 CRLF로 변환한 별도 복제본은 1,908건 통과와 기존 `test_raw_normalized_and_original_offsets` 실패 1건이다. 실제 사이트와 Gateway 호출은 없었다.

## 후속 범위

`h01-layout`은 보이는 개인 앵커의 반복 경계를 입증하지 못했고, `h04-relation`은 현재 Proof가 해석하는 명시적 관계 표현의 범위를 벗어난다. 정적 원문에 대상이 없는 동적 프로필은 보류한다. R-ST5에서는 분할·병기 이름의 출력 근거, 새 직책 및 비정형 문장의 Exposure 후보 생성을 다룬다. B0에는 이 추출 실험이 포함되어 있다.

신규 PR 병합 후 #21의 보류 항목을 팀에서 검토하고 #21 작성자가 대체 PR을 연결한다. 실제 승인 사이트에서의 News 확보 검증은 별도 승인 범위다.
