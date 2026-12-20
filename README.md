# 낚이지마! — Digital Footprint Security Alert

## 프로젝트 소개

**내가 공개한 정보는 누군가에게 얼마나 많은 것을 알려줄 수 있을까?**

연구실 홈페이지에 공개된 이름, 소속, 연구 관심사, 활동은 각각 사소해 보일 수 있습니다. 여러 정보가 모이면 누군가를 사칭하거나 맞춤형 피싱을 시도하는 데 악용될 수 있습니다.

DFSA는 대학 연구실 구성원이 자신의 공개 디지털 발자국을 살펴보고, 정보 노출이 어떤 보안 위험으로 이어질 수 있는지 이해하도록 돕는 서비스입니다. 공개 정보가 어디에서 나온 것인지, 본인의 정보가 맞는지 확인하고, 검증된 정보 사이의 관계를 시각화해 맞춤형 보안 대응 가이드를 제공합니다.

2026학년도 2학기 오픈소스기반기초설계 수업에서 개발한 팀 프로젝트입니다. 팀원 한 명이 소속된 숭실대학교 Advanced Data Science Lab(ADSL)에서 실환경 검증을 마쳤습니다. 최종 시연 영상 촬영과 발표는 예정되어 있습니다. 최종 버전은 **v0.3**입니다. [기능 개발 동결 기록](https://github.com/seo6347/digital-footprint-security-alert/pull/53) · [로컬 실행](#설치-및-실행) · [이메일 인증 및 운영 가이드](docs/v03-demo-mode.md)

## 주요 기능

- **이메일 인증** — 본인 메일함으로 받은 6자리 인증번호로 분석을 시작합니다.
- **연구실 검색** — 이름과 학교를 바탕으로 연구실 후보를 찾고, 검색으로 진행하기 어려우면 등록된 홈페이지를 선택해 직접 분석할 수 있습니다.
- **공개 정보 탐색** — 승인된 연구실 홈페이지에서 구성원 목록과 연결된 공개 프로필을 확인합니다.
- **정보 검증 및 구조화** — 공개 정보가 본인과 연구실 중 어디에 해당하는지 확인하고, 확인된 정보에 원문 근거를 연결합니다.
- **관계 그래프** — 본인, 연구실, 학교, 연구 분야 사이에서 확인된 관계를 한눈에 살펴볼 수 있습니다.
- **잠재적 보안 위험 분석** — 공개된 정보가 함께 쓰일 때 어떤 사칭 상황에 악용될 수 있는지 설명합니다.
- **맞춤형 보안 가이드** — 분석 결과를 바탕으로 의심스러운 연락을 확인하는 방법과 상황별 대응 방법을 안내합니다.

## 서비스 이용 흐름

1. 배포된 서비스에서 운영자가 제공한 접속 비밀번호로 로그인합니다.
2. 이름·학교·이메일을 입력하고 본인 분석과 외부 서비스 처리에 동의한 뒤, 받은편지함의 인증번호를 입력합니다.
3. 승인 범위에 맞는 연구실 후보가 하나면 자동으로 진행하고, 여러 개면 본인의 연구실을 선택합니다. 검색에 실패하거나 승인된 후보가 없으면 서버에 등록된 연구실 홈페이지를 선택해 직접 분석합니다. 기본 등록 범위는 ADSL입니다.
4. 승인된 홈페이지에서 구성원 목록과 공개 프로필을 탐색합니다. 필요한 경우 화면에 제시된 프로필이 본인인지 확인합니다. 인증한 이메일이 본인의 공개 프로필에만 연결된다는 근거가 부족하면 개인 분석이 제한됩니다.
5. 진행 상태를 확인한 뒤 결과 화면에서 검증된 공개 정보, 관계 그래프, 잠재적 보안 위험, 대응 가이드와 원문 근거를 살펴봅니다.

## 시스템 아키텍처

```mermaid
flowchart LR
    UI["Web GUI"] <-->|입력 및 결과| API["FastAPI"]
    API -->|인증번호 발송| Mail["EmailJS · Gmail"]
    API <-->|세션 진행 및 결과| O["System Orchestrator"]
    O -->|연구실 검색| A["Module A · Discovery"]
    A --> S["SerpApi"]
    O -->|승인 범위로 탐색 세션 구성| E["Page Explorer"]
    O -->|프로파일링 실행 및 재개| B["Module B · Profiling"]
    B <-->|탐색 진행 및 원문 확보| E
    O -->|검증된 사실과 관계 전달| C["Module C · Analysis"]
    B --> F["FactChat"]
    C --> F
    O -->|단계별 결과 조합| R["DFSAResult"]
    R -->|세션 응답| API
```

| 구성 요소 | 역할 |
| --- | --- |
| Web GUI | 입력과 동의, 이메일 인증, 후보 선택과 동일인 확인을 안내하고 진행 상태와 결과를 보여 줍니다. |
| FastAPI | 배포 접근 보호와 이메일 인증을 처리하고 분석 세션 API를 제공합니다. |
| System Orchestrator | 검색부터 결과까지 전체 실행을 조율합니다. 승인 범위와 세션 상태를 관리하고, Module B에서 검증한 정보를 Module C에 넘긴 뒤 단계별 결과를 `DFSAResult`에 담습니다. |
| Module A — Discovery | 이름과 학교를 바탕으로 SerpApi에서 연구실 후보와 검색 근거를 찾습니다. |
| Page Explorer | 승인된 HTTPS 범위에서 robots 규칙과 탐색 한도를 지키며 정적 HTML과 원문 근거를 확보합니다. |
| Module B — Profiling | 난독화 이메일을 정규화하고 구성원 링크를 따라 개인 프로필의 귀속을 확인합니다. 규칙과 FactChat이 제안한 개인·기관 정보는 원문과 귀속을 검증한 뒤 구조화합니다. |
| Module C — Analysis | 검증된 사실과 관계를 바탕으로 관계 그래프, 잠재 위험 설명, 대응 가이드를 만듭니다. FactChat으로 설명을 개인화하고, Gateway 오류나 응답 검증 실패 시 규칙 기반 결과를 제공합니다. |

세션 경계와 공유 데이터 구조는 [v0.3 기술 명세](docs/team-development-spec-v0.3.md)에 정리했습니다.

## 주요 결과 화면

결과 화면은 모바일과 데스크톱에서 사용할 수 있으며, 분석 중에는 단계별 상태를 표시합니다.

| 결과 탭 | 표시 내용 |
| --- | --- |
| 공개 프로필 | 확인된 개인 정보와 연구실의 기관 문맥 |
| 관계 그래프 | 사용자·연구실·학교·연구 분야 사이에서 확인된 관계 |
| 공개 정보 | 검증된 사실과 해당 출처·원문 인용 |
| 잠재적 보안 위험 | 공개 정보 조합을 바탕으로 설명한 사칭 가능 상황 |
| 나를 위한 보안 가이드 | 상황별 확인 방법과 예방·대응 권고 |

화면이 사용하는 데이터 구조는 [합성 결과 예시](tests/fixtures/v03/)에서 확인할 수 있습니다.

## 기술 스택

- 서버 · Python 3.12, FastAPI, Uvicorn, Pydantic v2
- 웹 화면 · HTML, CSS, JavaScript
- 외부 서비스 · EmailJS/Gmail, SerpApi, FactChat
- 배포와 테스트 · Docker, Render, pytest

## 설치 및 실행

저장소 루트에서 실행합니다. 아래 예시는 Windows PowerShell 기준입니다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt python-dotenv
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
python -m uvicorn dfsa.service.api_v03:create_app --factory --app-dir src --env-file .env --host 127.0.0.1 --port 8000
```

브라우저에서 <http://127.0.0.1:8000>을 엽니다. 화면만 확인할 때는 키를 입력하지 않아도 됩니다. 인증·분석을 사용하려면 [환경변수 예시](.env.example)와 [이메일 인증 설정](docs/v03-demo-mode.md#운영-준비)에 따라 `.env`를 구성한 뒤 서버를 시작합니다. `python-dotenv`는 로컬에서 `--env-file`을 읽을 때 사용합니다.

### v0.3 Render 배포

Docker 기반 Render Web Service에 배포를 완료했습니다. 단일 인스턴스·단일 worker 구성과 환경변수는 [Render 배포 절차](docs/v03-demo-mode.md#render-배포)를 따릅니다.

## 테스트 및 평가

**주요 v0.3 테스트**

```powershell
python -m pytest tests/e2e/test_pipeline_v03_offline.py tests/e2e/test_email_verification.py tests/contract -q
```

**전체 오프라인 회귀 테스트**

```powershell
python -m pytest
```

PR #53의 전체 오프라인 회귀 검증은 **3,201건 통과, 1건 건너뜀**을 기록했습니다. 합성 입력과 Mock Gateway로 당시 구현의 동작을 확인한 결과이며, 실제 공개 정보 추출의 정확도는 이 테스트에서 측정하지 않았습니다. [PR #53 검증 기록](https://github.com/seo6347/digital-footprint-security-alert/pull/53)

팀은 ADSL 실환경에서 이메일 인증, 공개 정보 탐색, 정보 귀속 검증, Module B·C의 Hybrid 분석, 최종 결과 표시까지 정상적으로 동작하는 것을 확인했습니다. 이 검증은 ADSL에서의 서비스 동작을 확인하는 데 한정됩니다. [평가와 실험 이력](evaluation/README.md) · [E2E 실행 안내](tests/e2e/README.md)

## 개인정보 보호 및 알려진 한계

- 이메일 인증은 수신함 접근을 확인하는 절차입니다. 관계나 개인 정보의 귀속은 공개 페이지에서 별도로 확인합니다. 법적 실명 인증 기능은 제공하지 않습니다.
- 사용자 인증 및 분석 세션은 별도의 사용자 데이터베이스 없이 서버 메모리에서 관리하며, 서비스를 재시작하면 초기화됩니다.
- EmailJS/Gmail은 수신 주소와 OTP, SerpApi는 이름과 학교가 포함된 검색어, FactChat은 분석 단계에 맞게 선별한 공개 문맥 또는 검증 사실의 참조와 대응 설명 초안을 처리합니다. 보관 범위와 운영 설정은 [운영 가이드](docs/v03-demo-mode.md#발송-데이터-및-보관-한계)에 안내합니다.
- 서버의 기본 분석 범위는 숭실대학교 ADSL입니다. 다른 연구실은 운영자가 HTTPS 범위를 검토해 등록할 수 있습니다. 분석 가능 여부는 페이지 구조와 확인 가능한 공개 근거에 따라 달라집니다.
- 위험 설명과 대응 가이드는 사용자의 보안 인식과 예방을 돕기 위한 자료입니다. 실제 공격 탐지, 침해 판정, 피싱 성공 확률 산출, 피싱 메시지 생성·발송, 지속적인 모니터링 기능은 제공하지 않습니다.

## 팀원 및 역할

| 팀원 | 담당 |
| --- | --- |
| 서동균 (팀장) | 시스템 아키텍처, 공통 Contract, Page Explorer, Module B, Orchestrator, 시스템 통합 및 검증을 담당했습니다. 최종 단계에서는 이메일 인증, UI 개선 및 배포를 담당했습니다. |
| 정유채 | Module A의 연구실 검색 및 후보 도출, Web GUI 및 API 연동을 담당했습니다. |
| 강영림 | Module C의 관계 그래프, 잠재적 보안 위험 분석 및 맞춤형 대응 가이드를 담당했습니다. |

GitHub 계정은 [팀원 및 기여 안내](CONTRIBUTING.md)에서 확인할 수 있습니다.

## 프로젝트 문서

- [v0.3 이메일 인증 및 운영 가이드](docs/v03-demo-mode.md) · [v0.3 팀 개발 명세](docs/team-development-spec-v0.3.md) · [저장소 작업 가이드](AGENTS.md)
- [개발 이력 및 이전 버전 실행 안내](docs/legacy-execution-guide.md) · [v0.1 명세](docs/team-development-spec-v0.1.md) · [v0.2 명세](docs/team-development-spec-v0.2.md)
