# -*- coding: utf-8 -*-
"""
경제 주요기사 텔레그램 알림 봇

1) 일반 트랙: 한국경제·매일경제·조선·중앙·동아·블룸버그 RSS에서 새 기사를 모아
   LLM(Gemini)이 '시장에 중요한 기사'만 골라 [언론사] 제목 + 링크 형태로 보냅니다.
2) 특별 트랙: 김용범 / 자본시장(주식시장) 대전환위원회 관련 기사는 따로 모아
   같은 사건끼리 묶고, 기사 본문을 읽어 핵심 내용을 요약해 별도 메시지로 보냅니다.

실행:
    python -m news_alert --dry-run      # 텔레그램 대신 콘솔 출력
    python -m news_alert                # 한 번 실행
    python -m news_alert --loop 600     # 10분마다 반복
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import feedparser
import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

logger = logging.getLogger("news_alert")

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/130 Safari/537.36"}
KST = timezone(timedelta(hours=9))


def _gnews(query: str, lang: str = "ko") -> str:
    q = urllib.parse.quote(query)
    if lang == "ko":
        return f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def _bing(query: str, last_24h: bool = False) -> str:
    """Bing 뉴스 RSS: 링크 안에 언론사 원문 주소(url=)가 그대로 들어 있어 우회 주소가 남지 않습니다.

    기본 검색은 며칠 지난 기사가 위에 오는 경우가 많아서, last_24h=True 이면 최근 24시간 기사만 받습니다.
    """
    q = urllib.parse.quote(query)
    extra = "&qft=interval%3d%227%22" if last_24h else ""
    return f"https://www.bing.com/news/search?q={q}&format=rss&setlang=ko&cc=KR{extra}"


# (언론사 표시명, RSS 주소)
GENERAL_FEEDS: list[tuple[str, str]] = [
    ("한국경제", "https://www.hankyung.com/feed/economy"),
    ("한국경제", "https://www.hankyung.com/feed/finance"),
    ("매일경제", "https://www.mk.co.kr/rss/30100041/"),
    ("매일경제", "https://www.mk.co.kr/rss/50200011/"),
    ("조선일보", "https://www.chosun.com/arc/outboundfeeds/rss/category/economy/?outputType=xml"),
    ("중앙일보", _bing("site:joongang.co.kr 경제")),
    ("동아일보", "https://rss.donga.com/economy.xml"),
    ("Bloomberg", "https://feeds.bloomberg.com/markets/news.rss"),
    ("Bloomberg", "https://feeds.bloomberg.com/economics/news.rss"),
    ("Bloomberg", "https://feeds.bloomberg.com/technology/news.rss"),
]

# 김용범호 / 자본시장 대전환 추적용 검색 피드 (언론사 무관)
KIM_FEEDS: list[tuple[str, str]] = [
    ("", _bing("자본시장대전환위", last_24h=True)),
    ("", _bing("김용범", last_24h=True)),
    ("", _bing("자본시장대전환위")),
    ("", _bing("자본시장 대전환위원회")),
    ("", _bing("주식시장 대전환")),
    ("", _bing("김용범 자본시장")),
    ("", _bing("김용범 위원장 증시")),
]

KIM_KEYWORDS = re.compile(
    r"김용범|대전환위|자대위|자본시장\s*대전환|주식시장\s*대전환|자본시장대전환|주식시장대전환"
)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


MAX_GENERAL_PER_RUN = _env_int("NEWS_ALERT_MAX_PER_RUN", 5)
MIN_SCORE = _env_int("NEWS_ALERT_MIN_SCORE", 7)
MAX_AGE_HOURS = _env_int("NEWS_ALERT_MAX_AGE_HOURS", 6)
DB_PATH = ROOT / "data" / "news_alert.db"


# ---------------------------------------------------------------- 데이터 구조
@dataclass
class Item:
    source: str
    title: str
    link: str
    published: Optional[datetime]
    summary: str = ""
    via_gnews: bool = False
    id: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return _norm_title(self.title)


def _norm_title(title: str) -> str:
    t = re.sub(r"\s+-\s+[^-]{1,30}$", "", title)  # 구글뉴스 '- 언론사' 꼬리 제거
    return re.sub(r"[^0-9A-Za-z가-힣]", "", t).lower()[:80]


# ---------------------------------------------------------------- 저장소
class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS seen (k TEXT PRIMARY KEY, ts REAL)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS sent (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "track TEXT, title TEXT, ts REAL)"
        )
        self.db.commit()

    def is_seen(self, k: str) -> bool:
        return self.db.execute("SELECT 1 FROM seen WHERE k=?", (k,)).fetchone() is not None

    def mark_seen(self, keys: list[str]) -> None:
        now = time.time()
        self.db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", [(k, now) for k in keys])
        self.db.execute("DELETE FROM seen WHERE ts < ?", (now - 14 * 86400,))
        self.db.commit()

    def add_sent(self, track: str, title: str) -> None:
        self.db.execute("INSERT INTO sent (track, title, ts) VALUES (?, ?, ?)", (track, title, time.time()))
        self.db.commit()

    def recent_sent(self, track: str, hours: int) -> list[str]:
        rows = self.db.execute(
            "SELECT title FROM sent WHERE track=? AND ts>? ORDER BY ts DESC LIMIT 60",
            (track, time.time() - hours * 3600),
        ).fetchall()
        return [r[0] for r in rows]

    def is_empty(self) -> bool:
        return self.db.execute("SELECT COUNT(*) FROM seen").fetchone()[0] == 0


# ---------------------------------------------------------------- 수집
def _parse_dt(entry) -> Optional[datetime]:
    st = entry.get("published_parsed") or entry.get("updated_parsed")
    if not st:
        return None
    return datetime(*st[:6], tzinfo=timezone.utc)


def fetch_feed(source: str, url: str) -> list[Item]:
    try:
        r = requests.get(url, headers=UA, timeout=10)
        r.raise_for_status()
    except Exception as e:  # noqa: BLE001
        logger.warning("RSS 실패 %s: %s", url[:80], e)
        return []
    feed = feedparser.parse(r.content)
    via_gnews = "news.google.com" in url
    via_bing = "bing.com/news" in url
    items = []
    for e in feed.entries:
        title = (e.get("title") or "").strip()
        link = e.get("link") or ""
        if not title or not link:
            continue
        src = source
        if via_bing:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
            link = (qs.get("url") or [link])[0]
            bsrc = e.get("news_source") or (e.get("source") or {}).get("title", "")
            src = src or re.sub(r"\s+on MSN$", "", str(bsrc)).strip()
        if via_gnews:
            m = re.search(r"\s+-\s+([^-]{1,30})$", title)
            if m:
                src = src or m.group(1).strip()
                title = title[: m.start()].strip()
        summary = re.sub(r"<[^>]+>", " ", e.get("summary") or "")
        items.append(Item(src or "뉴스", title, link, _parse_dt(e), summary.strip()[:300], via_gnews))
    return items


def collect(feeds: list[tuple[str, str]]) -> list[Item]:
    out: list[Item] = []
    for src, url in feeds:
        out.extend(fetch_feed(src, url))
    return out


def dedupe(items: list[Item]) -> list[Item]:
    seen, out = set(), []
    for it in items:
        if it.key in seen:
            continue
        seen.add(it.key)
        out.append(it)
    return out


# ---------------------------------------------------------------- LLM
def llm_json(prompt: str, max_tokens: int = 16000, model: Optional[str] = None) -> object:
    """model 을 주지 않으면 NEWS_ALERT_MODEL(30분마다 도는 봇용 가벼운 모델)을 쓴다.

    Gemini 무료 한도는 모델마다 따로 세므로, 자주 도는 봇과 아침 브리핑이 다른 모델을 쓰면
    봇이 아침 브리핑 몫까지 써 버리는 일을 막을 수 있다.
    """
    import litellm

    model = model or os.getenv("NEWS_ALERT_MODEL") or f"gemini/{os.getenv('GEMINI_MODEL', 'gemini-flash-lite-latest')}"
    last_err: Exception | None = None
    for _ in range(2):
        resp = litellm.completion(
            model=model,
            api_key=os.getenv("GEMINI_API_KEY"),
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,  # Gemini 3는 사고 토큰도 여기서 차감되므로 넉넉히
            response_format={"type": "json_object"},
            num_retries=3,  # 503 과부하 등 일시 오류 재시도
        )
        text = resp.choices[0].message.content or ""
        m = re.search(r"\{.*\}|\[.*\]", text, re.S)
        try:
            return json.loads(m.group(0) if m else text)
        except json.JSONDecodeError as e:
            last_err = e
            logger.warning("LLM JSON 파싱 실패, 재시도: %s / %s", e, text[-200:])
    raise last_err  # type: ignore[misc]


def select_general(items: list[Item], already_sent: list[str]) -> list[dict]:
    lines = "\n".join(f"{it.id}. [{it.source}] {it.title}" for it in items)
    sent = "\n".join(f"- {t}" for t in already_sent) or "(없음)"
    prompt = f"""너는 한국 주식·거시경제 투자자를 위한 뉴스 큐레이터다.
