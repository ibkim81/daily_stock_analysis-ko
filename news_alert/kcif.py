# -*- coding: utf-8 -*-
"""
국제금융센터(KCIF) '국제금융속보' 요약

매일 아침 홈페이지에 올라오는 국제금융속보의 주요 뉴스를 요약해 텔레그램으로 한 통 보냅니다.
- PC 가 꺼져 있어도 오도록 GitHub Actions(.github/workflows/kcif-daily.yml)가 월~토 아침에 한 번 실행합니다:
  python -m news_alert.kcif (보내지 않고 화면에만 보려면 --dry-run)
  홈페이지에 연결조차 안 되는 GitHub 서버에 걸리면 이 파일을 실행하기 전에 다른 서버로 넘깁니다.
- PC 뉴스 봇(bot.py)도 보낼 수 있습니다. 두 번 오지 않게 PC 의 .env 에 NEWS_ALERT_KCIF=false 를 넣어 끕니다.
- 올라오는 시간대(월~토 아침)에만 목록을 확인하고, 그날 속보를 보내면 다음 날까지 접속하지 않습니다.
- robots.txt 가 일반 자동 수집을 반기지 않으므로 접속을 최소로 합니다: 목록 한 쪽, 오늘 글이 있을 때만 본문 한 쪽.
  홈페이지가 접속을 거절하면 우회하지 않습니다. PDF 는 받지 않습니다.
- 시장 수치는 원문 그대로 옮깁니다. AI가 다시 쓴 문장은 한 줄씩 원문과 대조해, 다르면 그 줄은 원문을 씁니다.
"""
from __future__ import annotations

import html
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from time import sleep
from typing import Callable, Optional, Sequence

import requests

logger = logging.getLogger("news_alert")

KST = timezone(timedelta(hours=9))
SITE = "https://www.kcif.or.kr"
LIST_URL = f"{SITE}/annual/reportList?mn=001002"
UA = {"User-Agent": "personal-news-reader/1.0"}
# 속보 알림 메일 28통(2026-10~2027-01)이 모두 월~토 07:44~08:51(한국 시간)에 왔고, 메일에 이 글 주소가 들어 있어
# 글은 그 전에 올라온다. 24통이 08:30 전이라 GitHub 알람은 08:30 에 맞추고, 늦는 날만 LOOK_AGAIN 초마다 다시 본다.
CHECK_FROM, CHECK_UNTIL = time(8, 0), time(9, 20)
LOOK_AGAIN = 600
NEWS, VIEWS, MARKET = "주요뉴스", "해외시각", "국제금융시장"
LABEL = "🌐 <b>[국제금융센터 주요뉴스]</b>"
LINE_LIMIT = 160         # 한 줄 글자 수(모두 더해도 텔레그램 한 통 4096자를 넘지 않게)


@dataclass
class Section:
    title: str
    items: list[str] = field(default_factory=list)


@dataclass
class Letter:
    day: date
    sections: dict[str, Section]
    url: str


# ---------------------------------------------------------------- 가져오기
def _get(url: str) -> str:
    r = requests.get(url, headers=UA, timeout=20)
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


def find_report(page: str, day: date) -> str:
    """목록에서 그날 '국제금융속보' 글 주소. 아직 없으면 빈 문자열."""
    for entry in re.split(r"<h5[^>]*tit_bar[^>]*>", page)[1:]:
        m = re.search(r"reportView\?rpt_no=(\d+)", entry)
        if m and entry.lstrip().startswith("국제금융속보") and f"<span>{day:%Y.%m.%d}</span>" in entry:
            return f"{SITE}/annual/reportView?rpt_no={m.group(1)}&mn=001002"
    return ""


def fetch_letter(day: date) -> Optional[Letter]:
    """그날 속보. 아직 안 올라왔으면 None."""
    page = _get(LIST_URL)
    if "tit_bar" not in page:
        raise ValueError("목록 형식이 바뀜")
    url = find_report(page, day)
    if not url:
        return None
    m = re.search(r'<div class="cont_area[^>]*>(.*?)</div>', _get(url), re.S)
    return Letter(day, parse_sections(m.group(1) if m else ""), url)


