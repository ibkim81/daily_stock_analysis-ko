# GitHub Actions로 돌리기 — 설정 넣는 법

아침 브리핑은 **Run workflow 버튼**으로만 돌아요. 평일 06:30에는 cron-job.org가 그 버튼을 대신 눌러요.
GitHub 자체 예약(schedule)은 몇 시간씩 늦을 때가 많아서 쓰지 않아요.

순서: **1. Secrets 넣기 → 2. 버튼으로 시험 → 3. 토큰 만들기 → 4. cron-job.org 알람 걸기**

## 1. Secrets 넣기 — 5개

저장소 → **Settings** → 왼쪽 **Secrets and variables** → **Actions** → **Secrets** 탭 → **New repository secret**

| 이름 | 무엇 | 넣는 모양 |
|---|---|---|
| `GEMINI_API_KEY` | Gemini AI 키 | 키 그대로 |
| `TELEGRAM_BOT_TOKEN` | 텔레그램 봇 토큰 | 토큰 그대로 |
| `TELEGRAM_CHAT_ID` | 알림 받을 텔레그램 채팅 번호 | 숫자 (그룹은 앞에 `-`가 붙음) |
| `STOCK_LIST` | 관심종목 | 쉼표로 구분. 코스피 `.KS`, 코스닥 `.KQ` (예: `005930.KS,000660.KS`) |
| `NEWS_INTERESTS` | 주요관심사 | 쉼표로 구분 (예: `자본시장 대전환,미리캐피탈,브룩필드,팰리서캐피탈`) |

- 하나라도 없으면 분석을 시작하지 않고 실패로 끝나요.
- `자본시장 대전환`(또는 `자대위`, `김용범`), `미리캐피탈`, `브룩필드`, `팰리서캐피탈`은 검색어와 요약 기준을 미리 만들어 둔 주제예요. 다른 이름을 적으면 그 이름으로 뉴스를 찾아요. 이름의 낱말이 모두 들어간 기사만 보니 `2차전지 보조금`처럼 짧게 적으세요.
- 주요관심사가 하나 늘 때마다 새 기사가 있는 날 AI를 한 번 더 불러요.
- Variables 탭의 `STOCK_LIST`는 이제 읽지 않아요. 지워도 돼요.
- 디스코드는 쓰지 않으므로 `DISCORD_WEBHOOK_URL`은 넣지 마세요.

## 2. 버튼으로 시험하기

**Actions** 탭 → **매일 주식 분석** → **Run workflow** → 초록색 **Run workflow**. 휴장일이면 `강제 실행`을 체크하세요.
텔레그램에 아침 브리핑이 오면 성공이에요.

## 3. 버튼 누르는 전용 토큰 만들기

1. GitHub 오른쪽 위 프로필 사진 → **Settings** → 왼쪽 맨 아래 **Developer settings**
2. **Personal access tokens** → **Fine-grained tokens** → **Generate new token**
3. **Token name**: `cron-job-daily-briefing`처럼 알아볼 이름
4. **Expiration**: 원하는 기간. 만료되면 알람이 멈추니 날짜를 달력에 적어 두세요.
5. **Repository access**: **Only select repositories** → 이 저장소 **하나만** 선택
6. **Permissions** → **Repository permissions** → **Actions**를 **Read and write**로. `Metadata: Read-only`는 자동으로 붙어요. 나머지는 건드리지 마세요.
7. **Generate token** → 나온 값을 복사. 이 화면을 벗어나면 다시 볼 수 없어요.

토큰은 cron-job.org의 헤더 칸에만 넣으세요. 저장소 파일이나 채팅에는 적지 마세요.

## 4. cron-job.org 알람 걸기