아래 새 기사 제목 중 투자자가 '지금 꼭 알아야 할' 중요 기사만 골라라.

중요 기준(높은 점수): 코스피/코스닥·미국 증시 큰 움직임, 금리·환율·유가, 통화/재정 정책,
정부 증시·세제 정책, 대형 기업(반도체·2차전지·자동차 등) 실적/대형 투자/M&A,
수출입 통계, 글로벌 거시 이벤트(연준·중국·관세), 시장 구조 변화.
낮은 점수: 홍보성 기사, 상품 출시, 인사·행사·스폰서, 생활/부동산 팁, 칼럼성 잡담, 지엽적 지역 뉴스.

규칙:
- 같은 사건을 다룬 기사가 여럿이면 가장 좋은 하나만 고른다.
- 최근 이미 보낸 기사와 같은 사건이면 고르지 않는다(새로운 큰 진전이 있을 때만 예외).
- importance 1~10 점, {MIN_SCORE}점 이상만 포함, 최대 {MAX_GENERAL_PER_RUN}개, 중요도 순 정렬.
- ko_title: 한국어 기사면 원제 그대로, 영어 기사면 자연스러운 한국어 제목으로 번역.

최근 이미 보낸 기사:
{sent}

새 기사:
{lines}

JSON으로만 답하라: {{"picks": [{{"id": 번호, "importance": 점수, "ko_title": "..."}}]}}"""
    data = llm_json(prompt)
    picks = data.get("picks", []) if isinstance(data, dict) else []
    picks = [p for p in picks if int(p.get("importance", 0)) >= MIN_SCORE]
    return picks[:MAX_GENERAL_PER_RUN]


def cluster_kim(items: list[Item], already_sent: list[str], model: Optional[str] = None) -> list[dict]:
    lines = "\n".join(f"{it.id}. [{it.source}] {it.title} | {it.summary[:120]}" for it in items)
    sent = "\n".join(f"- {t}" for t in already_sent) or "(없음)"
    prompt = f"""다음은 '김용범' 또는 '자본시장(주식시장) 대전환위원회'(김용범호) 관련 키워드로 수집한 기사다.
