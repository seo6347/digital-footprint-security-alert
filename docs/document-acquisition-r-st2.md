# R-ST2 문서 확보와 Provenance

## R-ST2.1 정적 Provenance

Explorer가 이미 파싱한 HTTP 응답을 `make_http_snapshot()`으로 감싼다. `DocumentSnapshot`은 기존 `ParsedDocument`를 참조하므로 디코딩된 원문을 별도 필드에 복사하지 않는다. nonce와 SHA-256으로 만든 Snapshot ID는 Source·획득 URL·인코딩·표현 종류·부모 ID, 디코딩된 원문, 텍스트와 블록 위치를 함께 검증한다. 이 값은 요청 내 일관성 검사에 사용한다. 외부 원문의 진본성을 보증하는 서명은 아니다.

`check_snapshot_reference()`는 Snapshot·Source·블록·텍스트 ID, 정확한 문자 범위와 엔티티 디코딩 후 인용문을 대조한다. 원문·위치·표현이 다른 Snapshot으로 교체됐거나 인용 범위를 바꾸면 거부한다. 참조 검증은 현재 원문과 인덱스를 다시 해시하므로, 후속 B 통합에서 다수 Evidence를 검증하기 전 요청 내 신뢰 Snapshot 단위 검증 비용을 측정한다.

`explore()`의 선택적 내부 observer가 있는 경우만 성공 문서의 Snapshot을 생성한다. 기본 경로, 문서 전달 개수와 ID, Navigation History, 방문 및 HTTP 계수, 오류 형식은 기존 흐름을 사용한다. Snapshot은 공개 결과에 추가하지 않고 로그에 남기지 않는다. 선언형 JSON-LD 진단은 이번 범위에서 생략했다. 명시적으로 선언된 Person 데이터가 있는 다른 페이지에는 유용할 수 있지만, 보고된 동적 프로필은 일반 스크립트 실행으로 생기며 기존 진단에서 대체 Person 레코드가 확인되지 않았다.

## R-ST2.2 Browser Replay 타당성

**현재 환경에서는 실행 보류, Production Rendering은 No-Go.** 캐시된 Chromium과 headless shell 실행 파일을 확인했다. 프로젝트 Python 환경에는 Playwright와 Selenium이 없었다. 현재 실행 환경에서 WSL 배포 목록 조회는 `Wsl/EnumerateDistros/Service/E_ACCESSDENIED`로 실패했고, Docker·Podman 명령 또는 Windows Sandbox 실행 파일도 확인하지 못했다. 브라우저와 자식 프로세스 전체의 외부 네트워크 차단과 독립적 관찰 경로를 입증할 수 없어 브라우저를 시작하지 않았다. 의존성 설치, 다운로드, 권한·방화벽 변경은 없었다.

합성 HTTP fixture는 `document.createElement()`, `textContent`, `appendChild()`를 포함한다. 기존 정적 Parser에서 이름과 역할이 나오지 않음을 확인했다. 별도로 작성한 post-script HTML에서는 이름과 역할을 파싱해 HTTP와 구별되는 DOM Snapshot에 연결했다. **이것은 합성 DOM Provenance 시험이다.** 실제 스크립트 실행, 동적 콘텐츠 확보, 브라우저 외부 연결 0건, 프로세스·임시 자원 정리는 검증하지 않았다. 합성 검증은 HTML `hidden`과 `aria-hidden`에 한정하며 CSS 가시성과 브라우저 상태는 여전히 검증이 필요하다.

### HTTP 응답 재생의 선행 조건

- `FetchedHTML`은 원본 응답 body bytes, 원래 URL, 실제 final URL, HTTP 상태와 media type·charset을 보존한다. 현재 Fetch 경로는 Content-Type을 media type과 charset으로 분해하며 원래 전체 헤더 집합을 유지하지 않는다. 응답의 CSP와 기타 스크립트 실행에 영향을 주는 보안 헤더를 현재 반환값에서 복구할 수 없다.
- 향후 재생에는 동일한 최종 URL, 원본 bytes, 원래 Content-Type 및 해당 응답의 보안 헤더를 전달하는 내부 캡처가 필요하다. 반복 CSP 헤더, meta CSP, 스크립트 nonce·hash, 인코딩을 보존해야 한다. 세션 쿠키, 자격증명이나 저장 상태는 재생에 포함하지 않는다. 반드시 보존해야 하는 메타데이터나 정책을 재현할 수 없으면 중단한다. CSP 삭제·완화나 외부 리소스 재요청으로 결과를 맞추지 않는다.
- 승인된 별도 테스트 환경에는 사전 설치된 테스트 브라우저와 실행 드라이버, 실행 전부터 브라우저 프로세스 트리 전체에 적용되는 외부 네트워크 격리, 별도의 연결 관찰, 강제 프로세스 정리 수단이 필요하다. 정확한 승인 final URL의 초기 메모리 응답만 제공하고 Service Worker, WebSocket, 추가 Navigation·프레임·팝업·다운로드와 하위 리소스를 차단한다. 요청 가로채기는 OS 격리를 보완한다.
- 합성 재검증에서는 안전한 동적 예제, CSP로 스크립트가 차단된 예제, 외부·범위 밖 리소스와 redirect, 무한 스크립트를 사용한다. 기존 페이지 및 전체 deadline보다 짧은 재생 상한, 입력·DOM 크기 상한, 외부 연결의 독립적 관찰, 강제 종료와 임시 자원 정리를 함께 확인해야 Go로 판단한다. 설치나 관리자 설정이 필요하면 별도 승인을 받는다.

## B 연동과 공개 출처 제약

`make_dom_snapshot()`은 이미 제공된 ParsedDocument를 검증된 부모 HTTP Snapshot에 연결한다. 실제 Source ID와 original·final URL이 같아야 하며, Snapshot ID와 문자 범위는 독립적이다. 같은 인용문과 위치여도 다른 Snapshot의 참조는 거부한다. 실제 Explorer는 정적 문서 한 건을 계속 전달한다. 합성 테스트에서 각 표현을 개별로 기존 ExplorationResult·ProfilingRequest에 전달했고, 같은 Source ID를 중복 전달하면 기존 검증이 거부함을 확인했다.

PR #21의 참조 검사에는 Snapshot ID가 없다. 향후 R-ST3·R-ST4에서는 요청 한 건에서 Source별 선택 표현을 먼저 고정하고 Snapshot ID를 내부 텍스트·속성 참조 및 검증 컨텍스트에 연결해야 한다. 현재 공개 `ExposureSource`의 Source ID와 인용문만으로는 동일 페이지의 HTTP와 DOM 출처를 구별할 수 없다. 공식 DOM Exposure는 출처를 표시할 수 있는 최소 공개 계약과 UI 설계를 팀이 검토한 뒤 판단한다. R-ST2에서 Production B의 Identity·Extraction과 검색·위험 분석은 기존 호출을 사용한다.
