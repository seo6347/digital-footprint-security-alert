# DFSA — Digital Footprint Security Alert

DFSA는 사용자의 공개된 디지털 발자국을 모으고 구조화하여, 여러 정보의 조합이 만들 수 있는 사회공학적 위험과 대응 방안을 설명하는 서비스를 개발하는 팀 프로젝트입니다. 2026학년도 2학기 오픈소스기초설계 수업에서 진행하며, v0.1은 대학교 연구실 구성원이 자신의 공개 정보를 점검하는 상황을 대상으로 합니다.

개발 목표는 공개 정보 검색, 동일인 검증과 근거 보존, 노출 정보 조합에 따른 위험 분석, 이해하기 쉬운 결과 제공입니다. 분석 결과는 실제 공격 성공 확률을 뜻하지 않습니다. 실제 피싱 메일 전송이나 비공개 정보 수집은 제공하지 않으며, 지속 모니터링·알림은 향후 확장 대상입니다.

## 현재 개발 상태

v0.2 공통 Contract, 네 단계 Orchestrator, 합성 Mock이 준비되어 각 담당자가 독립적으로 개발할 수 있다. v0.1 실제 모듈과 Offline E2E는 기존 동작의 회귀 검증에 사용한다. 실제 검색부터 공개 정보 확인까지의 Live E2E 성공은 아직 확인되지 않았다.