1) 김용범 정책실장/자본시장대전환위원회·주식시장 대전환 정책과 실제로 관련된 기사만 남겨라
   (동명이인·무관한 지역 뉴스 등은 제외).
2) 같은 사건/발표를 다룬 기사끼리 하나의 묶음(cluster)으로 묶어라.
3) 최근 이미 요약해 보낸 주제와 같은 사건이면서 새로운 내용이 없으면 제외하라.
4) 각 묶음에 대표 제목(headline, 한국어, 40자 이내)을 붙이고, 묶음 안 기사 id를 대표성 높은 순으로 나열.

최근 이미 보낸 주제:
{sent}

기사:
{lines}

JSON으로만 답하라: {{"clusters": [{{"headline": "...", "ids": [번호, ...]}}]}}"""
    data = llm_json(prompt, model=model)
    return data.get("clusters", []) if isinstance(data, dict) else []


def summarize_kim(headline: str, articles: list[dict], model: Optional[str] = None) -> dict:
    body = "\n\n".join(
        f"### [{a['source']}] {a['title']}\n{a['text'][:3500]}" for a in articles
    )
    prompt = f"""너는 증권사 리서치센터의 정책 담당 애널리스트다.
주제: {headline}

배경(기사로 확인된 사실): 자본시장대전환위원회(자대위)는 대통령 소속 자문기구이며,
위원장은 김용범 메리츠금융지주 부회장(민간 출신)이다. '김용범호'는 이 위원회를 뜻한다.

