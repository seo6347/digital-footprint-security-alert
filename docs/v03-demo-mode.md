# v0.3 제한 시연과 이메일 인증

## 운영 준비

1. Render의 기존 Docker 서비스, 단일 인스턴스와 단일 worker를 유지한다. 호스트, HTTPS, Basic Auth 설정은 [README](../README.md)의 Render 절을 따른다.
2. EmailJS 대시보드에서 Gmail을 연결하고 서비스 ID를 `dfsa_email_service`로 설정한다. 템플릿 ID는 `dfsa_email_verification`, To Email은 `{{to_email}}`, 본문은 “DFSA 인증번호는 {{otp_code}}입니다. 5분 안에 입력해 주세요.”로 지정한다. 제목에는 번호를 넣지 않고 CC, BCC, 자동 회신은 비운다. [템플릿 변수](https://www.emailjs.com/docs/user-guide/dynamic-variables-templates/)와 아래의 기록 설정을 먼저 확인한다. 연결 중 테스트 전송 옵션은 별도 승인 전까지 끈다.
3. EmailJS Account → Security에서 [비브라우저 요청](https://github.com/emailjs-com/emailjs-nodejs)과 [Private Key 인증](https://www.emailjs.com/docs/sdk/options/)을 활성화한다. Render의 기존 Web Service → Environment에서 EmailJS Account의 Public Key와 Private Key를 각각 `DFSA_EMAILJS_PUBLIC_KEY`, `DFSA_EMAILJS_PRIVATE_KEY`에 등록한다. 기존 `DFSA_OTP_SECRET`은 유지하고 없을 때만 비밀번호 관리자로 독립적인 무작위 값(32자 이상)을 생성한다. 기존 `DFSA_EMAIL_API_KEY`, `DFSA_EMAIL_FROM`은 제거한다. Gmail 비밀번호나 OAuth 토큰은 DFSA에 저장하지 않는다. 두 키 모두 서버 전용이며 누락 시 인증을 비활성화한다.
4. `DFSA_DEMO_TARGETS`, `DFSA_DEMO_MODE`, `DFSA_V03_LIVE_ENABLED`를 제거한다. 남아 있어도 v0.3 HTTP 인증 정책을 바꾸지 않는다. 기존 비밀번호, 허용 호스트, SerpApi, B/C 키와 모델 설정은 유지한다.
5. `DFSA_APPROVED_SCOPES` 미설정 시 숭실대 ADSL만 허용한다. 설정 시 전체 목록을 JSON 배열로 대체한다. 예시는 `["https://adsl.ssu.ac.kr/","https://lab.example.org/"]`이다. 두 번째 주소는 합성 예시다. 실제 추가 전에 기관 공식 연구실 여부, 정확한 HTTPS 경로, robots 및 구성원 페이지 구조를 검토한다. 다른 기관의 검색·추출 성공은 보장하지 않는다.
6. 오프라인 검증 결과를 검토한 뒤 승인받아 코드와 환경변수를 함께 전환한다. 구 버전에서 먼저 목록을 제거하지 않는다. 장애 시 이전 배포와 그에 맞는 환경 설정을 함께 복원한다. 프로젝트 종료 시 서비스와 키를 폐기한다.

## 발송 데이터 및 보관 한계

- 서버만 [EmailJS REST API](https://www.emailjs.com/docs/rest-api/send/)를 호출한다. JSON의 user_id와 accessToken은 각각 Public Key와 Private Key다. service_id와 template_id는 서버에 고정하며 template_params에는 to_email과 6자리 문자열 otp_code만 전달한다. 이름·학교·분석 정보는 보내지 않는다. HTTP 200과 OK는 요청 접수만 뜻한다. 실제 수신은 별도로 확인한다.
- [무료 플랜](https://www.emailjs.com/pricing/)은 월 200건이며 대시보드 상세 이력과 입력 변수 보관 기간은 7일이다. 수신 주소와 인증번호도 기록될 수 있으므로 발송 전 **템플릿 Settings에서 이메일 이력 저장을 끄고** [Save Contacts](https://www.emailjs.com/docs/user-guide/collecting-contacts/)도 해제한다. [개인정보 처리방침](https://www.emailjs.com/legal/privacy-policy/)은 활성 계정 데이터 보관 기간을 30일로 설명하고 요청 메타데이터를 Events에 기록한다고 명시한다. 이력 비활성화가 모든 기록 삭제를 보장하지 않는다.
- DFSA는 OTP 원문을 저장하거나 로그로 출력하지 않는다. 5분 만료는 서버 검증에만 적용된다. Gmail 보낸편지함과 수신자 사서함에 주소와 코드가 남을 수 있다. 전용 계정을 사용하고 시연 후 발신 계정의 불필요한 인증 메일과 잔여 EmailJS 이력을 정리한다. [Gmail 휴지통](https://support.google.com/mail/answer/7401?hl=ko)에서는 삭제 후 최대 30일 동안 남을 수 있다. 수신자의 사본은 DFSA가 삭제할 수 없다.

## 로컬 실행

저장소 루트에서 Python 3.12 가상환경을 활성화한다. 최초 실행 시 아래 명령으로 의존성을 설치하고 .env를 준비한다. 실제 값은 Git과 Docker에서 제외된 .env에만 입력한다. Render에는 파일을 복사하지 않고 Environment에 개별 등록한다.

```powershell
python -m pip install -r requirements.txt python-dotenv
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
# .env 편집 후 실행한다. python-dotenv는 로컬 --env-file 옵션용이다.
python -m uvicorn dfsa.service.api_v03:create_app --factory --app-dir src --env-file .env --host 127.0.0.1 --port 8000
```

http://127.0.0.1:8000 에서 확인한다. 로컬에서도 실제 발송과 분석에는 사용자 승인이 필요하다. 합성 발송기는 테스트에서만 주입한다.

## EmailJS 서버 진단과 승인 후 1회 발송

- Server-side 및 Private Key 필수 설정을 유지한다. 대시보드 Test It과 Python 서버 요청은 별개다. 대시보드에서 403이 발생해도 서버 응답을 따로 확인한다. 실행 중인 서버는 시작 시에만 키를 읽는다. 환경변수가 이미 설정돼 있으면 --env-file 값보다 우선한다. 키 변경이나 코드 갱신 후에는 기존 세션 만료를 고려해 재시작한다.
- 전송 시 서버에 HTTP 상태와 고정 분류만 남긴다. `403 private_key_rejected`는 제공자가 Private Key 누락 또는 오류를 명시한 경우다. 같은 계정의 두 키와 실행 환경을 확인한다. 그 외 `403 access_denied`는 서버 요청 허용 등 접근 설정을 확인한다. `429 rate_limited`는 공급자 제한이고 `none timeout`은 응답을 확인하지 못한 경우다. `200 accepted`도 받은편지함 도착을 보장하지 않는다. DFSA 자체 제한이나 입력 오류는 EmailJS에 요청하지 않으므로 이 로그가 없다.
- 배포 후 Basic Auth로 로그인하고 `/api/v03/config`에서 `mode=email`과 `ready=true`를 확인한다. 이는 설정 여부만 나타낸다. 발송 검증은 별도 승인 후 GUI에서 본인 주소로 한 번만 진행한다. 키, 인증번호, 수신 주소, 응답 원문은 진단 자료에 남기지 않는다.

## 확인 절차와 한계

- 접속 비밀번호는 시연 접근을 제한한다. 본인 분석과 외부 전송에 동의한 뒤 이메일로 받은 6자리를 입력한다. EmailJS와 Gmail이 수신 주소와 인증번호를 처리한다. 검색에는 이름과 학교만 사용한다.
- 번호는 5분, 인증 후 새 분석 시작 권한은 10분 동안 유효하다. 동일 브라우저의 새 발송은 이전 인증을 대체한다. 입력을 바꾸면 재인증한다. 시작 시 1회 소비하며 같은 분석의 후보 선택과 확인·보류·재개에는 다시 요구하지 않는다.
- 재발송 간격은 60초, 이메일별·브라우저 세션별 15분당 5회, 프로세스 전체 초당 1회 및 최근 31일간 150회다. 계정의 다른 요청과 테스트를 위해 50회를 남긴다. 로컬과 Render 간 집계는 공유되지 않으므로 재시작 전후 EmailJS 대시보드에서 실제 잔여량을 확인한다. 실패한 발송도 집계한다. 15분 내 5회 오입력 시 마지막 실패부터 15분간 잠근다. 재발송으로 실패 횟수가 초기화되지 않는다. 재시작하면 서버 메모리의 인증·분석 세션과 제한 기록이 사라진다.
- 선택 가능한 승인 후보가 하나면 자동 진행하고 여러 개면 직접 선택한다. 검색 키 누락, 공급자 오류·한도, 후보 없음, 범위 불일치는 원인을 표시하고 등록한 URL만 직접 승인할 수 있다. DFSA 자체 요청 제한은 복구 대상에서 제외한다. 직접 분석은 검색 성공으로 표시하지 않는다. robots, HTTPS, redirect, SSRF와 탐색 예산 규칙은 양쪽에 동일하게 적용한다.
- 이메일 인증은 수신함 접근을 확인한다. Membership과 Ownership은 공개 프로필과 자료 귀속을 별도로 검증한다. 법적 실명이나 국가 신원을 증명하지 않는다. 과거 ADSL에서 user_confirmed로 복구된 개인 정보도 유일한 공개 이메일 일치가 없으면 보류된다. 이때 웹 경로에서는 B Gateway와 C 분석을 건너뛰므로 기관 문맥도 제한될 수 있다. 귀속 검증을 통과하면 기존 B/C Hybrid와 키 누락·오류 시 Rule fallback을 사용한다.
- 실제 메일은 별도 승인된 본인 주소로 1회만 검증한다. ADSL Live Test도 별도 승인 후 1회만 진행한다. 재발송 없이 같은 인증으로 분석하려면 두 승인을 미리 받고 10분 안에 시작한다. 실서비스에는 기관 SSO 등 추가 인증, 영속적인 요청 제한, 메일 사업자를 포함한 개인정보 보관 정책 및 모니터링 검토가 필요하다.
