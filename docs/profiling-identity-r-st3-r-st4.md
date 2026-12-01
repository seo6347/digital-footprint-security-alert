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
