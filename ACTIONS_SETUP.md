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

## 2. Variables (설정값) — 6개

| 이름 | 넣을 값 |
|---|---|
| `STOCK_LIST` | `005930.KS,000660.KS,029460.KS,180640.KS,066570.KS` |
| `MORNING_BRIEF_PEERS` | 아래 상자 안의 한 줄 그대로 |
| `GEMINI_MODEL` | `gemini-3.8-flash` |
| `LITELLM_FALLBACK_MODELS` | `gemini/gemini-3.5-flash` |
| `NEWS_ALERT_MODEL` | `gemini/gemini-3.1-flash-lite` |
| `MARKET_REVIEW_ENABLED` | `false` (시장 전체 긴 리뷰는 빼고, 내 종목·김용범호 위주 아침 브리핑만) |

`MORNING_BRIEF_PEERS` 값 (한진칼·LG전자의 미국 짝꿍):
```
180640.KS=DAL|델타항공|미국 대형 항공사 (한진칼은 대한항공 지주회사);066570.KS=WHR|월풀|미국 대표 가전 업체
```

관심종목을 바꿀 때는 이제 `.env`가 아니라 여기 `STOCK_LIST` 값을 고치면 돼요(이 PC에서 직접 돌릴 때는 계속 `.env`).

## 3. 무엇이 언제 도나

| 워크플로 파일 | 하는 일 | 언제 |
|---|---|---|
| `.github/workflows/00-daily-analysis.yml` (매일 주식 분석) | 관심종목 분석 + 아침 한 장 브리핑(김용범호 칸 포함) → 텔레그램 | 평일 08:00 (한국 시간) |
| `.github/workflows/news-alert.yml` (경제뉴스 알림) | 주요기사 + 김용범호 요약 → 텔레그램 | 30분마다 (매시 7분·37분) |

- 손으로 바로 돌려 보기: **Actions** 탭 → 왼쪽에서 워크플로 선택 → **Run workflow**
- 잠시 멈추기: 워크플로 선택 → 오른쪽 위 **…** → **Disable workflow**
- 뉴스 알림의 첫 실행은 지금 나와 있는 기사를 '본 것'으로 기록만 하고 보내지 않아요. 두 번째 실행부터 새 기사가 와요.

## 4. 알아 둘 점

- **이 PC의 작업 스케줄러와 겹치지 않게**: Actions에서 뉴스 알림이 잘 오는 걸 확인하면, 이 PC의 `NewsAlertBot` 작업은 꺼야 같은 기사가 두 번 오지 않아요.
  ```powershell
  Disable-ScheduledTask -TaskName "NewsAlertBot"
  ```
- **무료 사용 시간**: 공개(Public) 저장소는 Actions가 무료로 무제한이에요. 비공개(Private)로 바꾸면 한 달 2,000분까지 무료인데, 30분마다 뉴스 알림(한 달 약 1,440분) + 평일 아침 분석(약 100~200분)이면 거의 다 써요. 비공개로 바꾸면 뉴스 알림을 1시간마다로 줄이는 걸 권해요.
- **GitHub 일정 실행은 몇 분씩 늦을 수 있어요.** 바쁜 시간에는 10~20분 늦기도 해요.
- **저장소에 60일 동안 변경(커밋)이 없으면** GitHub가 일정 실행을 자동으로 멈춰요. 메일이 오면 Actions 탭에서 다시 켜면 돼요.
