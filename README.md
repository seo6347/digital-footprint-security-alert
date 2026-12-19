# DFSA — Digital Footprint Security Alert

DFSA는 사용자의 공개된 디지털 발자국을 모으고 구조화하여, 여러 정보의 조합이 만들 수 있는 사회공학적 위험과 대응 방안을 설명하는 서비스를 개발하는 팀 프로젝트입니다. 2026학년도 2학기 오픈소스기초설계 수업에서 진행하며, v0.1은 대학교 연구실 구성원이 자신의 공개 정보를 점검하는 상황을 대상으로 합니다.

개발 목표는 공개 정보 검색, 동일인 검증과 근거 보존, 노출 정보 조합에 따른 위험 분석, 이해하기 쉬운 결과 제공입니다. 분석 결과는 실제 공격 성공 확률을 뜻하지 않습니다. 실제 피싱 메일 전송이나 비공개 정보 수집은 제공하지 않으며, 지속 모니터링·알림은 향후 확장 대상입니다.

## 현재 개발 상태

v0.3은 승인된 연구실을 중심으로 개인 정보와 기관 문맥을 각각 검증한다. 기본 GUI는 본인 분석 동의와 EmailJS(Gmail) 이메일 인증을 거쳐 실제 v0.3 파이프라인을 실행한다. [GUI 설정 및 실행](docs/v03-demo-mode.md) · [v0.3 팀 개발 명세](docs/team-development-spec-v0.3.md)

