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

## 2. Variables (설정값) — 없어도 돼요

관심종목, 예비 AI 모델, 시장 전체 칸, 미국 짝꿍이 모두 저장소 파일에 들어 있어요. **Variables 탭에 있는 값은 모두 지우세요.** 남겨 두면 파일보다 그 값이 먼저 쓰여서, 파일을 고쳐도 바뀌지 않아요.

| 바꾸고 싶은 것 | 고칠 곳 |
|---|---|
| 아침 브리핑 관심종목 | `.github/workflows/00-daily-analysis.yml`의 `DEFAULT_STOCK_LIST` |
| 속보·모음 관심종목 | 이 PC `.env`의 `STOCK_LIST` |
| 미국 짝꿍 | `src/morning_brief.py`의 `DEFAULT_PEERS` |

관심종목 (8개): 삼성전자, SK하이닉스, 케이씨, 한진칼, LG전자, F&F, F&F홀딩스, 메리츠금융지주

저장소가 공개라서 이 목록은 다른 사람도 볼 수 있어요. 키 3개는 절대 파일에 적지 말고 위 1번처럼 Secrets에만 넣으세요.

## 3. 무엇이 언제 도나

| 어디서 | 텔레그램으로 오는 것 | 언제 (한국 시간) |
|---|---|---|
| **GitHub** (PC가 꺼져 있어도 옴) | 🌅 아침 브리핑 한 장: 오늘 자세 · 지난밤 미국 · 시장 전체 · 내 종목 · 김용범호 · 미리캐피탈 · 브룩필드 · 밤사이 관심종목 소식 · 밤사이 주요기사 | 평일 08:00 예정 (약 1시간 늦을 수 있음) |
| **이 PC** (켜져 있고 로그인돼 있을 때만) | 🚨 속보: 아주 중요한 기사, 김용범호·미리캐피탈·브룩필드 새 소식, 관심종목 5% 단위 급등락 | 06~23시, 15분마다 확인해서 바로 |
| **이 PC** | 🗞 모음: 관심종목 시세 + 속보가 아닌 소식 한 통 (새 소식이 없으면 안 옴) | 3시간마다 |

- PC 작업 이름은 작업 스케줄러의 `NewsAlertBot`이에요. PC를 다시 켜면 꺼져 있던 동안의 기사를 최대 24시간치까지 모아서 봐요.
- 휴장일에는 아침 브리핑이 오지 않아요.
- 아침에 PC가 켜져 있으면 밤사이 소식이 PC 속보와 아침 브리핑에 겹칠 수 있어요(서로 기록을 공유하지 않음).

- 손으로 바로 돌려 보기: **Actions** 탭 → 왼쪽에서 워크플로 선택 → **Run workflow**
- 잠시 멈추기: 워크플로 선택 → 오른쪽 위 **…** → **Disable workflow**

## 4. 알아 둘 점

- **남겨 둔 다른 워크플로**: `CI`, `Docker Release Publish`, `Docker Manual Publish`는 저절로 돌지 않고 프로그램 검사가 참고해서 남겼어요. 신경 쓰지 않아도 돼요.
- **관심종목을 바꿀 때는 두 곳 모두** 고치세요(위 2번 표의 첫 두 줄).
- 속보를 잠시 멈추려면 (다시 켤 때는 `Enable-ScheduledTask`):
  ```powershell
  Disable-ScheduledTask -TaskName "NewsAlertBot"
  ```
- **무료 사용 시간**: 공개(Public) 저장소는 Actions가 무료로 무제한이에요. 비공개(Private)로 바꿔도 한 달 2,000분까지 무료예요. 평일 아침 한 번만 돌아서 넉넉할 것으로 보여요.
- **저장소에 60일 동안 변경(커밋)이 없으면** GitHub가 일정 실행을 자동으로 멈춰요. 메일이 오면 Actions 탭에서 다시 켜면 돼요.

## 5. AI 무료 한도 나눠 쓰기 (2026-12-14 기준 AI Studio 표)

| 일 | 모델 | 무료 한도 (하루 / 분당) | 하루 예상 사용 |
|---|---|---|---|
| 종목 분석 (평일 아침, 8종목) | `gemini-3.8-flash` → 막히면 `gemini-3.6-flash` → `gemini-3-flash-preview` | 각 20 / 5 | 약 9~27번 (시장 전체 1번 포함, 20번을 넘으면 다음 모델로) |
| 아침 브리핑의 밤사이 뉴스·김용범호·미리캐피탈·브룩필드 | `gemini-3.1-flash-lite` (실패하면 `gemini-3.6-flash`) | 500 / 15 | 약 5번 |
| 속보·모음 (06~23시, 15분마다) | `gemini-3.1-flash-lite` → 막히면 `gemini-3.5-flash-lite` | 각 500 / 15 | 많아야 약 270번 |

- 종목은 하나씩 분석해요(`MAX_WORKERS=1`). 3.8 Flash가 분당 5번까지라 동시에 돌리면 막히기 쉬워요.
- 모델별 한도는 AI Studio → 사용량/비율 제한 화면에서 볼 수 있어요. 한도가 바뀌면 위 모델 이름만 바꾸면 돼요.