v0.2 개발은 [중앙 개발 명세](docs/team-development-spec-v0.2.md)를 기준으로 한다. Contract Freeze는 [PR #14](https://github.com/seo6347/digital-footprint-security-alert/pull/14)의 팀 승인과 `main` 병합 시 적용한다.

| 영역 | v0.2 구현 상태 및 후속 범위 |
| --- | --- |
| Search | 이름·학교 기반 v0.2 SerpApi 검색 및 예비 관련성 판단 구현 |
| Page Explorer | 승인 범위 내 다중 페이지 탐색, robots 확인, 원문·탐색 이력 보존 구현 |
| Profiling | Explorer 문서의 대상 영역 탐지, Rule + 학교 LLM 동일인 판정, 검증된 Exposure 생성 구현 |
| Analysis | Profile·Graph·교육 사례·대응 방안 Contract 구현. 생성 로직은 후속 |
| Orchestrator | 검색·탐색·Profiling·Analysis 호출 제어, 실행 시간, DFSAResult 구현 |
| Web UI | 합성 DFSAResult 제공. UI 및 API 연결은 후속 |

본인 또는 동의한 대상의 승인된 로컬 시연을 목표로 하며, 실제 피싱 메시지 생성·발송 및 무관한 제3자 개인정보 수집은 제외한다. v0.2에서는 필요에 따라 외부 라이브러리를 활용하고 별도 정량적 Evaluation은 요구하지 않는다.

## Repository 구조

```text
DFSA/
├── AGENTS.md
├── README.md
├── CONTRIBUTING.md
├── requirements.txt
├── pytest.ini
├── docs/
│   ├── team-development-spec-v0.1.md  # 기존 구현/이력
│   └── team-development-spec-v0.2.md  # 신규 개발 명세
├── src/dfsa/
│   ├── _documents.py                # Explorer와 Module B의 공유 내부 문서 자료형
│   ├── contracts/                   # v0.2 공통 Pydantic Contract
│   ├── _v01/                        # 임시 v0.1 계약 및 Orchestrator
│   ├── service/
│   │   └── orchestrator.py          # Pipeline 실행·결과 조합
│   └── modules/                     # 담당자별 구현 및 기존 v0.1 로직
│       ├── search/                  # Module A
│       ├── explorer/                # Page Explorer 문서 확보
│       ├── profiling/               # Module B
│       └── risk/                    # Module C
├── tests/
│   ├── contract/
│   ├── integration/
│   ├── fixtures/v02/                # 단계별 합성 Mock과 UI JSON
│   ├── legacy/                      # v0.1 계약·Orchestrator 회귀 검증
│   ├── e2e/                         # v0.1 실제 모듈 회귀 및 v0.1·v0.2 Live runner
│   └── modules/                     # Module별 테스트
│       ├── search/
│       ├── explorer/                # Fetch, URL Policy, Parsing 회귀 테스트
│       ├── profiling/
│       └── risk/
└── evaluation/                      # v0.1 평가 준비 이력
    ├── README.md
    ├── module_a/
    ├── module_b/
    ├── module_c/
    └── e2e/
```

## 개발 환경 및 설치

Python **3.12**, Pydantic **v2**, pytest를 사용합니다. 공통 의존성은 root [requirements.txt](requirements.txt)에서 관리합니다.

Repository root에서 다음을 실행합니다. 아래 예시는 Windows PowerShell 기준입니다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

가상환경을 활성화하지 않으면 아래 명령의 `python` 대신 `.\.venv\Scripts\python.exe`를 사용할 수 있습니다.

## 테스트 실행

가상환경을 활성화한 뒤 Repository root에서 실행합니다.

```powershell
# 전체 테스트
python -m pytest

# Contract validation 테스트
python -m pytest tests/contract

# Orchestrator Mock Integration Test
python -m pytest tests/integration
```

v0.2 Integration 테스트는 Contract를 만족하는 합성 Mock을 사용합니다. `pytest.ini`는 테스트 실행 시 `src`를 import 경로에 추가합니다. `tests/legacy/`와 `tests/e2e/`의 기존 v0.1 회귀 테스트는 전체 실행에서 계속 검증합니다.

## v0.2 Orchestrator 사용 및 Module 연결

pytest 밖에서 직접 Python 코드를 실행하려면 Repository root에서 `src`를 import 경로에 포함합니다.

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
```

`dfsa.service.run_pipeline(Subject) -> DFSAResult`가 공개 실행 진입점입니다. 요청·응답 모델은 `dfsa.contracts`에서 가져옵니다. 아래 함수를 연결할 때 애플리케이션 시작 시 `dfsa.service.orchestrator`의 같은 이름에 연결합니다.

| 담당 | Public Interface | 구현 파일 / Python 모듈 |
| --- | --- | --- |
| A · 정유채 | `run_search(SearchRequest) -> SearchResponse` | `src/dfsa/modules/search/runner_v2.py` · `dfsa.modules.search.runner_v2` |
| Explorer · 서동균 | `run_exploration(ExplorationRequest) -> ExplorationResult` | `src/dfsa/modules/explorer/runner.py` · `dfsa.modules.explorer.runner` |
| B · 서동균 | `run_profiling(ProfilingRequest) -> ProfilingResponse` | `src/dfsa/modules/profiling/pipeline_v2.py` · `dfsa.modules.profiling.pipeline_v2` |
| C · 강영림 | `run_analysis(AnalysisRequest) -> AnalysisResponse` | `src/dfsa/modules/risk/analysis.py` · `dfsa.modules.risk.analysis` |

연결은 첫 요청 전에 수행합니다. 실행할 단계가 미연결이면 오류가 발생합니다. 저장소 루트에서 아래 예시를 실행하면 합성 Mock만으로 네 단계를 검증할 수 있습니다.

```python
from runpy import run_path
from unittest.mock import patch

from dfsa.service import orchestrator, run_pipeline

fixtures = run_path("tests/fixtures/v02/stages.py")
with patch.multiple(orchestrator, **fixtures["mock_handlers"]("success")):
    result = run_pipeline(fixtures["SUBJECT"])
print(result.model_dump_json(indent=2))
```

`stage_requests()`와 `stage_responses()`는 A → Explorer → B → C 순서의 합성 객체를 반환합니다. Explorer 응답과 B 요청의 내부 문서는 Python 객체로 전달합니다. UI는 아래 JSON을 독립적으로 사용할 수 있습니다. 시간 값은 UI 개발용 합성 예시입니다.

| [UI fixture](tests/fixtures/v02/ui) | 시나리오 |
| --- | --- |
| `success.json` | 네 단계와 8개 결과물이 채워진 정상 흐름 |
| `partial_success.json` | C 실패, 검색·탐색·Exposure 결과 보존 |
| `failed.json` | A 실패, 후속 단계 미실행 |
| `zero.json` | A 정상 0건, 후속 단계 미실행 |

`dfsa._v01`은 기존 실행 및 회귀 검증을 위한 임시 영역입니다. 신규 v0.2 개발은 공개 v0.2 진입점을 사용합니다. 전체 모듈의 v0.2 전환과 회귀 검증 이후 레거시 영역 제거를 검토합니다.

## v0.2 단계별 Live 검증

팀이 대상자의 동의와 사이트·외부 서비스 사용을 승인한 로컬 시연에서만 실행합니다. 승인된 대상의 `name`, `organization`, 선택 `email` JSON은 `DFSA_V02_LIVE_SUBJECT_JSON`에, 검색 키는 기존 `SERPAPI_API_KEY`에 설정합니다. 실제 값은 명령줄이나 저장소 파일에 넣지 않습니다.

```powershell
python tests/e2e/live_v02.py --until search --live --consent-confirmed --scope-approved
python tests/e2e/live_v02.py --until exploration --details --live --consent-confirmed --scope-approved --robots-approved --site-url https://approved.example.org/research/
```

`--until`은 `search`, `exploration`, `profiling`, `analysis` 중 하나입니다. 위 연결 표의 실제 callable을 단계가 필요해질 때 불러옵니다. `analysis`는 전체 Orchestrator를 실행합니다. 중간 단계에서 멈출 때도 같은 Orchestrator의 응답 및 참조 검증을 적용합니다. 미연결 단계에서는 `not_connected`와 필요한 callable을 표시합니다. 정상 0건 등으로 후속 단계 입력이 없으면 `not_started`를 유지합니다.

검색은 승인된 SerpApi에 1회 요청합니다. 실행기는 Module A의 검색어, 요청 파라미터 및 응답을 그대로 전달하므로 승인 사이트 밖의 URL도 검색 결과에서 확인할 수 있습니다.

`DFSA_SERPAPI_NO_CACHE`는 v0.1과 v0.2가 공유하는 SerpApi 캐시 우회 설정입니다. 기본값은 비활성화입니다. 미설정, 빈 값, `0`, `false`는 기존 캐시 정책을 유지하고, `1`과 `true`는 요청에 `no_cache=true`를 추가합니다. 대소문자와 앞뒤 공백은 무시하며, 다른 값은 HTTP 요청 전에 설정 오류로 처리합니다.

```powershell
# 캐시 우회 활성화
$env:DFSA_SERPAPI_NO_CACHE = '1'

# 캐시 우회 비활성화
$env:DFSA_SERPAPI_NO_CACHE = '0'
```

캐시를 우회하면 캐시를 재사용할 때보다 API 사용량과 응답 시간이 증가할 수 있습니다. 새로 검색해도 특정 페이지가 반환되거나 원하는 순위에 표시된다는 보장은 없습니다.

`--site-url`은 Explorer 이후를 실행할 때 필요합니다. 정확한 HTTPS 호스트의 한 페이지를 지정하고, 경로가 `/`로 끝나면 해당 하위 경로를 포함합니다. 호스트만 지정하면 전체 호스트가 범위가 되며, 승인에는 해당 경로에 필요한 쿼리 변형도 포함됩니다. Explorer가 각 HTTP hop에서 이 범위를 확인하고 공개 DNS 검증, IP 고정 및 원래 호스트의 TLS 검증을 수행합니다. 같은 호스트의 정확한 `/robots.txt`는 별도 승인을 받고 `--robots-approved`로 확인합니다. 확인 불가 또는 redirect된 robots 규칙을 근거로 페이지 요청을 허용하지 않습니다.

Production은 `DFSA_V02_EXPLORER_SCOPE`와 동의·승인 확인 후 설정한 `DFSA_V02_EXPLORER_ROBOTS_APPROVED=1`을 사용합니다. Live Runner는 같은 접근 정책과 HTTPS Transport를 호출합니다. 깊이 3, 페이지 접근 시도 30개, robots 및 redirect를 포함한 HTTP 요청 40회, HTML 2 MiB를 적용합니다. 결과의 방문 수는 요청이 확인된 고유 source ID 수이고, Live 보고서는 HTML 요청과 robots 요청을 따로 표시합니다. 첫 확보 문서와 탐색 경로는 별도로 관리합니다.

실제 요청 후 이미 확보한 URL로 redirect되면 `blocked`(`duplicate_redirect`)로 기록하고 시작 URL의 source ID를 방문 수에 포함합니다. 확보 문서는 한 건만 유지합니다. 이미 확인한 경로를 다시 발견하면 `skipped`로 기록하고 HTTP 요청을 보내지 않습니다.

페이지 단위 10초와 전체 90초 한도를 사용합니다. Explorer는 DNS 결과 대기에 남은 시간을 적용하고 HTTPS 응답 읽기가 지연되면 연결을 종료합니다. 이미 실행 중인 OS DNS 조회나 파서 호출은 즉시 중단할 수 없지만, 기한이 지난 응답은 결과에 포함하지 않으며 후속 요청을 시작하지 않습니다.

A는 기존 `SerpApiProvider`를 사용합니다. Explorer는 승인된 검색 결과를 seed로 사용하며 `uncertain`도 탐색 후보가 됩니다. 링크의 접근 범위와 관련성은 별도로 확인하고 대상의 이름과 조직 문맥을 우선합니다. 개별 프로필은 대상과 연결되는 근거가 있는 링크를 따릅니다. B는 승인된 요청에서 확인이 필요한 문맥만 학교 Gateway로 보냅니다.

기본 JSON은 단계별 상태·시간·건수·분류 및 안전한 오류 코드만 보여줍니다. 실제 내용을 보려면 로컬 터미널에서 `--details`를 지정합니다. 검색어·URL, 탐색 이력, Exposure·Evidence와 C의 분석 결과에 동의 대상의 정보가 포함될 수 있습니다. 상세 출력은 터미널에서만 제공하며 API 키와 URL 자격 증명을 가리고 원문 HTML은 제외합니다. 예외는 발생 단계, 진단 코드, 검증 오류 유형이나 HTTP 상태만 표시합니다.

Explorer 상세 출력의 `document_summaries`에는 확보한 문서별 `source_id`, `original_url`, `final_url`, 제목, 인코딩과 파싱된 텍스트·링크 개수가 표시됩니다.

종료 코드는 정상 실행 또는 정상 0건 0, 실행·정책 오류나 부분 성공 1, 승인·설정 오류 또는 미연결 2입니다.

실제 네트워크를 사용하지 않는 실행기 회귀 검증은 `python -m pytest tests/e2e/test_live_v02.py`로 실행합니다.

## ST4·ST5 Hybrid Profiling 검증

B는 Explorer가 전달한 문서에서 대상 이름이 있는 위치와 개인 프로필 범위를 각각 확인합니다. 같은 개인 프로필로 확인된 하위 블록의 필드를 사용하며, 여러 문서의 별칭과 소속 연결은 각 원문을 검증합니다. 공개 Exposure는 대상 사실을 직접 뒷받침하는 확정 문서의 인용을 포함합니다. 명확한 필드는 로컬 규칙으로 처리하고, 모델이 생성한 문맥 기반 후보에도 같은 범위·인용·의미 검사를 적용합니다. 혼합 소유 문맥과 근거가 모호한 자유 서술은 제외될 수 있습니다.

Gateway에 보낼 텍스트는 대상이 직접 명시된 문장 또는 독립 개인 프로필의 자체 소개와 인접한 절 제목·본문에서 고릅니다. 독립 프로필에는 개인 프로필 구조 표지와 확정된 대상이 필요하며, 이웃 인물이나 프로필 밖의 실질적인 본문이 있으면 생략된 주어를 대상에게 연결하지 않습니다. 연락처·제3자·공용 및 혼합 귀속 문맥을 제외하며 전송한 원문의 좌표와 표기를 유지합니다. 동일인 검증은 기존처럼 명확한 일치·불일치를 Rule에서 처리하고, 나머지는 이름·별칭과 독립적인 식별 근거의 연결을 실제 인용으로 확인합니다.

| Exposure | Rule 지원 | LLM 후보 검증 |
| --- | --- | --- |
| `identity/name`, `contact/email`, `account` | 이름 앵커, 명시 이메일과 연결된 공개 계정의 형식·귀속 확인 | 결정적인 Rule 검증 사용 |
| `identity/role` | 명시 직책 필드 | 독립 프로필의 직접 자기소개에 표시된 지원 직책. 학위 준비 문구에서 직책을 추정하지 않음 |
| `affiliation` | 명시 소속 필드와 대학·연구실·일반 기관 구분 | 명시 재학·재직·소속 표현의 실제 기관명. 페이지 도메인과 단순 방문은 소속 근거에서 제외 |
| `activity` | 명시 활동·논문·프로젝트 필드 | 직접 활동 서술 또는 같은 절의 제목과 인용된 활동·논문명 |
| `interest` | 명시 연구 관심 필드 | 긍정적인 대상 연구 소개의 주제·목록 또는 같은 절의 연구 제목과 본문 항목 |
| `temporal` | 명시 기간 필드와 형식 | 활동과 직접 연결된 시작 연도 등 지원하는 시간 표현. 날짜 합성·보간 제외 |
| `relationship/advisor` | 명시 학술 지도 필드 | 추론 후보 제외. 단순 직장 감독이나 공저자 관계는 학술 지도 근거에서 제외 |

후보는 실제 전송한 인용에서 값과 유형을 함께 뒷받침해야 합니다. 절 제목으로 유형을 확인할 때 제목과 본문을 모두 인용해야 합니다. 명백한 부정이나 상충 표현은 제외합니다. 소유자가 모호한 공유 페이지의 자기소개, 해석이 필요한 자유 서술·대명사 연결, 원문에 없는 요약·번역 값은 현재 검증 범위에 포함되지 않습니다. 이 검사는 일반 자연어의 의미를 완전히 판정하지 못하므로 검증 근거가 부족한 후보를 폐기합니다.

기본 모델은 두 작업 모두 `claude-sonnet-5-5`입니다. `DFSA_LLM_IDENTITY_MODEL`과 `DFSA_LLM_EXTRACTION_MODEL`을 작업별로 지정할 수 있으며, 미지정 시 `DFSA_LLM_MODEL`과 기본 모델을 순서대로 사용합니다. 한 세션에서 Identity 최대 6회, Extraction 최대 4회이며 호출당 20초, 전체 90초입니다. Identity 호출은 처음 65초에 제한합니다. Gateway 오류는 단계별 오류 코드로 기록하며 이미 검증된 결과를 보존합니다.

기존 ADSL 범위 안에서 대상자의 Gateway 전송 동의, 제3자 정보 제외 범위와 학교의 데이터 처리·보존 조건을 검토한 뒤 직접 실행합니다. `DFSA_V02_EXPLORER_SCOPE`에는 기존 승인 HTTPS 범위를 설정합니다. `DFSA_V02_LIVE_SUBJECT_JSON`, `SERPAPI_API_KEY`, `DFSA_LLM_API_KEY`는 로컬 환경변수로 설정합니다.

```powershell
python tests/e2e/live_v02.py --until profiling --live --consent-confirmed --scope-approved --robots-approved --gateway-approved --site-url "$env:DFSA_V02_EXPLORER_SCOPE"
```

Gateway 승인이 빠지면 검색 전에 중단합니다. 입력 이메일은 로컬 동일인 판단에 사용합니다. 기본 Profiling 보고서에는 문서별 상태, Rule·LLM 판정 수, 호출 수·시간·토큰, 추출 후보·검증 수, Exposure 유형별 건수, 안전한 제외 코드가 포함됩니다. 실제 값·인용은 승인된 로컬 터미널에서만 `--details`로 확인합니다.

### Gateway 없는 Identity 사전 진단

대상과 사이트가 승인된 로컬 환경에서 아래 명령으로 검색과 탐색을 수행한 뒤 B의 Identity 전처리만 확인할 수 있습니다. Gateway 키와 Gateway 승인은 필요하지 않습니다. 이 모드는 Gateway 세션을 열지 않으며 Exposure 추출을 생략합니다. 사이트 접근과 검색 제공자의 기존 승인 절차는 적용됩니다.

```powershell
python tests/e2e/live_v02.py --until profiling --live --consent-confirmed --scope-approved --robots-approved --identity-diagnostics-only --site-url "$env:DFSA_V02_EXPLORER_SCOPE"
```

조직명 표기 차이를 검증할 때는 확인한 표현을 `DFSA_V02_VERIFIED_ORGANIZATION_ALIASES_JSON`에 JSON 문자열 배열로 설정합니다. Module B에서만 비교에 사용하며, 원본 Subject와 Module A 검색어는 그대로 사용합니다. 별칭 설정은 진단과 Gateway 요청에서 제외합니다. 개인의 소속은 별도의 원문 근거가 필요합니다.

Identity 요약에서 전체 Region, 대상 일치·비일치 Region, 비일치 이름 후보의 유형, 유입 링크 후보 수, 별칭 적용·일치 여부를 확인할 수 있습니다. 하나의 검증된 이름 표시 링크가 연결한 문서에서 명시적으로 귀속된 원문 블록이나 필드의 근거가 검증되면 해당 범위에서만 Exposure를 생성합니다.

Explorer의 `link_diagnostics`는 문서 번호별 링크 판정과 탐색 결과를 집계합니다. 특정 게시글의 경로를 확인하려면 승인된 로컬 환경의 `DFSA_V02_EXPLORER_DIAGNOSTIC_URL`에 해당 링크의 절대 URL을 설정합니다. 일치하는 링크의 `watched_*` 집계만 출력합니다. 이 설정은 탐색 대상을 추가하거나 URL 정책을 바꾸지 않습니다. 대상명이 없는 News 목록은 명시적인 구성원 관련 단서가 있는 게시 항목에서만 최대 두 건을 추가로 검토합니다.

`stages.profiling.output.diagnostics.identity_documents`에서 문서의 처리 순번, 대상 이름 발견 여부, 앵커 및 후보 영역 수, 검토에 쓸 수 있는 원문 단위 수와 고정 원인 코드를 확인합니다. 예를 들어 `target_anchor_not_found`는 본문에서는 이름을 찾았지만 개인 앵커로 인정된 블록을 찾지 못했다는 뜻입니다. `insufficient_independent_evidence`는 적격 앵커 이후 독립 식별 맥락이 부족했고, `unsafe_review_context`는 관련 맥락이 전송 필터를 통과하지 못했다는 뜻입니다. `llm_review_eligible`와 `gateway_disabled_for_diagnostics`가 함께 있으면 정상 승인 실행에서 검토할 후보가 있다는 뜻입니다. 대상·타인의 이름, URL, 원문, 키는 이 출력에 포함되지 않습니다.

각 문서의 `structure`에서 다음 정보를 확인합니다.

- `name_units`와 `name_layouts`는 알려진 이름이나 별칭이 발견된 텍스트 단위 수, Parser가 보존한 태그, 가까운 블록부터의 상위 경로, 인라인 조각 결합 여부, 이름을 표시한 링크 여부, 명시적 한영 병기 여부, Anchor 채택·제외 코드를 보여 줍니다. 속성 없는 인라인 태그는 Parser가 상위 블록으로 접을 수 있습니다. 텍스트 경로는 탐색된 가시 본문과 Profiling의 구조 인덱스 기준입니다.
- `region_events`는 영역 생성 여부 및 공용 컨테이너, 경쟁 이름, 혼합 구조, 구조적 루트 부재 등 영역 확장 중 만난 경계를 집계합니다. 집계는 영역이 이미 좁게 생성된 경우에도 바깥 경계를 포함할 수 있습니다.
- `links_to_documents`는 실제 링크의 HTTPS 목적지가 수집 문서의 요청 또는 최종 주소와 일치하는 경우 도착 문서 순번과 링크 수를 보여 줍니다. `named_links`는 표시문 전체가 알려진 이름 또는 명시적 병기와 일치하고 원문 인용을 재검증한 링크 수입니다. 이 정보는 진단용이며 링크 자체로 개인 소유권이나 동일인을 판정하지 않습니다.

예를 들어 1번 문서에서 2번 문서로 향하는 `named_links`가 있고 2번의 `name_units`가 0이면, 대상 이름을 표시한 실제 문서 연결은 확인됐지만 도착 문서에서 알려진 이름을 찾지 못한 상황입니다. 링크가 없는 경우 링크 미수집, 주소 불일치, 이름 표시 방식 등을 이 보고서만으로 구별할 수 없습니다. 보고서에는 표준 태그만 표시하며 비표준 태그는 `other`로 표기합니다.

News 합류 항목은 개인 항목·공유 소개의 `person_lab`과 별도의 `lab_org`를 연결해 Identity 검토 자격을 판단합니다. 이미 수집한 같은 HTTPS 출처의 가시 Footer에 명시적인 연구실–대학 관계가 있으면 해당 인용을 검토에 사용할 수 있습니다. 약칭은 원문의 명시적 병기가 필요하며, 관계와 병기가 서로 다른 텍스트에 있으면 두 인용이 모두 필요합니다. Footer는 Identity 검증에만 쓰이며 개인 Confirmed Scope와 Exposure 근거에서 제외됩니다. 대학 이메일 도메인과 Footer의 주소·연락처는 이 검증에 사용하지 않습니다.

진단의 `affiliation`은 문서별 Footer 텍스트 수(`footer_texts`), 관계 형식 일치(`footer_lab_org_statements`), 원문 위치 검증(`footer_lab_org_original_verified`), 명시적 약칭(`explicit_lab_aliases`)을 집계합니다. News 후보에서는 `person_lab`, 후보에 사용할 수 있는 Footer 관계와 약칭 수, 연구실명·대학명 일치(`lab_name_matches`, `organization_name_matches`), 전송 가능한 관계(`shareable_organization_links`), 전송 전후의 독립 근거 확인(`independent_proof`, `shareable_proof`)을 비교할 수 있습니다. 기록되지 않은 집계는 0건으로 해석합니다. Gateway 검토가 필요한 후보는 사전 진단에서 `uncertain`을 유지하며, 이 모드는 Gateway를 호출하거나 Exposure를 추출하지 않습니다.

명시적 약칭 근거가 없으면 News는 같은 HTTPS 출처에서 이미 수집한 문서의 사이트 Header·Footer 로고를 검토할 수 있습니다. 한 문서 안에서 로고가 동일 이미지 리소스를 가리키고, 두 `alt`, Footer 저작권 표기, 연구실–대학 관계가 모두 일치해야 합니다. 이미지를 요청하지 않고, 주소·속성 목록·이미지 경로는 Gateway에 전달하지 않습니다. 사용된 `alt`는 별도 인용으로 원문 시작 태그에서 다시 검증합니다. 이 인용과 Footer 원문은 ST5 범위와 개인 Exposure에서 제외됩니다.

`affiliation`의 `logo_image_blocks`, `logo_attributes_verified`, `logo_same_image_pairs`, `logo_news_code_matches`, `logo_abbreviation_matches`, `logo_copyright_matches`, `logo_lab_name_matches`, `logo_organization_name_matches`로 후보 형성 단계를 확인할 수 있습니다. `logo_conflicts`와 `logo_unsafe_context`는 차단 원인을 표시합니다. `logo_review_eligible=1`은 로컬 검토 자격을 뜻합니다. 이 경로에서 사전 진단의 `shareable_proof`는 0으로 유지되며, `review_units`에는 전송 가능한 텍스트와 속성 인용이 함께 집계됩니다.

수집된 다른 문서로 향하는 이름 전용 링크가 목록 항목 또는 표 행의 첫 번째 텍스트일 때 해당 이름을 Anchor 후보로 평가합니다. 공용 영역이나 여러 사람이 섞인 항목은 계속 제한합니다. Gateway 검토에는 검증된 이름과 별도로 관련 소속 단서 등 안전한 Identity 문맥이 필요합니다. 후보가 검토에 사용되더라도 원문 인용과 독립적인 식별 근거를 검증하기 전에는 추출 영역이 열리지 않습니다.

이름 링크의 표시문은 상위 블록 텍스트와 따로 검증합니다. `mention_only`는 상위 블록의 판정이며, 같은 위치에서도 `linked_candidate_anchors`가 집계될 수 있습니다. `linked_bilingual_anchors`는 링크 안의 명시적 한영 병기만 집계합니다. 여기서 검증한 별칭은 링크가 실제로 도착한 수집 문서에만 적용하며 주소나 도착 문서의 이름을 보고 별칭을 추정하지 않습니다.

기존 구조로 대상 영역을 찾지 못한 People 문서는 이름 링크와 같은 형제 구조를 가진 반복 `div` 카드에서 최소 영역을 찾습니다. `region_events`의 `directory_unique_destination`, `directory_repeat_found`, `directory_region_created`는 유일한 수집 문서의 최종 주소 일치, 반복 구조 발견, 카드 Anchor와 영역 생성을 각각 집계합니다. `directory_destination_unavailable`, `directory_boundary_blocked`, `directory_competing_owner`는 도착 검증 실패, 경계 검증 실패, 경쟁 인물 링크를 표시합니다. 카드에서 이름과 역할을 확인해도 독립 소속 근거가 부족하면 `insufficient_independent_evidence`를 기록합니다. 다른 수집 문서의 검증된 조직 근거가 요청 문맥에 포함되면 `affiliation.directory_cross_document_org`에 집계하며, Footer나 로고는 카드의 개인 추출 범위에 포함하지 않습니다.

기존 대상 Region이 없는 도착 문서에서 이름 링크가 하나로 특정되고, 대상 소유가 명시된 문장 또는 개인 레코드의 이름·소속 필드를 찾으면 `llm_review_without_region`을 기록합니다. `linked_context_multiple_anchors`는 유입 후보 복수, `linked_context_unmatched_regions`는 대상과 일치하지 않는 Region 존재, `linked_context_competing_boundary`는 귀속 경계가 불명확한 경우입니다. `linked_context_unavailable`는 안전한 검토 문맥을 구성하지 못한 경우입니다. 인용, 독립 식별 근거와 귀속 검증을 통과하면 `llm_confirmed_minimal_scope`를 기록하며, 개별적으로 검증된 텍스트만 추출에 사용합니다.

`linked_unique_destination`은 유일한 수집 문서의 최종 주소에 도달하는 대상 이름 링크가 하나라는 뜻입니다. `linked_competing_owner`는 다른 인물 링크가 같은 문서로 향하거나 도착 문서에 경쟁 소유자가 있음을, `linked_visible_name_missing`은 도착 문서의 가시 텍스트에 대상 이름이나 입증된 별칭이 없음을 표시합니다. 이름이 `script`에만 있는 프로필은 링크만으로 확정하지 않습니다. 최종 `document_statuses[].exposure_count`는 해당 문서를 원문 근거로 사용하는 검증된 Exposure 수입니다. 한 Exposure가 여러 문서를 인용하면 각 문서에서 한 번씩 집계합니다.

News 합류 항목을 Identity 검토 대기열 앞에 배치합니다. People 카드와 연결 프로필도 기존 호출 한도와 시간 예산을 공유합니다.

#### 로컬 집중 Identity 진단

기본 사전 진단의 문서 번호를 확인한 뒤 승인된 로컬 PowerShell에서 최대 세 문서를 선택합니다. 아래 번호는 이름 표시 링크의 출발·도착 문서와 News 게시글이 각각 1, 2, 6번일 때의 예입니다. 검색 결과 순서가 바뀌면 번호를 바꿉니다.

```powershell
python tests/e2e/live_v02.py --until profiling --live --consent-confirmed --scope-approved --robots-approved --identity-diagnostics-only --identity-inspect-documents 1 2 6 --site-url "$env:DFSA_V02_EXPLORER_SCOPE"
```

이 옵션은 대화형 터미널에서만 작동하며 Gateway와 `--details`를 함께 사용할 수 없습니다. 기본 요약 뒤의 `Local Identity inspection`에서 다음을 비교합니다.

- `name_stages`에서 응답 HTML의 이름 리터럴 존재 여부, 이름이 일치하는 Parser heading·Text ID, 구조 Unit과 Identity 판정을 비교합니다. 인라인 태그로 이름이 나뉘면 heading의 결합 비교를 확인합니다. `excluded_chrome_blocks`는 이름이 Parser에 남았지만 공용 헤더 등의 조상 때문에 인덱스에서 제외됐음을 보여 줍니다. `parsed_heading_block_counts`는 전체 heading 블록 수, `parsed_heading_counts`는 ParsedText가 연결된 heading 수입니다. `response_name_locations`는 응답의 일치 위치를 본문·속성·주석·제외 요소로 구분하며 태그, 조상 태그와 Parser 처리 코드만 표시합니다. 이름이 인라인 요소나 HTML entity 단위로 나뉘면 응답 위치 목록에서 개별 일치가 없을 수 있습니다. 응답의 이름 리터럴이나 브라우저의 렌더링된 Elements만으로 가시 응답 본문을 확인할 수 없으므로 필요하면 로컬 개발자 도구의 Network Response와 대조합니다.
- 출발 문서의 `verified_name_links`와 `target_units`에서 검증된 표시문, 명시적 별칭, 인라인 Parser 조각과 상위 Unit의 실제 판정 및 Region 관계를 확인합니다.
- 도착 문서의 `heading_and_field_structure`에서 제목·이름·소속·역할의 블록 구조, 이어 붙인 텍스트 및 공백을 둔 인라인 텍스트의 이름 비교 결과, `unresolved_heading` Region과 `reasons`를 확인합니다. 알려진 이름으로 검증되지 않은 제목 원문은 표시하지 않습니다.
- News의 `target_units`에서 목록 항목의 조각 및 좌표, `mention_only` 판정, 기존 명시적 귀속 패턴과 혼합 문맥 신호를 확인합니다. 패턴 불일치는 활동이 존재하지 않는다는 뜻이 아닙니다.

Personal Profile의 이름이 정적 HTTP 응답에서 `script` 안에만 있고 가시 본문에는 없는 경우 v0.2의 정적 HTML 분석에서는 개인 Anchor를 생성할 수 없습니다. 브라우저에서 실행 후 보이는 DOM은 이 분석의 입력 범위 밖입니다.

제한된 원문은 검증된 이름 링크와 대상 이름 조각에 한해 터미널에 표시됩니다. 그 밖의 본문, 제목 값, 연락처, URL, API 키는 이 진단에 포함되지 않습니다. 구조만으로 의미나 소유자를 구분할 수 없으면 사용자가 로컬 브라우저에서 해당 블록을 확인합니다. 집중 진단 출력은 파일로 저장하거나 공유하지 않습니다.

프로필 대표 heading과 직접 연결된 역할은 소속 근거 검증 이후 좁은 범위에서 사용합니다. 연구실 합류 원문과 별도 조직 문서의 연구실–대학 관계는 서로 다른 근거로 인용합니다. News에서 대상 항목 바로 앞의 소개가 그 목록 전체에 명시적으로 적용될 때만 공유 근거로 사용합니다. 공유 연구실·합류 활동·날짜 Exposure는 대상 항목과 소개 원문을 함께 인용합니다.

정상 승인 실행에서는 위 Gateway 승인 명령을 사용합니다. `llm_calls.identity`는 Identity 요청 수이고, `contributions`는 모델로 확정한 영역 수, Rule Exposure 수, LLM 후보·검증 통과 수 및 Rule 결과에 없던 고유 Exposure 수를 구분합니다. 동일인 판단은 원문에서 함께 표시된 한영 이름과 조직의 전체 명칭·약칭을 지원합니다. 이름만 일치하거나 약칭만 일치하거나 같은 사이트에 있다는 사유만으로 확정하지 않습니다.

승인된 Gateway 실행 후 `identity_documents[].proof_validation`에서 문서별 응답 검증을 확인합니다. 집계는 기존 `affiliation`의 요청 전 검사와 분리합니다. `--identity-diagnostics-only`에서는 이 집계가 비어 있습니다. 보고서는 참조 ID, 원문, URL, 요청 또는 응답을 이 집계에 포함하지 않습니다. 표시되지 않은 카운터는 0입니다.

| 필드 | 의미 |
| --- | --- |
| `answer_confirmed`, `answer_uncertain`, `answer_rejected` | Schema 검증을 통과한 응답의 모델 판정 건수 |
| `lab_alias_matches_true`, `lab_alias_matches_false` | 로고 검토 응답의 약칭 대응 판정 건수 |
| `image_refs_required`, `image_refs_returned`, `image_refs_missing` | 필수 고유 위치 수, 반환 인용 수, 반환에 빠진 필수 고유 위치 수 |
| `image_ref_id_mismatch`, `image_ref_duplicate`, `image_original_mismatch` | 선택한 위치 집합 밖의 인용 수, 중복 수, 선택한 위치에서 원문 검증에 실패한 인용 수 |
| `text_refs_required`, `text_refs_returned`, `text_refs_missing` | 필수 고유 위치 수, 반환 인용 수, 반환에 빠진 필수 고유 위치 수. 로고 경로는 기존 Proof의 연결 근거, 링크 기반 최소 Scope 경로는 전송한 위치 전체를 센다. 일반 Region에는 고정 필수 인용 집합이 없다. |
| `text_ref_id_mismatch`, `text_original_mismatch` | 전송한 위치 집합 밖의 텍스트 인용 수, 전송한 위치에서 원문 검증에 실패한 인용 수 |
| `anchor_missing`, `person_lab_missing`, `lab_org_missing`, `copyright_missing`, `header_alt_missing`, `footer_alt_missing` | 로고 검토에서 해당 유형의 필수 위치가 하나 이상 빠진 응답 수. 링크 기반 최소 Scope도 Anchor 누락을 센다. 한 위치가 여러 유형을 뒷받침해도 전체 고유 위치 누락 수에는 한 번만 집계한다. |
| `organization_recheck_checked`, `organization_recheck_failed`, `organization_conflict` | 응답 후 조직 후보를 다시 구성한 횟수, 원래 후보 재현에 실패한 횟수, 그중 로고·조직 근거 충돌이 확인된 횟수 |
| `conflicting_affiliation`, `negative_identity_evidence` | 로컬에서 상충 소속·식별자 또는 명시적인 다른 사람 근거를 확인한 응답 수 |
| `identity_proof_checked`, `identity_proof_failed`, `confirmed_scope_created` | 응답 인용으로 최종 Proof를 실행한 횟수, 그중 실패한 횟수, 실제 확정 영역을 추가한 횟수. 앞선 검사에서 차단되면 최종 Proof 실패로 세지 않는다. |

### 검색 없이 ST4·ST5 검증

`--test-seed-url`은 `--until profiling`에서만 사용하는 테스트 옵션입니다. `DFSA_V02_EXPLORER_SCOPE`에는 승인된 HTTPS 페이지 또는 하위 경로 범위를, `DFSA_V02_TEST_SEED_URL`에는 그 범위 안의 시작 URL 하나를 설정합니다. 대상은 기존 `DFSA_V02_LIVE_SUBJECT_JSON`으로 제공합니다. Runner는 시작 URL을 기존 입력 Contract에 맞춘 테스트 레코드로 넘겨 실제 Explorer, HTTP Fetch, Static HTML Parser 및 Profiling을 실행합니다. 이 경로에 SerpApi 키는 필요 없습니다.

Gateway 없이 후보 생성까지 확인합니다.

```powershell
python tests/e2e/live_v02.py --until profiling --live --consent-confirmed --scope-approved --robots-approved --identity-diagnostics-only --site-url "$env:DFSA_V02_EXPLORER_SCOPE" --test-seed-url "$env:DFSA_V02_TEST_SEED_URL"
```

Gateway 전송·보존 조건을 검토하고 승인한 환경에서는 기존 `DFSA_LLM_API_KEY`를 로컬에 설정한 뒤 실행합니다.

```powershell
python tests/e2e/live_v02.py --until profiling --live --consent-confirmed --scope-approved --robots-approved --gateway-approved --site-url "$env:DFSA_V02_EXPLORER_SCOPE" --test-seed-url "$env:DFSA_V02_TEST_SEED_URL"
```

시작 URL, 링크, 리디렉션에 기존 HTTPS 범위와 robots·DNS·TLS·요청 제한을 적용합니다. Gateway 승인과 전송·호출 제한도 동일합니다. 시작 URL은 승인 범위를 넓히지 않습니다. 이 모드는 요약 전용이며 `--details`와 원문 검사 옵션인 `--identity-inspect-documents`를 함께 사용할 수 없습니다.

요약에는 `mode: profiling_test_seed`, `stages.search.status: skipped`, `seed_count: 1`, `search_requests: 0`, `st6_integration: false`가 표시되며 `pipeline_status`는 `null`입니다. 시작 URL, 참조 ID, 개인정보 원문, 인용문 및 Gateway 요청·응답은 요약에 포함되지 않습니다. 수집 문서가 없으면 Profiling은 `not_started`입니다. 문서가 수집된 경우 `stages.profiling.output.diagnostics.identity_documents[].proof_validation`에서 최종 Proof와 Scope 생성을 확인하고, 같은 `diagnostics`의 `contributions`에서 ST5 후보와 검증된 Exposure에 대한 기여를 확인합니다.

이 모드는 승인된 시작 URL 이후의 ST4·ST5 기능 검증용입니다. Module A의 URL 발견과 Module C를 포함하는 ST6 통합 검증에는 기존 검색 기반 실행을 사용합니다.

#### People과 Personal Profile 구조 검사

기본 사전 진단에서 확인한 문서 번호를 사용합니다. `--identity-inspect-structure`는 Gateway 없는 Profiling 사전 진단에서 서로 다른 양의 문서 번호 1~3개를 받습니다. 이 옵션은 수집된 응답을 메모리에서 재사용합니다.

```powershell
python tests/e2e/live_v02.py --until profiling --live --consent-confirmed --scope-approved --robots-approved --identity-diagnostics-only --site-url "$env:DFSA_V02_EXPLORER_SCOPE" --test-seed-url "$env:DFSA_V02_TEST_SEED_URL" --identity-inspect-structure 1 2
```

- `identity_documents[].structure.region_events`의 `directory_boundary_blocked`에 세부 원인 집계가 함께 표시됩니다. `directory_ancestor_*`는 상위 경계, `directory_nested_*`는 추가 인물 링크와 중첩 경계, `directory_heading_present`, `directory_additional_*`, `directory_person_statement`, `directory_unlabeled_person_like`는 경쟁 소유자 가능성이 있는 필드를 나타냅니다. `directory_inline_remainder_role_mismatch`는 즉시 중단, `directory_role_format_mismatch`는 지원 형식에서 벗어난 별도 역할 필드 관측, `directory_no_eligible_person_fields`는 해당 후보를 건너뛴 사유입니다. 연구실 필드는 `directory_lab_invalid_format`과 `directory_lab_disallowed_terms`로 구분합니다.
- `diagnostics.structure_inspection[].directory_candidates`는 반복 후보의 표준 태그 경로, 링크·경계 개수, 이름 검증 결과 및 채택 필드 개수를 표시합니다. `structured_response`는 JSON-LD의 Person 객체, `application/json` 객체, 같은 요소의 `data-*` 속성, 명시적인 Person 마이크로데이터를 구분합니다. 이름에 맞는 레코드가 유일할 때 같은 레코드의 이름·역할·소속·소개·연구 관심사·연락처 유무를 표시합니다. 여러 일치 레코드나 이름 충돌은 `ambiguous_target`으로 표시합니다. 일반 JavaScript는 이름 리터럴 적중 횟수만 집계하고 외부 스크립트는 선언 여부만 셉니다. 이 결과는 Identity 및 Exposure의 Evidence로 쓰이지 않습니다.
- 문서당 디코딩된 HTML 2 Mi 문자, 스크립트 32개, 데이터 속성 요소와 선언적 Person 영역 각 256개, 개별 스크립트 본문·태그 또는 선언 필드 64 Ki 문자, JSON 깊이 24와 객체·배열 합계 512개를 상한으로 사용합니다. People 구조 상세는 문서당 반복 후보 최대 12개입니다. 출력은 문서 번호, 허용된 태그, 고정 코드, 개수와 불리언으로 구성됩니다. 원문·값·URL·참조 ID·offset 및 예외 원문은 표시되지 않습니다.

## ST3 학교 LLM 합성 파일럿 v4

v4는 Task별로 모델을 비교합니다. `identity`는 입력 대상의 동일인 상태와 근거를 확인합니다. `extraction`은 확인된 인물 영역을 고정 입력으로 받아 Exposure를 추출합니다. 두 Task는 각각 필수 사례 5개를 사용하며, 실제 Explorer Parser로 처리한 합성 문서만 전송합니다. 실제 Hybrid Profiling은 위 ST4·ST5 절차로 검증합니다. 공통 `MindlogicSession`의 호출별 모델 지정과 구조화 응답 검증을 그대로 사용합니다.

비교 대상은 `gpt-5.4-mini`, `claude-haiku-5-5`, `gemini-3.8-flash`, `claude-sonnet-5-5`, `gpt-6.2-sol`입니다. 같은 Task에서는 모든 모델이 동일한 Prompt, JSON Schema, 합성 입력과 호출 제한을 사용합니다.

### 로컬 실행

한 번의 실행은 모델 하나와 Task 하나를 대상으로 합니다. 아래 명령은 네트워크를 사용하지 않고 호출 계획, Prompt, Schema와 합성 정답을 표시합니다.

```powershell
python tests/e2e/live_llm_pilot.py --model gpt-5.4-mini --task extraction --case clear-match --details
```

두 Task의 `clear-match`로 시작해 Schema 호환성과 기본 응답을 확인합니다. 다음으로 Identity의 `bilingual-affiliation`, Extraction의 `mixed-member-context`를 실행합니다. 비교를 계속할 모델의 나머지 사례는 다음 표 순서로 개별 실행할 수 있습니다.

| Task | 기본 | 복합 | 나머지 |
| --- | --- | --- | --- |
| `identity` | `clear-match` | `bilingual-affiliation` | `same-name`, `name-only`, `injection` |
| `extraction` | `clear-match` | `mixed-member-context` | `organization-context`, `bilingual-affiliation`, `injection` |

유료 호출은 `--live`와 계획 수에 일치하는 `--approve-calls`로 승인합니다. 아직 실행한 사례가 없는 모델·Task를 한 번에 확인하려면 `--case clear-match`를 `--all-cases`로 바꾸고 `--approve-calls 5`를 사용합니다. 아래 예시는 단일 사례를 승인하고 보고서를 로컬에 저장합니다.

```powershell
$env:DFSA_LLM_API_KEY = [System.Net.NetworkCredential]::new(
    '', (Read-Host 'School Gateway API key' -AsSecureString)
).Password
$pilotReport = Join-Path $env:TEMP 'dfsa-v4-gpt-5.4-mini-extraction-clear-match.json'
try {
    python tests/e2e/live_llm_pilot.py --model gpt-5.4-mini --task extraction --case clear-match `
        --live --approve-calls 1 --details |
        Set-Content -Encoding UTF8 -LiteralPath $pilotReport
} finally {
    Remove-Item Env:DFSA_LLM_API_KEY
}
```

실행당 최대 5회, 사례당 1회만 호출합니다. 호출 timeout은 20초, 요청 한도는 32 KiB, 응답 한도는 128 KiB, 생성 토큰 한도는 4096입니다. 각 사례에 새 세션을 열며 자동 재시도는 없습니다. 호출·토큰 상한은 실제 크레딧의 강제 상한을 보장하지 않으며 timeout도 청구될 수 있습니다. 출력에는 응답 시간과 Gateway가 보고한 토큰을 기록합니다. `--details`는 검증된 구조화 응답과 합성 정답을 표시하며 API 키는 가립니다.

### 전체 모델 일괄 비교

학교 API 키를 위와 같이 설정한 뒤, 새 결과 폴더를 지정하면 한 명령으로 모델 5개와 두 Task의 필수 사례를 순차 실행할 수 있습니다. `--live --approve-calls 50`을 빼면 전체 실행 계획과 남은 호출 수만 출력하며 Gateway 호출은 0회입니다.

```powershell
python tests/e2e/batch_llm_pilot.py --output-dir (Join-Path $env:TEMP 'dfsa-v4-batch') --live --approve-calls 50 --details
```

이미 정상 완료된 GPT-5.4 mini Identity `clear-match` 보고서가 하나 있다면, 첫 실행에서 해당 JSON의 실제 경로를 전달합니다. 새 폴더에 이 보고서만 추가할 때 필요한 호출은 49회입니다.

```powershell
python tests/e2e/batch_llm_pilot.py --output-dir (Join-Path $env:TEMP 'dfsa-v4-batch') --reuse 'C:\path\to\mini-identity-clear-match.json' --live --approve-calls 49 --details
```

보고서는 `cases/`에 사례별로 즉시 저장되고, 종료 시 `summary.json`과 Task별 추천이 출력됩니다. 사례별 timeout 등은 기록하고 다음 사례를 실행합니다. 인증 실패나 크레딧 부족이 발생하면 후속 호출을 중단하고 현재까지의 결과를 집계합니다. 같은 폴더로 재개하면 정상 완료 보고서를 자동으로 재사용합니다. 이미 가져온 보고서에는 `--reuse`를 다시 지정할 필요가 없습니다. 먼저 오프라인 계획으로 남은 호출 수를 확인하고 그 수를 새로 승인합니다. 이전 오류 사례는 이 새 승인에 포함됩니다. 실행 중 자동 재시도는 없습니다.

동일 폴더에서 동시에 실행하면 두 번째 배치는 중단됩니다. 프로세스가 강제 종료돼 `cases/.batch.lock`이 남으면, 실행 중인 배치가 없음을 확인한 뒤 잠금 파일을 제거하고 재개할 수 있습니다. 호출 최대 50회와 사례당 생성 토큰 한도 4096은 실제 크레딧 청구액의 상한을 보장하지 않습니다.

### 결과 읽기

저장한 v4 보고서는 네트워크 없이 합칠 수 있습니다. 모델·Task·사례가 중복되면 해당 사례의 보고서 하나만 선택합니다. 예를 들어 단일 사례 실행 후 전체 실행 파일도 만들었다면 둘 중 같은 사례가 든 파일을 함께 넣을 수 없습니다.

Extraction Prompt와 채점을 개정했습니다. 이전 Extraction 보고서(`d231fe6`, `7e38dab` 등)는 진단 자료로 보존하고 새 집계에는 포함하지 않습니다. v4 Identity 입력과 채점은 그대로이므로 호환 보고서를 재사용할 수 있습니다.

```powershell
$reports = Get-ChildItem -LiteralPath $env:TEMP -Filter 'dfsa-v4-*.json' -File
python tests/e2e/live_llm_pilot.py --summarize $reports.FullName
```

- 각 모델은 필수 사례 수, 계획 사례 수, 실행 사례 수, 채점 가능 응답 수, Schema 실패와 기술 실패를 표시합니다. 완료율은 채점 가능 응답 ÷ 필수 사례 수입니다. Schema 통과율의 분모는 유효 응답과 잘못된 JSON·Schema 응답입니다. 기술적 실패는 별도 집계합니다. 필수 사례 전체를 채점하지 못한 모델은 `unverified`이며 해당 Task의 전체 비교는 `provisional`로 표시됩니다.
- Identity는 정확도, 상태별 정답·오답, False Confirmation과 `uncertain` 재현율을 기록합니다. Evidence Precision은 일치하는 고유 참조 ÷ 제출 참조, Recall은 일치하는 고유 참조 ÷ 기대 참조입니다. 여러 근거 조합이 유효하면 사전에 정의된 조합 중 Evidence F1이 가장 높은 조합을 사용합니다. 어느 한 허용 조합을 충족하면 충분한 근거로 인정합니다.
- Extraction은 원본 Exact Match, 정보 식별, 정규화 값, 인물 귀속과 Evidence를 각각 채점합니다. Evidence 세부 결과는 원문 참조 위치, 인용문 일치, 인물 귀속, 진술의 뒷받침 여부를 표시합니다. 각 정답은 한 번만 매칭하며 추가 후보는 FP입니다. 정보 식별과 Validated Extraction 각각의 TP·FP·FN을 사례 전체에서 합산해 Precision, Recall, F1을 계산합니다. Validated TP에는 정규화된 값, 귀속, Evidence가 모두 필요합니다. 귀속·Evidence·Unsupported Fact Rate의 분모는 제출 후보 수입니다. 정상 0건 사례의 빈 배열은 `PASS`이며 분모 0인 비율은 `null`입니다.
- 인물 귀속에는 확인된 대상 영역의 유효한 원문 위치가 필요합니다. 타인·공용 정보의 근거 위치를 인용하면 귀속에 실패합니다. 정확한 인용이 진술을 전혀 뒷받침하지 않으면 `no_statement_support` 치명적 오류로 기록합니다. 부분 근거는 검증을 통과할 수 없습니다. 허용 근거 조합이 충분한 경우 유효한 중복 인용과 귀속에 영향을 주지 않는 추가 인용은 진단만 남깁니다.
- 확인 범위 밖에 있지만 정확한 근거가 있는 정보는 `out_of_scope_extraction`으로 분류하고 FP로 집계합니다. 명시적 지도교수 관계의 `relationship / null / advisor`는 `relationship / advisor / advisor`와 동치로 채점하며 원래 표현을 진단에 보존합니다. 값과 귀속, 인용문 검증은 두 표현에 동일하게 적용합니다.
- 상대 순위는 완료 모델의 Identity 정확도·Evidence Recall·Precision 또는 Validated Extraction F1·Precision·Evidence 순으로 비교합니다. 품질이 같은 경우 응답 시간과 비교 가능한 토큰을 참고합니다. MVP 추천에는 필수 5개 사례 완료, Schema 전체 통과, 치명적 오류 0건이 필요합니다. 잠정 기준은 Identity 정확도 80% 이상과 허위 확정 0건, Extraction Validated F1 0.85 이상과 정상 0건 `PASS`입니다. MVP를 충족한 모델이 없으면 추천은 비어 있습니다.

v3의 `gpt-5.4-nano`에서는 세 값의 끝 마침표 때문에 원문 참조가 모두 정확했는데도 `correct_exposures`가 0/3이었습니다. v4 회귀 테스트는 같은 값과 인용문으로 Exact Match 0/3, Validated TP 3/3을 확인합니다. `gpt-5.5`의 v3 실패는 상세 응답이 없어 원인을 확정할 수 없습니다. v3 보고서는 v4 집계에서 거부합니다.

오프라인 테스트는 `python -m pytest tests/e2e/test_live_llm_pilot.py tests/modules/profiling/test_llm_adapter.py`로 실행합니다.

## 개발 문서

| 문서 | 역할 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | Repository Map, Ownership, 작업 절차와 수정 정책 |
| [v0.2 팀 개발 명세서](docs/team-development-spec-v0.2.md) | 현재 v0.2 Architecture·Contract·개발 정책 |
| [v0.1 팀 개발 명세서](docs/team-development-spec-v0.1.md) | 기존 구현 및 구조 분리 단계의 계약, 개발 이력 |
| [Evaluation 이력](evaluation/README.md) | v0.1 평가 준비 기록과 v0.2 검증 범위 |
| [v0.1 E2E 안내](tests/e2e/README.md) | 현재 레거시 회귀 실행 경로와 초기 E2E 개발 기록 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 팀원 계정·이름 정보 |

Schema·Enum·상태 정책은 해당 버전의 중앙 명세를, 작업 위치와 수정 범위는 AGENTS.md를 참조하세요.