[cron-job.org](https://cron-job.org)에 로그인 → **Create cronjob**. 헤더와 본문은 **Advanced** 탭에 있어요.

| 항목 | 넣을 값 |
|---|---|
| 제목 (Title) | `아침 브리핑` |
| 주소 (URL) | `https://api.github.com/repos/ibkim81/daily_stock_analysis-ko/actions/workflows/00-daily-analysis.yml/dispatches` |
| 요청 방법 (Request method) | `POST` |
| 헤더 1 | `Authorization` : `Bearer 여기에_토큰` |
| 헤더 2 | `Accept` : `application/vnd.github+json` |
| 헤더 3 | `Content-Type` : `application/json` |
| 헤더 4 | `X-GitHub-Api-Version` : `2022-11-28` |
| 본문 (Request body) | `{"ref":"main","inputs":{"mode":"full","force_run":"false"}}` |
| 실행 시각 | 월~금 06:30 (Custom → crontab `30 6 * * 1-5`) |
| 시간대 (Time zone) | `Asia/Seoul` |

- 저장하기 전에 **Test run**을 누르면 실제로 한 번 실행돼요. 결과가 `204`(또는 `200`)이면 성공이에요.
- `401`: 토큰이 틀렸거나 만료됨 / `403`·`404`: 토큰의 저장소 선택이나 Actions 권한, 또는 주소가 틀림 / `422`: 본문이 틀림 (`mode`와 `force_run` 중 하나라도 빠지면 GitHub가 거절해요)
- 버튼 누르기 자체가 실패하면(토큰 만료 등) GitHub가 시작되지 않아 텔레그램 "실패"도 오지 않아요. cron-job.org의 **실패 알림 메일**을 켜 두세요.

**알람을 더 만들 때**: '아침 브리핑' 알람을 열고 오른쪽 위 **Actions** → **Clone**을 누르면 헤더와 토큰까지 그대로 복사돼요. 복사한 알람은 꺼져 있으니, 칸을 고친 뒤 **Enable job**을 켜고 저장하세요.

**토요일 '아이디어 주간 점검' 알람**: 같은 토큰으로 알람을 하나 더 만드세요. 헤더 4개와 시간대는 위와 같고, 아래 칸만 달라요.

| 항목 | 넣을 값 |
|---|---|
| 제목 (Title) | `아이디어 주간 점검` |
| 주소 (URL) | `https://api.github.com/repos/ibkim81/daily_stock_analysis-ko/actions/workflows/idea-weekly.yml/dispatches` |
| 본문 (Request body) | `{"ref":"main"}` |
| 실행 시각 | 토요일 07:00 (Custom → crontab `0 7 * * 6`) |

**월~토 '국제금융센터 주요뉴스' 알람**: 이것도 같은 토큰으로 하나 더 만드세요. 헤더 4개와 시간대는 위와 같아요.

| 항목 | 넣을 값 |
|---|---|
| 제목 (Title) | `국제금융센터 주요뉴스` |
| 주소 (URL) | `https://api.github.com/repos/ibkim81/daily_stock_analysis-ko/actions/workflows/kcif-daily.yml/dispatches` |
| 본문 (Request body) | `{"ref":"main"}` |
| 실행 시각 | 월~토 08:30 (Custom → crontab `30 8 * * 1-6`) |

- 8시 30분에 아직 안 올라왔으면 9시 20분이 지날 때까지 10분마다 다시 봐요.
- GitHub 서버 가운데 일부는 국제금융센터에 연결되지 않아요. 그러면 다른 서버가 이어받아요(모두 세 대). 끝까지 안 되면 텔레그램으로 알려 줘요.
- 알람이 잘 되면 이 PC의 `.env`에 `NEWS_ALERT_KCIF=false`를 넣어 PC 봇 쪽은 끄세요. 둘 다 켜 두면 같은 소식이 두 번 와요.

## 5. 실패 알림

아래 중 하나라도 생기면 텔레그램으로 "실패" 한 줄과 실행 기록 링크가 와요.

- Secrets가 빠짐, 설치 실패, 시간 초과, 취소
- 밤사이 뉴스 고르기 실패, 종목 일부 분석 실패, 시장 전체 리뷰 실패, 텔레그램 발송 실패

일부만 실패하면 나머지로 만든 브리핑과 "실패" 알림이 함께 올 수 있어요.
언론사 한 곳의 뉴스 목록을 못 받은 정도는 실패로 치지 않아요. 텔레그램 토큰이나 채팅 번호가 틀리면 "실패" 알림도 못 보내요.

## 6. 무엇이 언제 도나

| 어디서 | 텔레그램으로 오는 것 | 언제 (한국 시간) |
|---|---|---|
| **GitHub** (PC가 꺼져 있어도 옴) | 🌅 아침 브리핑 한 장: 오늘 자세 · 지난밤 미국 · 시장 전체 · 아이디어 판정(정해진 날만) · 내 종목 · 주요관심사 · 밤사이 관심종목 소식 · 밤사이 주요기사 | 평일 06:30에 시작, 분석이 끝나면 도착 |
| **GitHub** | 🧭 아이디어 주간 점검: 등록해 둔 시장 아이디어가 아직 맞는지, 한 주 전과 비교 | 토요일 07:00 |
| **GitHub** | 🌐 국제금융센터 주요뉴스: 그날 올라온 '국제금융속보' 요약 | 월~토 08:30, 늦게 올라오는 날은 9시 30분쯤까지 |
| **이 PC** (켜져 있고 로그인돼 있을 때만) | 🚨 속보: 아주 중요한 기사, 주요관심사 새 소식, 관심종목 5% 단위 급등락 | 06~23시, 15분마다 확인해서 바로 |
| **이 PC** | 🗞 모음: 관심종목 시세 + 속보가 아닌 소식 한 통 (새 소식이 없으면 안 옴) | 3시간마다 |

- PC 작업 이름은 작업 스케줄러의 `NewsAlertBot`이에요. PC를 다시 켜면 꺼져 있던 동안의 기사를 최대 24시간치까지 모아서 봐요.
- 휴장일에는 아침 브리핑이 오지 않아요.
- 아침에 PC가 켜져 있으면 밤사이 소식이 PC 속보와 아침 브리핑에 겹칠 수 있어요(서로 기록을 공유하지 않음).

- 아침 브리핑, 아이디어 주간 점검, 국제금융센터 주요뉴스 잠시 멈추기: cron-job.org에서 그 알람을 끄세요.

## 7. 알아 둘 점

- **남겨 둔 다른 워크플로**: `CI`, `Docker Release Publish`, `Docker Manual Publish`는 저절로 돌지 않고 프로그램 검사가 참고해서 남겼어요. 신경 쓰지 않아도 돼요.
- **관심종목·주요관심사를 바꿀 때는 두 곳 모두** 고치세요. 아침 브리핑은 GitHub Secrets, 속보·모음은 이 PC `.env`의 `STOCK_LIST`·`NEWS_INTERESTS`를 읽어요(PC는 GitHub Secrets를 읽을 수 없음). `.env`에 `NEWS_INTERESTS`가 없으면 미리 만들어 둔 세 주제를 모두 봐요.
- 미국 짝꿍은 `src/morning_brief.py`의 `DEFAULT_PEERS`에 있고, Secret `MORNING_BRIEF_PEERS`로 바꿀 수 있어요.
- **공개 저장소라서** 실행 기록은 다른 사람도 볼 수 있어요. 종목 코드와 주요관심사 낱말은 `***`로 가리고 보고서 파일도 올리지 않지만, 종목 이름과 기사 제목은 기록에 보일 수 있어요.
- 속보를 잠시 멈추려면 (다시 켤 때는 `Enable-ScheduledTask`):
  ```powershell
  Disable-ScheduledTask -TaskName "NewsAlertBot"
  ```
- **무료 사용 시간**: 공개(Public) 저장소는 Actions가 무료로 무제한이에요. 비공개(Private)로 바꿔도 한 달 2,000분까지 무료예요. 평일 아침 한 번만 돌아서 넉넉할 것으로 보여요.

## 8. AI 무료 한도 나눠 쓰기 (2026-12-14 기준 AI Studio 표)

| 일 | 모델 | 무료 한도 (하루 / 분당) | 하루 예상 사용 |
|---|---|---|---|
| 종목 분석 (평일 아침, 8종목) | `gemini-3.8-flash` → 막히면 `gemini-3.6-flash` → `gemini-3-flash-preview` | 각 20 / 5 | 약 9~27번 (시장 전체 1번 포함, 20번을 넘으면 다음 모델로) |
| 아침 브리핑의 밤사이 뉴스·주요관심사 | `gemini-3.1-flash-lite` (실패하면 `gemini-3.6-flash`) | 500 / 15 | 약 5번 |
| 속보·모음 (06~23시, 15분마다) | `gemini-3.1-flash-lite` → 막히면 `gemini-3.5-flash-lite` | 각 500 / 15 | 많아야 약 270번 |

- 종목은 하나씩 분석해요(`MAX_WORKERS=1`). 3.8 Flash가 분당 5번까지라 동시에 돌리면 막히기 쉬워요.
- 모델별 한도는 AI Studio → 사용량/비율 제한 화면에서 볼 수 있어요. 한도가 바뀌면 위 모델 이름만 바꾸면 돼요.