# ---------------------------------------------------------------- 본문 나누기
def parse_sections(content: str) -> dict[str, Section]:
    """'■ 제목 / ○ 항목' 꼴의 본문을 칸별로 나눈다. 글머리표 없는 줄은 앞 항목에 이어 붙인다."""
    text = re.sub(r"\s+", " ", content)
    text = re.sub(r"<br\s*/?>|</(?:td|tr|p|div|li)>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    sections: dict[str, Section] = {}
    current: Optional[Section] = None
    for line in (" ".join(raw.split()) for raw in text.split("\n")):
        if line.startswith("■"):
            name, _, title = line.lstrip("■ ").partition(":")
            current = sections.setdefault(name.replace(" ", ""), Section(title.strip()))
        elif current is None or not line:
            continue
        elif line[0] in "○ㅇ◦":
            current.items.append(line[1:].strip())
        elif line[0] == "※":
            current.items.append(line)
        elif current.items:
            current.items[-1] += " / " + line
        else:
            current.title += " " + line
    return sections


# ---------------------------------------------------------------- 요약
def _numbers(text: str) -> set[float]:
    return {float(n) for n in re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text))}


def source_lines(letter: Letter) -> dict[str, str]:
    """다시 쓸 원문 줄. 번호의 앞 글자가 칸이다(N 주요뉴스, V 해외시각, M 금융시장)."""
    out = {}
    for prefix, name, limit in (("N", NEWS, 8), ("V", VIEWS, 4), ("M", MARKET, 4)):
        s = letter.sections.get(name)
        if s:
            # 금융시장 제목(지수·금리 등락)과 ※ 환율 줄은 숫자라서 AI에 맡기지 않고 원문 그대로 쓴다
            lines = ([] if prefix == "M" else [s.title]) + [i for i in s.items if not i.startswith("※")]
            out |= {f"{prefix}{n}": line for n, line in enumerate([x for x in lines if x][:limit], 1)}
    return out


def rewrite(source: dict[str, str], llm_json: Callable[[str], object]) -> dict[str, tuple[str, str]]:
    """줄마다 쉬운 문장으로 다시 쓴다. 돌려주는 값: {번호: (견줄 원문, 새 문장)}"""
    numbered = "\n".join(f"{k}: {v}" for k, v in source.items())
    prompt = f"""너는 국제 금융 뉴스를 쉬운 한국어로 옮기는 편집자다. 아래는 국제금융센터 속보를 한 줄씩 나눈 것이다.
한국 주식에 투자하는 개인이 휴대폰에서 빨리 읽게, 줄마다 짧고 쉬운 한 문장('~했습니다' 말투)으로 다시 써라.
번호를 하나도 빠뜨리지 않는다.

- 한 줄은 그 줄에 있는 내용만으로 쓴다. 다른 줄과 섞지 않는다.
- 누가, 무엇을, 어느 나라, 얼마나, 왜를 원문 그대로 지킨다. 무엇인지 좁혀 주는 말(예: '근원 물가'의 '근원')을
  빼거나 다른 말로 바꾸지 않는다.
- 원문에 없는 나라·기관·직함·숫자·원인·평가를 보태지 않는다. 뜻이 분명하지 않으면 원문 표현을 그대로 쓴다.
- 예정·전망·방침·가능성은 이미 일어난 일처럼 쓰지 않는다.
- '美', '對中' 같은 한자 약자는 '미국', '중국에 대한'처럼 푼다. FOMC, AI, PMI, 연준처럼 익숙한 줄임말은 그대로 둔다.

원문:
{numbered}

JSON으로만 답하라: {{"lines": {{"N1": "...", "N2": "..."}}}}"""
    data = llm_json(prompt)
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, dict):
        return {}
    return {k: (source[k], " ".join(str(v).split())) for k, v in lines.items() if k in source and v}


def check(
    written: dict[str, tuple[str, str]], llm_json: Callable[..., object], models: Sequence[Optional[str]] = (None,)
) -> dict[str, str]:
    """새 문장을 원문과 한 줄씩 대조해, models 가 모두 맞다고 한 것만 남긴다.

    가벼운 모델은 저마다 놓치는 오류가 달라(시험: '정제 구리'→'중국산 구리', '근원 물가'→'물가') 둘에게 따로 묻는다.
    """
    # 숫자는 AI에 묻지 않고 직접 대조
    written = {k: (old, new) for k, (old, new) in written.items() if _numbers(new) <= _numbers(old)}
    for model in models:
        written = _approved(written, llm_json, model)
    return {k: new for k, (_, new) in written.items()}


