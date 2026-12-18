# DFSA v0.3 GUI 실행

이름·학교·이메일로 시작하는 v0.3 GUI는 `dfsa.service.api_v03:create_app`에서 제공한다. 사전 승인 목록을 설정하면 기본 GUI가 승인된 대상과 범위에서 실제 분석을 시작한다. 해당 목록이나 고급 모드 설정이 없으면 외부 분석은 비활성이다. 서버가 설정을 읽고, 브라우저에는 기능 사용 가능 여부를 전달한다.

## 서버 설정

운영자는 대상별로 이름, 공식 학교명, 정확한 이메일, 검토한 HTTPS 연구실 Main URL을 등록하기 전에 SerpApi 검색, 해당 범위 탐색 및 B/C 외부 전송 동의를 확보한다. `DFSA_DEMO_TARGETS`는 아래 형태의 JSON 배열이다. 아래 값은 구조를 설명하기 위한 합성 예시다.

```json
[
  {
    "subject": {
      "name": "Example Researcher",
      "organization": "Example University",
      "email": "researcher@example.org"
    },
    "scope_url": "https://lab.example.org/"
  }
]
```

- 서버 환경변수에 `DFSA_DEMO_TARGETS`, `SERPAPI_API_KEY`, `DFSA_LLM_API_KEY`, `DFSA_C_FACTCHAT_API_KEY`를 설정한다. 모델은 `DFSA_LLM_MODEL`, `DFSA_C_FACTCHAT_MODEL`로 지정할 수 있다. B와 C에는 각각 발급된 키를 사용한다. 기존 `DFSA_DEMO_MODE=1`도 같은 경로를 명시적으로 켠다. `DFSA_DEMO_MODE=0`이면 목록 기반 자동 실행을 끈다.
- 로컬 `.env` 방식을 쓰려면 `.env.example`의 변수명을 복사해 ignored `.env`를 작성하고 `python-dotenv`를 설치한 뒤 아래 기동 명령에 `--env-file .env`를 추가한다. `.env`는 저장소 루트에 두고 `frontend/`에는 두지 않는다. 서버에 이미 설정된 환경변수가 우선한다.
- 앱은 로컬 PC의 루프백에서 실행한다. 서버 등록 목록은 데이터 전송 허용 범위이며 계정 인증을 제공하지 않는다.

저장소 루트에서 먼저 `python -m pip install -r requirements.txt`로 의존성을 설치한다. Windows PowerShell에서는 다음 명령을 실행한다.

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -m uvicorn dfsa.service.api_v03:create_app --factory --host 127.0.0.1 --port 8000
```

Linux Bash에서는 다음 명령을 실행한다.

```bash
export PYTHONPATH="$PWD/src"
python -m uvicorn dfsa.service.api_v03:create_app --factory --host 127.0.0.1 --port 8000
```

브라우저에서 `http://127.0.0.1:8000`을 연다. 등록된 세 입력이 일치하면 승인된 검색 후보만 자동 선택한다. 일치하는 후보가 하나로 정해지지 않으면 사이트 탐색을 시작하지 않는다. 기존 robots, 탐색 예산, Membership, Ownership 검증을 적용한다. Membership 확인이 필요한 경우 후보와 원문 근거를 표시해 확인·거절·보류를 받는다. 확인하거나 거절하면 기존 탐색 기록과 B/C 전송 승인을 유지한 채 같은 세션에서 재개한다. 보류하면 세션이 대기 상태를 유지한다. 반증이나 근거 부족으로 개인 귀속이 성립하지 않으면 기존 정책에 따라 제한된 결과를 표시할 수 있다.

SerpApi 키가 없으면 기본 분석을 시작할 수 없다. B 또는 C 키가 없으면 해당 모듈만 Rule 방식으로 실행한다. Gateway 실행 오류 시에도 기존 Rule fallback을 사용한다. UI에서 결과의 `success`만으로 실제 개인화 적용을 판단할 수는 없다.

## 고급 검증 모드

`DFSA_V03_LIVE_ENABLED=1`로 설정하고 `DFSA_DEMO_MODE`는 해제하거나 `0`으로 설정한다. 고급 검증 모드는 목록 기반 기본 실행보다 우선하며, 기존 `DFSA_DEMO_MODE=1`이 명시되면 승인 목록 경로를 사용한다. 고급 모드는 입력 대상의 동의, 외부 검색, 연구실 및 B/C 전송 승인을 각각 받는다. 검색을 거절하거나 검색 키가 없으면 검토된 기본 사이트 직접 승인으로 계속할 수 있다. 구성원 확인이 필요한 경우 근거를 보고 확인·거절·보류하며, 같은 세션에서 재개할 수 있다. 결과와 세션은 메모리에 유지된다.