엄격한 규칙:
- 정당명, 여당/야당, 소속 기관, 직함은 아래 기사 본문에 그대로 나온 경우에만 쓴다. 추측 금지.
- 위원회를 특정 정당의 기구로 표현하지 마라(정당 '특위'가 별도로 나오면 구분해서 쓴다).
- 기사 본문에 없는 숫자·일정·인물·평가는 쓰지 않는다. 정보가 부족하면 항목을 짧게 쓰거나 빈 값으로 둔다.
아래 기사들(같은 사건)을 읽고, '김용범호 자본시장 대전환' 정책을 추적하는 개인 투자자용 브리핑을 써라.

- summary: 무슨 일이 있었는지 2문장 (본문 근거)
- points: 핵심 내용 3~5개 (구체적 숫자·일정·대상·법안명 포함, 각 1문장)
- impact: 주식시장·업종·투자자에게 의미 1~2문장 (수혜/부담 업종이 있으면 언급, 과장 금지)
- next: 앞으로 지켜볼 일정/변수 1문장 (기사에 없으면 빈 문자열)
기사에 없는 내용은 지어내지 마라.

기사:
{body}

JSON으로만 답하라: {{"summary": "...", "points": ["..."], "impact": "...", "next": "..."}}"""
    data = llm_json(prompt, max_tokens=16000, model=model)
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------- 본문/URL 보강
def _tavily_client():
    keys = [k.strip() for k in (os.getenv("TAVILY_API_KEYS") or os.getenv("TAVILY_API_KEY") or "").split(",") if k.strip()]
    if not keys:
        return None
    from tavily import TavilyClient

    return TavilyClient(api_key=keys[0])


def resolve_via_search(item: Item) -> Optional[dict]:
    """구글뉴스 링크는 원문 주소가 숨겨져 있어, 제목으로 검색해 원문 URL/본문을 찾습니다."""
    client = _tavily_client()
    if client is None:
        return None
    try:
        res = client.search(query=f"{item.title} {item.source}", max_results=5, search_depth="basic")
    except Exception as e:  # noqa: BLE001
        logger.warning("Tavily 검색 실패: %s", e)
        return None
    target = _norm_title(item.title)
    for r in res.get("results", []):
        rt = _norm_title(r.get("title", ""))
        if target and (target[:10] in rt or rt[:10] in target) and "news.google.com" not in (r.get("url") or ""):
            return {"url": r.get("url"), "text": r.get("content", "")}
    results = res.get("results", [])
    return {"url": None, "text": results[0].get("content", "")} if results else None


def fetch_article_text(url: str) -> str:
    try:
        r = requests.get(url, headers=UA, timeout=10)
        r.encoding = r.apparent_encoding or r.encoding
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
            tag.decompose()
        node = (
            soup.find("article")
            or soup.find(id=re.compile(r"article|news.?body|content", re.I))
            or soup.find(class_=re.compile(r"article.?body|news.?body|article_txt|news_cnt", re.I))
            or soup.body
        )
        text = node.get_text("\n", strip=True) if node else ""
        lines = [ln for ln in text.split("\n") if len(ln) > 25]
        return "\n".join(lines)[:5000]
    except Exception as e:  # noqa: BLE001
        logger.warning("본문 수집 실패 %s: %s", url[:80], e)
        return ""


def enrich(item: Item) -> dict:
    url, text = item.link, ""
    if item.via_gnews:
        found = resolve_via_search(item)
        if found:
            url = found.get("url") or url
            text = found.get("text") or ""
    if not text or len(text) < 300:
        if "news.google.com" not in url:
            text = fetch_article_text(url) or text
    return {"source": item.source, "title": item.title, "url": url,
            "text": text or item.summary, "full": len(text or "") >= 300}


# ---------------------------------------------------------------- 텔레그램
class Telegram:
    def __init__(self, dry_run: bool):
        self.dry_run = dry_run
        self.token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat_id = os.getenv("NEWS_ALERT_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
        self.thread_id = os.getenv("NEWS_ALERT_THREAD_ID")
        if not dry_run and not (self.token and self.chat_id):
            raise SystemExit(".env에 TELEGRAM_BOT_TOKEN 과 TELEGRAM_CHAT_ID 를 설정하세요 (또는 --dry-run).")

    def send(self, text_html: str, preview_url: Optional[str] = None) -> bool:
        if self.dry_run:
            print("─" * 60)
            print(re.sub(r"<[^>]+>", "", html.unescape(text_html)))
            return True
        payload = {"chat_id": self.chat_id, "text": text_html[:4096], "parse_mode": "HTML"}
        if self.thread_id:
            payload["message_thread_id"] = self.thread_id
        if preview_url:
            payload["link_preview_options"] = json.dumps({"url": preview_url, "prefer_large_media": False})
        else:
            payload["link_preview_options"] = json.dumps({"is_disabled": True})
        for attempt in range(3):
            try:
                r = requests.post(f"https://api.telegram.org/bot{self.token}/sendMessage", data=payload, timeout=15)
                if r.ok:
                    return True
                if r.status_code == 429:
                    time.sleep(int(r.json().get("parameters", {}).get("retry_after", 3)) + 1)
                    continue
                logger.warning("텔레그램 실패 %s: %s", r.status_code, r.text[:200])
                return False
            except Exception as e:  # noqa: BLE001
                logger.warning("텔레그램 오류: %s", e)
                time.sleep(2)
        return False


def fmt_general(source: str, ko_title: str, orig_title: str, url: str) -> str:
    e = html.escape
    msg = f"📰 <b>[{e(source)}]</b> {e(ko_title)}"
    if source == "Bloomberg" and ko_title != orig_title:
        msg += f"\n<i>{e(orig_title)}</i>"
    return msg + f"\n{e(url)}"


def fmt_kim(headline: str, s: dict, articles: list[dict]) -> str:
    e = html.escape
    parts = ["🏛 <b>[김용범호 · 자본시장 대전환]</b>", f"<b>{e(headline)}</b>", ""]
    if s.get("summary"):
        parts += [e(s["summary"]), ""]
    if s.get("points"):
        parts.append("<b>핵심 내용</b>")
        parts += [f"• {e(p)}" for p in s["points"]]
        parts.append("")
    if s.get("impact"):
        parts.append(f"📈 <b>시장 영향</b>: {e(s['impact'])}")
    if s.get("next"):
        parts.append(f"👀 <b>체크 포인트</b>: {e(s['next'])}")
    parts.append("")
    parts.append("<b>관련 기사</b>")
    for a in articles[:4]:
        # 링크를 글자 뒤에 숨기면 텔레그램이 "Open this link?" 확인창을 띄우므로
        # 실제 주소를 그대로 노출합니다(어디로 가는지 눈으로 확인 가능 + 바로 열림).
        parts.append(f"- [{e(a['source'])}] {e(a['title'])}")
        if is_direct_url(a.get("url")):
            parts.append(f"  {e(a['url'])}")
    return "\n".join(parts)


def is_direct_url(url: Optional[str]) -> bool:
    """언론사 원문 주소인지(구글뉴스 우회 주소가 아닌지)."""
    return bool(url) and url.startswith("http") and "news.google.com" not in url


# ---------------------------------------------------------------- 실행
def run_once(dry_run: bool, init_only: bool = False) -> None:
    store = Store(DB_PATH)
    tg = Telegram(dry_run)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=MAX_AGE_HOURS)

    general = dedupe(collect(GENERAL_FEEDS))
    kim_search = dedupe(collect(KIM_FEEDS))

    if init_only or (store.is_empty() and not dry_run):
        # 첫 실행: 지금 있는 기사는 '본 것'으로만 기록해 폭탄 발송 방지
        store.mark_seen([it.key for it in general + kim_search])
        logger.info("초기화 완료: 기존 기사 %d건 기록", len(general) + len(kim_search))
        return

    def fresh(it: Item) -> bool:
        return not store.is_seen(it.key) and (it.published is None or it.published >= cutoff)

    new_general = [it for it in general if fresh(it)]
    new_kim = [it for it in dedupe(kim_search + [it for it in general if KIM_KEYWORDS.search(it.title)]) if fresh(it)]
    kim_keys = {it.key for it in new_kim}
    new_general = [it for it in new_general if it.key not in kim_keys]
    logger.info("새 기사: 일반 %d건, 김용범호 후보 %d건", len(new_general), len(new_kim))

    # ---- 특별 트랙: 김용범호
    if new_kim:
        for i, it in enumerate(new_kim, 1):
            it.id = i
        by_id = {it.id: it for it in new_kim}
        try:
            clusters = cluster_kim(new_kim, store.recent_sent("kim", 72))
        except Exception as e:  # noqa: BLE001
            logger.error("김용범호 분류 실패: %s", e)
            clusters = None
        failed: set[str] = set()
        if clusters is not None:
            for c in clusters:
                members = [by_id[i] for i in c.get("ids", []) if i in by_id]
                if not members:
                    continue
                # 직접 링크(언론사 RSS)를 우선 사용
                members.sort(key=lambda x: x.via_gnews)
                articles = [enrich(m) for m in members[:3]]
                readable = [a for a in articles if a["full"]]
                try:
                    # 본문을 하나도 못 읽었으면 추측 요약 대신 제목+링크만 보냄
                    s = summarize_kim(c.get("headline", members[0].title), readable) if readable else {}
                except Exception as e:  # noqa: BLE001
                    logger.error("요약 실패(다음 실행 때 재시도): %s", e)
                    failed.update(m.key for m in members)
                    continue
                extra = [{"source": m.source, "title": m.title, "url": m.link if not m.via_gnews else None} for m in members[3:4]]
                if tg.send(fmt_kim(c.get("headline", members[0].title), s, articles + extra)):
                    store.add_sent("kim", c.get("headline", members[0].title))
            if not dry_run:
                store.mark_seen([it.key for it in new_kim if it.key not in failed])

    # ---- 일반 트랙
    if new_general:
        cand = new_general[:250]
        for i, it in enumerate(cand, 1):
            it.id = i
        by_id = {it.id: it for it in cand}
        try:
            picks = select_general(cand, store.recent_sent("general", 24))
        except Exception as e:  # noqa: BLE001
            logger.error("주요기사 선별 실패: %s", e)
            return
        for p in picks:
            it = by_id.get(int(p.get("id", -1)))
            if not it:
                continue
            url = it.link
            if it.via_gnews:
                found = resolve_via_search(it)
                url = (found or {}).get("url") or ""
            if not is_direct_url(url):
                logger.info("원문 주소를 찾지 못해 건너뜀: %s", it.title)
                continue
            ko_title = p.get("ko_title") or it.title
            if tg.send(fmt_general(it.source, ko_title, it.title, url), preview_url=url):
                store.add_sent("general", ko_title)
            time.sleep(1)
        if not dry_run:
            store.mark_seen([it.key for it in cand])


def main() -> None:
    ap = argparse.ArgumentParser(description="경제 주요기사 텔레그램 알림 봇")
    ap.add_argument("--dry-run", action="store_true", help="텔레그램 대신 콘솔에 출력 (기록도 남기지 않음)")
    ap.add_argument("--loop", type=int, default=0, help="N초마다 반복 실행")
    ap.add_argument("--init", action="store_true", help="현재 기사들을 본 것으로만 기록하고 종료")
    args = ap.parse_args()

    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    # 작업 스케줄러(pythonw, 콘솔 없음)에서도 기록이 남도록 파일 로그를 씁니다.
    from logging.handlers import RotatingFileHandler

    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(log_dir / "news_alert.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    logging.captureWarnings(True)
    logging.getLogger("LiteLLM").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    while True:
        try:
            run_once(args.dry_run, init_only=args.init)
        except SystemExit:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("실행 중 오류")
        if not args.loop or args.init:
            break
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