def _approved(written: dict[str, tuple[str, str]], llm_json: Callable[..., object], model: Optional[str]) -> dict:
    """한 모델이 맞다고 한 문장만. 답을 받지 못한 문장은 버린다."""
    if not written:
        return {}
    pairs = "\n\n".join(f"[{k}]\n원문: {old}\n고친 문장: {new}" for k, (old, new) in written.items())
    prompt = f"""너는 깐깐한 교열 기자다. 원문과 고친 문장을 한 쌍씩 견줘 사실이 달라진 것을 찾아라.

틀린 것(ok=false):
- 원문에 없는 나라·기관·대상·수식어·숫자·원인을 보탰다.
- 무엇인지 좁혀 주는 말이나 조건을 빠뜨려 뜻이 넓어지거나 달라졌다.
- 주체나 방향(오름/내림, 찬성/반대, 강화/완화)이 바뀌었다.
- 예정·전망·방침·가능성·검토를 이미 일어난 일처럼 썼거나, 그 반대다.
틀리지 않은 것(ok=true): 말투와 어순, 한자 약자를 한글로 푼 것, 뜻이 같은 쉬운 말로 바꾼 것.

{pairs}

쌍마다 이렇게 하라.
1) match: 고친 문장에서 누가, 무엇(꾸미는 말까지 함께), 어느 나라, 방향, 이유를 하나씩 꺼내 원문에서 같은 뜻의 말을
   찾아 "고친 말 <- 원문 말"로 적는다. 예: "한국산 철강 <- 한국산 철강", "물가 <- 근원 물가", "일본 <- 없음"
2) diff: match 의 양쪽이 다르거나 원문에 없는 것을 짧게 적는다. 없으면 "없음".
3) ok: diff 가 "없음"일 때만 true.
JSON으로만 답하라: {{"checks": [{{"id": "N1", "match": ["..."], "diff": "...", "ok": true}}]}}"""
    data = llm_json(prompt, model=model)
    checks = data.get("checks") if isinstance(data, dict) else data  # 목록만 돌려주는 모델도 있음
    verdict = {c.get("id"): c for c in checks if isinstance(c, dict)} if isinstance(checks, list) else {}
    good = {}
    for k, (old, new) in written.items():
        if verdict.get(k, {}).get("ok") is True:
            good[k] = (old, new)
        else:
            logger.warning("국제금융센터 요약이 원문과 달라 뺌: %s (%s)", new, verdict.get(k, {}).get("diff", "확인 못 함"))
    return good


