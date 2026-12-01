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