v0.2 Explorer·Module B·Orchestrator 통합 및 평가 기준선은 `baseline/dfsa-v0.2-freeze` (`965e438521f7245306c2be8aeca8ea988977dd8c`)다. 승인된 검색부터 Module C까지의 통합 검증 결과는 [PR #26](https://github.com/seo6347/digital-footprint-security-alert/pull/26)에 기록했다. v0.1 실제 모듈과 오프라인 E2E도 회귀 검증에 사용한다.

| 영역 | v0.2 구현 상태 및 후속 범위 |
| --- | --- |
| Search | 이름·학교 기반 v0.2 SerpApi 검색 및 예비 관련성 판단 구현 |
| Page Explorer | 승인 범위 내 다중 페이지 탐색, robots 확인, 원문·탐색 이력 보존 구현 |
| Profiling | Rule + 학교 LLM Hybrid, 영역 귀속·Evidence 검증 |
| Analysis | Profile·1-hop Graph·교육 사례·대응 방안 생성 |
| Orchestrator | 검색·탐색·Profiling·Analysis 호출 제어, 실행 시간, DFSAResult 구현 |
| Web UI | v0.3 로컬 GUI와 세션 API는 `dfsa.service.api_v03:create_app`으로 실행한다. |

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
│   ├── team-development-spec-v0.2.md  # v0.2 구현 기준
│   └── team-development-spec-v0.3.md  # 활성 개발 명세
├── src/dfsa/
│   ├── _documents.py                # Explorer와 Module B의 공유 내부 문서 자료형
│   ├── contracts/                   # v0.2 공통 계약과 v03/ 하위 계약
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
│   ├── fixtures/v03/                # v0.3 모듈 경계, 확인 대기 및 결과 JSON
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

## v0.3 Render 배포

본인이 수신할 수 있고 승인된 연구실의 공개 프로필에서도 동일인에게 귀속된 것으로 확인되는 이메일이 필요합니다. 분석 결과는 공개 정보로부터 추정한 잠재적 보안 위험과 대응 가이드를 제공하며, 실제 공격이나 침해 여부를 탐지하는 기능은 제공하지 않습니다.

1. Render에서 GitHub 저장소를 연결해 **Web Service**를 만들고 런타임을 **Docker**로 선택합니다. 저장소 루트의 `Dockerfile`을 사용하고 **Docker Command**는 비워 둡니다. 컨테이너는 `dfsa.service.api_v03:create_app`을 `0.0.0.0:$PORT`에서 실행하며, 로컬 Docker의 기본 포트는 8000입니다. **Health Check Path**를 비워 기본 TCP 상태 확인을 사용합니다. [Render Docker 설정](https://render.com/docs/docker) · [포트 및 HTTPS](https://render.com/docs/web-services) · [상태 확인](https://render.com/docs/health-checks)
2. Render 환경변수에 `DFSA_DEPLOYMENT_PASSWORD`를 등록합니다. `python -c "import secrets; print(secrets.token_urlsafe(32))"`로 임의의 값을 생성해 운영자와 승인받은 시연 참가자에게만 전달합니다. HTTPS 주소에서 브라우저의 로그인 창에 사용자명 `dfsa`와 이 비밀번호를 입력합니다. API와 GUI 모두 로그인 후 제공됩니다. Render가 설정하는 `RENDER_EXTERNAL_HOSTNAME`은 자동 허용됩니다. 커스텀 도메인을 연결했다면 `DFSA_ALLOWED_HOSTS`에 호스트 이름을 쉼표로 구분해 추가합니다. [Render 기본 환경변수](https://render.com/docs/environment-variables)
3. [메일 및 탐색 범위 설정 안내](docs/v03-demo-mode.md)에 따라 `DFSA_EMAILJS_PUBLIC_KEY`, `DFSA_EMAILJS_PRIVATE_KEY`, `DFSA_OTP_SECRET`을 추가합니다. EmailJS는 Server-side 모드와 Private Key 필수 설정을 유지합니다. 기존 `DFSA_EMAIL_API_KEY`, `DFSA_EMAIL_FROM`, `DFSA_DEMO_MODE`, `DFSA_DEMO_TARGETS`, `DFSA_V03_LIVE_ENABLED`를 제거합니다. `SERPAPI_API_KEY`, `DFSA_LLM_API_KEY`, `DFSA_C_FACTCHAT_API_KEY`, `DFSA_LLM_MODEL`, `DFSA_C_FACTCHAT_MODEL`은 유지합니다. `DFSA_APPROVED_SCOPES`를 생략하면 ADSL만 허용합니다.
4. 인스턴스와 worker는 **각 1개**로 운영합니다. 세션과 신규 분석 요청 제한은 메모리에 유지되며 재시작이나 재배포 시 초기화됩니다. 인증된 사용자의 새 분석 요청은 인스턴스 전체에서 60초에 최대 5회 허용합니다. 기존 세션의 조회·동일인 확인·재개에는 이 제한을 적용하지 않습니다. 시연 비밀번호는 접속을 제한하며 동의와 이메일 인증, 공개 프로필 귀속 검증은 별도로 적용됩니다.

배포 전에 아래 명령으로 합성 데이터 기반 API 테스트를 실행합니다. Docker가 설치된 환경에서는 이미지 빌드와 기본 설정의 GUI 기동을 확인할 수 있습니다. 아래 Docker 명령은 키나 메일 설정을 주입하지 않으므로 실제 외부 분석이 비활성화됩니다.

```bash
python -m pytest tests/e2e/test_pipeline_v03_offline.py tests/e2e/test_email_verification.py tests/contract -q
docker build -t dfsa-v03 .
docker run --rm -e PORT=10000 -p 127.0.0.1:8000:10000 dfsa-v03
```

## v0.2 Orchestrator 사용 및 Module 연결

pytest 밖에서 직접 Python 코드를 실행하려면 Repository root에서 `src`를 import 경로에 포함합니다.

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
```

`dfsa.service.run_pipeline(Subject) -> DFSAResult`는 v0.2 실행 진입점입니다. 요청·응답 모델은 `dfsa.contracts`에서 가져옵니다. 애플리케이션과 Live Runner는 아래 구현을 `dfsa.service.orchestrator`의 대응 callable에 연결합니다.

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

[R-ST2 문서 확보와 Provenance](docs/document-acquisition-r-st2.md)에 정적 Snapshot 검증과 Browser Replay 보류 근거를 기록했습니다.

페이지 단위 10초와 전체 90초 한도를 사용합니다. Explorer는 DNS 결과 대기에 남은 시간을 적용하고 HTTPS 응답 읽기가 지연되면 연결을 종료합니다. 이미 실행 중인 OS DNS 조회나 파서 호출은 즉시 중단할 수 없지만, 기한이 지난 응답은 결과에 포함하지 않으며 후속 요청을 시작하지 않습니다.

A는 기존 `SerpApiProvider`를 사용합니다. Explorer는 승인된 검색 결과를 seed로 사용하며 `uncertain`도 탐색 후보가 됩니다. 링크의 접근 범위와 관련성은 별도로 확인하고 대상의 이름과 조직 문맥을 우선합니다. 개별 프로필은 대상과 연결되는 근거가 있는 링크를 따릅니다.

Module B는 승인된 Explorer 문서를 로컬에서 우선 검증합니다. Live Runner에서 학교 Gateway에 문맥을 전송하려면 기존 동의·사이트·robots 승인에 더해 `--gateway-approved`가 필요합니다. Gateway 없는 `--identity-diagnostics-only` 옵션은 Identity 준비 결과와 근거 누락 원인을 요약합니다. [R-ST3·R-ST4 설계와 오프라인 재현](docs/profiling-identity-r-st3-r-st4.md)

기본 JSON은 단계별 상태·시간·건수·분류 및 안전한 오류 코드만 보여줍니다. 실제 내용을 보려면 로컬 터미널에서 `--details`를 지정합니다. 검색어·URL, 탐색 이력, Exposure·Evidence와 C의 분석 결과에 동의 대상의 정보가 포함될 수 있습니다. 상세 출력은 터미널에서만 제공하며 API 키와 URL 자격 증명을 가리고 원문 HTML은 제외합니다. 예외는 발생 단계, 진단 코드, 검증 오류 유형이나 HTTP 상태만 표시합니다.

Explorer 상세 출력의 `document_summaries`에는 확보한 문서별 `source_id`, `original_url`, `final_url`, 제목, 인코딩과 파싱된 텍스트·링크 개수가 표시됩니다.

종료 코드는 정상 실행 또는 정상 0건 0, 실행·정책 오류나 부분 성공 1, 승인·설정 오류 또는 미연결 2입니다.

실제 네트워크를 사용하지 않는 실행기 회귀 검증은 `python -m pytest tests/e2e/test_live_v02.py`로 실행합니다.

## ST3 학교 LLM 합성 파일럿 v4

v4는 Task별로 모델을 비교합니다. `identity`는 입력 대상의 동일인 상태와 근거를 확인합니다. `extraction`은 확인된 인물 영역을 고정 입력으로 받아 Exposure를 추출합니다. 두 Task는 각각 필수 사례 5개를 사용하며, 실제 Explorer Parser로 처리한 합성 문서만 전송합니다. 실제 ST4·ST5 연결은 후속 작업입니다. 공통 `MindlogicSession`의 호출별 모델 지정과 구조화 응답 검증을 그대로 사용합니다.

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
| [v0.3 팀 개발 명세서](docs/team-development-spec-v0.3.md) | 활성 Architecture·Contract·개발 순서 |
| [v0.2 팀 개발 명세서](docs/team-development-spec-v0.2.md) | v0.2 Architecture·Contract 및 개발 이력 |
| [v0.1 팀 개발 명세서](docs/team-development-spec-v0.1.md) | 기존 구현 및 구조 분리 단계의 계약, 개발 이력 |
| [Evaluation 이력](evaluation/README.md) | v0.1 평가 준비 기록과 v0.2 검증 범위 |
| [v0.1 E2E 안내](tests/e2e/README.md) | 현재 레거시 회귀 실행 경로와 초기 E2E 개발 기록 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 팀원 계정·이름 정보 |

Schema·Enum·상태 정책은 해당 버전의 중앙 명세를, 작업 위치와 수정 범위는 AGENTS.md를 참조하세요.