def compose(letter: Letter, good: dict[str, str]) -> str:
    """텔레그램 한 통. 대조를 통과한 문장이 없는 줄은 원문을 그대로 쓴다."""
    def cut(text: str) -> str:
        return text if len(text) <= LINE_LIMIT else text[:LINE_LIMIT - 1] + "…"

    def block(label: str, lines: list[str]) -> str:
        return f"<b>{label}</b>\n" + "\n".join(f"• {html.escape(x)}" for x in lines)

    def section(prefix: str) -> list[str]:
        return [cut(good.get(k, v)) for k, v in source_lines(letter).items() if k.startswith(prefix)]

    parts = [f"{LABEL} {letter.day.month}/{letter.day.day}({'월화수목금토일'[letter.day.weekday()]})"]
    parts.append(block("📰 주요 뉴스", section("N")))
    if VIEWS in letter.sections:
        parts.append(block("🔭 해외 시각", section("V")))
    market = letter.sections.get(MARKET)
    if market:
        won = [cut(i.lstrip("※ ")) for i in market.items if i.startswith("※")][:1]
        parts.append(block("📉 금융시장", [x for x in [cut(market.title), *section("M"), *won] if x]))
    parts.append(f"원문: {html.escape(letter.url)}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- 실행
def is_due(store, local: datetime) -> bool:
    """지금 확인할 때인지. 시간대가 지난 뒤에는 마지막으로 한 번만 더 본다(늦은 글, PC가 꺼져 있던 날)."""
    return (
        os.getenv("NEWS_ALERT_KCIF", "true").strip().lower() != "false"
        and local.weekday() != 6 and local.time() >= CHECK_FROM
        and store.get_meta("kcif_done_day") != f"{local:%Y-%m-%d}"
    )


def run(
    store, send: Callable[[str], bool], llm_json: Callable[..., object], now: datetime,
    check_models: Sequence[Optional[str]] = (None,),
) -> bool:
    """오늘 속보를 요약해 보낸다. 보내지 못하면 다음 실행 때 다시 보낸다."""
    local = now.astimezone(KST)
    if not is_due(store, local):
        return True
    today, last_look = f"{local:%Y-%m-%d}", local.time() > CHECK_UNTIL

    def finish(text: str) -> bool:
        """보냈거나 더 볼 것이 없으면 오늘은 끝."""
        if text and not send(text):
            return False
        store.set_meta("kcif_done_day", today)
        return True

    try:
        letter = fetch_letter(local.date())
    except Exception as e:  # noqa: BLE001 - 사이트가 안 돼도 나머지 뉴스 알림은 계속
        logger.error("국제금융센터 속보를 가져오지 못함: %s", e)
        if last_look:  # 시간대 안에서는 다음 실행 때 재시도, 끝까지 안 되면 알리고 오늘은 그만
            finish(f"{LABEL}\n⚠️ 오늘은 홈페이지에서 속보를 가져오지 못했어요.\n{html.escape(LIST_URL)}")
        return False
    if letter is None:
        return finish("") if last_look else True
    if NEWS not in letter.sections:
        logger.error("국제금융센터 본문 형식이 바뀌어 주요 뉴스를 찾지 못함: %s", letter.url)
        finish(f"{LABEL}\n⚠️ 본문 형식이 바뀌어 요약하지 못했어요.\n{html.escape(letter.url)}")
        return False
    try:
        good = check(rewrite(source_lines(letter), llm_json), llm_json, check_models)
    except Exception as e:  # noqa: BLE001
        logger.warning("국제금융센터 요약 실패, 원문으로 보냄: %s", e)
        good = {}
    if not finish(compose(letter, good)):
        return False
    logger.info("국제금융센터 주요뉴스 내보냄: 쉬운 문장 %d줄, 원문 그대로 %d줄", len(good), len(source_lines(letter)) - len(good))
    return True


def keep_looking(
    store, send: Callable[[str], bool], llm_json: Callable[..., object], check_models: Sequence[Optional[str]] = (None,),
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), wait: Callable[[float], None] = sleep,
) -> bool:
    """한 번 실행으로 오늘 속보를 끝낸다. 아직 없거나 보내지 못했으면 CHECK_UNTIL 이 지날 때까지 다시 본다."""
    while True:
        now = clock()
        ok = run(store, send, llm_json, now, check_models)
        local = now.astimezone(KST)
        if not is_due(store, local) or local.time() > CHECK_UNTIL:
            return ok
        logger.info("아직 보내지 못함: %d분 뒤 다시 확인", LOOK_AGAIN // 60)
        wait(LOOK_AGAIN)


def main() -> None:
    from news_alert import bot  # bot 이 이 파일을 불러오므로 여기서 불러온다

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for name in ("LiteLLM", "httpx"):  # 저장소가 공개라 실행 기록도 공개된다. 접속 주소(키가 들어갈 수 있음)는 남기지 않는다
        logging.getLogger(name).setLevel(logging.WARNING)
    store = bot.Store(Path(":memory:"))  # GitHub 에는 지난 실행의 기록이 없다. 하루 한 번만 실행되는 것에 맡긴다
    if not is_due(store, datetime.now(KST)):
        logger.info("보낼 때가 아님: 월~토 %s 이후에만 보냄", f"{CHECK_FROM:%H:%M}")
    telegram = bot.Telegram(dry_run="--dry-run" in sys.argv)
    raise SystemExit(0 if keep_looking(store, telegram.send, bot.llm_json, bot._model_chain(None)[:2]) else 1)


if __name__ == "__main__":
    main()
