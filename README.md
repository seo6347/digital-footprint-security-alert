# 낚이지마! · DFSA v0.3

## 프로젝트 소개

DFSA(Digital Footprint Security Alert)는 대학 연구실 구성원이 자신에게 귀속된 공개 정보를 점검하고, 그 정보의 조합이 사칭이나 사회공학에 어떻게 악용될 수 있는지 살펴보는 서비스입니다. 2026학년도 2학기 오픈소스기반기초설계 수업의 팀 프로젝트로 개발했습니다.

최종 구현은 **v0.3**이며, [PR #53](https://github.com/seo6347/digital-footprint-security-alert/pull/53)에서 기능 개발을 동결했습니다. [로컬 실행](#설치-및-실행) · [이메일 인증 및 운영 가이드](docs/v03-demo-mode.md)

## 주요 기능

- **본인 이메일 확인** — EmailJS와 Gmail로 받은 6자리 일회용 인증번호(OTP)를 확인합니다.
- **연구실 검색과 직접 분석** — SerpApi 후보를 서버의 승인 범위와 대조합니다. 선택 가능한 후보가 없으면 등록된 URL을 사용자가 승인해 분석할 수 있습니다.
- **공개 정보와 귀속 검증** — 승인된 연구실의 공개 페이지를 탐색합니다. 난독화 이메일을 정규화하고 구성원 목록의 링크와 연결된 개인 프로필을 대조합니다.
- **근거 기반 결과** — 규칙과 FactChat을 활용해 개인·기관 정보 후보를 추출하고, 원문 위치와 귀속을 검증한 사실과 관계만 결과에 반영합니다.
- **맞춤형 보안 가이드** — 검증된 관계와 공개 정보를 바탕으로 잠재 위험과 대응 방법을 설명합니다. Gateway를 사용할 수 없거나 응답 검증에 실패하면 규칙 기반 결과를 제공합니다.

## 서비스 이용 흐름

1. 배포 환경에서는 운영자가 제공한 접속 비밀번호로 로그인합니다.
2. 이름·학교·이메일을 입력하고 본인 분석과 외부 서비스 처리에 동의한 뒤 이메일 인증을 완료합니다.
3. 승인 범위에 맞는 검색 후보가 하나면 자동으로 진행합니다. 여러 개면 하나를 선택합니다. 검색 실패, 키 누락 또는 승인 후보 부재 시 등록된 URL을 선택해 직접 분석합니다.
4. 연구실 소속(Membership)과 개인 프로필의 귀속(Ownership)을 검증합니다. 같은 사람의 공개 프로필에 인증 주소가 유일하게 귀속된다는 근거가 부족하면 분석 범위가 제한됩니다.
5. 진행 화면에서 상태를 확인한 뒤 결과 탭에서 공개 정보, 관계, 잠재 위험, 대응 가이드와 원문 근거를 살펴봅니다.

## 시스템 아키텍처

```mermaid
flowchart LR
    UI["웹 화면"] --> API["FastAPI · 인증"]
    API --> Mail["EmailJS · Gmail"]
    API --> O["Orchestrator"]
    O --> A["Module A · 검색"]
    A --> S["SerpApi"]
    O --> E["Page Explorer"]
    E --> B["Module B · 귀속 검증 및 추출"]
    B --> C["Module C · 관계와 위험 분석"]
    B --> F["FactChat"]
    C --> F
    O --> R["DFSAResult"]
    R --> API
    API --> UI
```

| 구성 요소 | 역할 |
| --- | --- |
| 웹 화면과 FastAPI | 입력·동의·OTP·후보 선택을 처리하고 진행 상태와 결과를 표시합니다. |
| Orchestrator | 승인·세션·재개 상태를 관리하고 단계 결과를 조합합니다. |
| Module A와 Page Explorer | 검색과 승인 후보 비교를 수행하고, 승인된 HTTPS 범위에서 robots 규칙과 요청 예산을 적용해 정적 HTML을 확보합니다. |
| Module B | 공개 이메일과 연결된 프로필을 확인합니다. 규칙과 LLM이 제안한 사실·관계의 원문과 귀속을 후단에서 검증합니다. |
| Module C와 `DFSAResult` | 검증 사실과 관계로 그래프·위험 설명·권고를 만들고, 서비스는 단계 상태와 근거를 최종 결과에 담습니다. |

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

Docker 기반 Render Web Service에서 운영합니다. 단일 인스턴스·단일 worker 구성과 환경변수는 [Render 배포 절차](docs/v03-demo-mode.md#render-배포)를 따릅니다.

## 테스트 및 평가

```powershell
python -m pytest tests/e2e/test_pipeline_v03_offline.py tests/e2e/test_email_verification.py tests/contract -q
```

[PR #53의 전체 오프라인 회귀 기록](https://github.com/seo6347/digital-footprint-security-alert/pull/53)은 **3,201건 통과, 1건 건너뜀**입니다. Mock Gateway와 합성 입력을 이용한 검증은 계약·연동·후단 검증·대체 동작을 확인합니다. 실제 ADSL 검증은 PR에서 완료 사실만 확인되며, 해당 실행 커밋·단계별 수치는 공개 기록에서 확인되지 않았습니다. [평가와 실험 이력](evaluation/README.md) · [E2E 실행 안내](tests/e2e/README.md)

## 개인정보 보호 및 알려진 한계

- 이메일 인증은 수신함 접근을 확인하는 절차입니다. 관계나 개인 정보의 귀속은 공개 페이지에서 별도로 확인합니다. 법적 실명 인증 기능은 제공하지 않습니다.
- EmailJS/Gmail은 수신 주소와 OTP, SerpApi는 이름과 학교가 포함된 검색어, FactChat은 분석 단계에 맞게 선별한 공개 문맥 또는 검증 사실의 참조와 대응 설명 초안을 처리합니다. 보관 범위와 운영 설정은 [운영 가이드](docs/v03-demo-mode.md#발송-데이터-및-보관-한계)에 안내합니다.
- `DFSA_APPROVED_SCOPES` 미설정 시 숭실대 ADSL만 허용합니다. 다른 사이트는 운영자가 HTTPS 범위를 검토해 등록해야 하며, 페이지 구조와 공개 근거에 따라 결과가 달라집니다. 제품 탐색은 정적 HTML을 사용합니다.
- 위험 설명은 사용자의 예방과 대응을 돕기 위한 교육 자료입니다. 실제 공격 탐지, 침해 판정 및 피싱 성공 확률 산출은 제공하지 않습니다.

## 팀원 및 역할

| 팀원 | 담당 |
| --- | --- |
| 정유채 | Module A 연구실 검색, 웹 화면 및 API 연동 |
| 서동균 | Page Explorer, Module B 프로파일링, Orchestrator와 공통 계약 관리 |
| 강영림 | Module C 관계·위험 분석과 대응 가이드 |

GitHub 계정은 [팀원 및 기여 안내](CONTRIBUTING.md)에서 확인할 수 있습니다.

## 프로젝트 문서

- [v0.3 이메일 인증 및 운영 가이드](docs/v03-demo-mode.md) · [v0.3 팀 개발 명세](docs/team-development-spec-v0.3.md) · [저장소 작업 가이드](AGENTS.md)
- [개발 이력 및 이전 버전 실행 안내](docs/legacy-execution-guide.md) · [v0.1 명세](docs/team-development-spec-v0.1.md) · [v0.2 명세](docs/team-development-spec-v0.2.md)
