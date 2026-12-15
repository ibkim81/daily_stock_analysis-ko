# GitHub Actions로 돌리기 — 설정 넣는 법

GitHub Actions는 이 PC의 `.env` 파일을 읽지 않아요. `.env`는 비밀번호 같은 값이 들어 있어서 GitHub에 올라가지 않기 때문이에요.
그래서 `.env`에 넣었던 값을 GitHub 저장소 설정 화면에 한 번 옮겨 적어야 해요.

**어디서**: 저장소 → **Settings** → 왼쪽 **Secrets and variables** → **Actions**

- **Secrets 탭** (비밀값, 넣은 뒤에는 아무도 다시 볼 수 없음) → **New repository secret**
- **Variables 탭** (일반 설정값) → **New repository variable**

## 1. Secrets (비밀값) — 3개

값은 이 PC의 `daily_stock_analysis-ko\.env`에서 같은 이름 줄의 `=` 뒤를 복사하세요.

| 이름 | 무엇 |
|---|---|
| `GEMINI_API_KEY` | Gemini AI 키 |
| `TELEGRAM_BOT_TOKEN` | 텔레그램 봇 토큰 (@ib_market_support_briefing_bot) |
| `TELEGRAM_CHAT_ID` | 알림 받을 텔레그램 채팅 번호 |

> 디스코드는 지금 쓰지 않으므로 `DISCORD_WEBHOOK_URL`은 넣지 마세요. 넣지 않으면 디스코드로는 안 가요.

## 2. Variables (설정값)

| 이름 | 넣을 값 |
|---|---|
| `STOCK_LIST` | `005930.KS,000660.KS,029460.KS,180640.KS,066570.KS,383220.KS,007700.KS` |
| `MORNING_BRIEF_PEERS` | 아래 상자 안의 한 줄 그대로 |
| `GEMINI_MODEL` | `gemini-3.8-flash` |
| `LITELLM_FALLBACK_MODELS` | `gemini/gemini-3.6-flash,gemini/gemini-3-flash-preview` |
| `NEWS_ALERT_MODEL` | `gemini/gemini-3.1-flash-lite` |
| `NEWS_ALERT_ON_ACTIONS` | 보통은 안 넣어도 돼요. 뉴스 브리핑을 잠시 멈추고 싶을 때만 `false` |
| `MARKET_REVIEW_ENABLED` | `false` (시장 전체 긴 리뷰는 빼고, 내 종목·김용범호 위주 아침 브리핑만) |

`MORNING_BRIEF_PEERS` 값 (한진칼·LG전자·F&F·F&F홀딩스의 미국 짝꿍):
```
180640.KS=DAL|델타항공|미국 대형 항공사 (한진칼은 대한항공 지주회사);066570.KS=WHR|월풀|미국 대표 가전 업체;383220.KS=NKE|나이키|미국 대표 스포츠·패션 브랜드 (F&F는 MLB·디스커버리 의류);007700.KS=NKE|나이키|미국 대표 스포츠·패션 브랜드 (F&F홀딩스는 F&F 지주회사)
```

관심종목 (7개): 삼성전자, SK하이닉스, 케이씨, 한진칼, LG전자, F&F, F&F홀딩스

관심종목을 바꿀 때는 이제 `.env`가 아니라 여기 `STOCK_LIST` 값을 고치면 돼요(이 PC에서 직접 돌릴 때는 계속 `.env`).

## 3. 무엇이 언제 도나

하나의 워크플로(`.github/workflows/00-daily-analysis.yml`, 매일 주식 분석)가 GitHub 서버에서 돌아요. **이 PC가 꺼져 있어도 돼요.**

| 작업 | 텔레그램으로 오는 것 | 언제 (한국 시간) |
|---|---|---|
| `analyze` | 아침 브리핑 한 장: 오늘 자세 · 지난밤 미국 · 내 종목 · 김용범호 · 미리캐피탈 · 밤사이 관심종목 소식 · 밤사이 주요기사 | 평일 08:00 |
| `news` | 관심종목 시세 + 그 뒤 새로 나온 소식(관심종목·김용범호·미리캐피탈·주요기사)을 한 통으로 묶은 경제 브리핑 (새 소식이 없으면 안 옴) | 06~22시대, 30분마다 시도 |

- 실제로는 GitHub 사정으로 일정이 늦거나 건너뛰어요. 2026-12-14~15 기록으로는 뉴스가 약 1시간 반~3시간 간격, 아침 분석이 약 1시간 늦게 돌았어요. 늦게 돌아도 그동안 나온 기사를 최대 24시간치까지 모아서 봐요.
- 휴장일에는 아침 브리핑 대신 뉴스 브리핑으로 와요.

- 손으로 바로 돌려 보기: **Actions** 탭 → 왼쪽에서 워크플로 선택 → **Run workflow**
- 잠시 멈추기: 워크플로 선택 → 오른쪽 위 **…** → **Disable workflow**
- 뉴스 브리핑만 바로 시험하기: **Run workflow**에서 실행 방식 `news` 선택. 첫 실행은 '연결 완료' 메시지만 보내고 지금 기사는 '본 것'으로 기록해요. 두 번째 실행부터 새 소식이 와요.

## 4. 알아 둘 점

- **한 곳에서만 돌리기**: GitHub와 이 PC 작업 스케줄러(`NewsAlertBot`)가 둘 다 돌면 같은 기사가 두 번 와요. GitHub에서 '연결 완료' 메시지가 온 것을 확인한 뒤 이 PC 작업을 끄세요.
  ```powershell
  Disable-ScheduledTask -TaskName "NewsAlertBot"
  ```
- **무료 사용 시간**: 공개(Public) 저장소는 Actions가 무료로 무제한이에요. 비공개(Private)로 바꾸면 한 달 2,000분까지 무료인데, 30분마다 뉴스 알림(한 달 약 1,440분) + 평일 아침 분석(약 100~200분)이면 거의 다 써요. 비공개로 바꾸면 뉴스 알림을 1시간마다로 줄이는 걸 권해요.
- **저장소에 60일 동안 변경(커밋)이 없으면** GitHub가 일정 실행을 자동으로 멈춰요. 메일이 오면 Actions 탭에서 다시 켜면 돼요.

## 5. AI 무료 한도 나눠 쓰기 (2026-12-14 기준 AI Studio 표)

| 일 | 모델 | 무료 한도 (하루 / 분당) | 하루 예상 사용 |
|---|---|---|---|
| 종목 분석 (평일 아침, 7종목) | `gemini-3.8-flash` → 막히면 `gemini-3.6-flash` → `gemini-3-flash-preview` | 각 20 / 5 | 약 7~21번 (20번을 넘으면 다음 모델로) |
| 아침 브리핑 김용범호·미리캐피탈 칸 | 뉴스 알림이 만든 요약 재사용 (없으면 `gemini-3.6-flash` 2번) | 20 / 5 | 0~2번 |
| 뉴스 알림 (06~23시, 30분마다) | `gemini-3.1-flash-lite` → 막히면 `gemini-3.5-flash-lite` | 각 500 / 15 | 많아야 약 140번 |

- 종목은 하나씩 분석해요(`MAX_WORKERS=1`). 3.8 Flash가 분당 5번까지라 동시에 돌리면 막히기 쉬워요.
- 모델별 한도는 AI Studio → 사용량/비율 제한 화면에서 볼 수 있어요. 한도가 바뀌면 위 모델 이름만 바꾸면 돼요.
