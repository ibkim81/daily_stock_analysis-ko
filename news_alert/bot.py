# -*- coding: utf-8 -*-
"""
경제 주요기사 텔레그램 알림 봇

- 속보: 아주 중요한 기사, 김용범호·미리캐피탈·브룩필드 새 소식, 관심종목 급등락은 찾는 즉시 보냅니다.
- 나머지 소식은 모아서 BRIEF_HOURS 시간마다 한 통으로 보냅니다(아침에는 src/morning_brief.py 브리핑에 담음).

1) 일반 트랙: 한국경제·매일경제·조선·중앙·동아·블룸버그 RSS에서 새 기사를 모아
   LLM(Gemini)이 '시장에 중요한 기사'만 골라 [언론사] 제목 + 링크 형태로 담습니다.
2) 특별 트랙: 김용범 / 자본시장(주식시장) 대전환위원회 관련 기사는 따로 모아
   같은 사건끼리 묶고, 기사 본문을 읽어 핵심 내용을 요약해 칸을 나눠 담습니다.
3) 관심종목(STOCK_LIST): 보낼 때마다 시세를 맨 위에 적고, 종목 관련 새 기사를 골라 담습니다.
4) 국제금융센터: 아침에 올라오는 '국제금융속보'의 주요 뉴스를 요약해 따로 한 통 보냅니다(kcif.py).

실행:
    python -m news_alert --dry-run      # 텔레그램 대신 콘솔 출력
    python -m news_alert                # 한 번 실행
    python -m news_alert --loop 900     # 15분마다 반복
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import math
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from pathlib import Path
from typing import Optional

import feedparser
import requests
from dotenv import load_dotenv

from news_alert import kcif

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
    # 미국 의회·정부의 정책 방향 같은 국제 정치 기사는 경제면에 잘 안 실린다 (사용자 요청 2027-01-01)
    ("연합뉴스", "https://www.yna.co.kr/rss/international.xml"),
    ("Bloomberg", "https://feeds.bloomberg.com/markets/news.rss"),
    ("Bloomberg", "https://feeds.bloomberg.com/economics/news.rss"),
    ("Bloomberg", "https://feeds.bloomberg.com/technology/news.rss"),
]

# D램·낸드 가격 변동은 위 피드에 안 실리는 날이 많아 따로 검색해 주요기사 후보에 넣는다 (사용자 요청 2027-01-01)
MEMORY_PRICE_FEEDS: list[tuple[str, str]] = [
    ("", _bing(query, last_24h=True)) for query in ("D램 가격", "D램 고정거래가격", "D램 현물가격", "낸드 가격")
]
_MEMORY_WORDS = r"(?:D램|디램|DRAM|DDR\d|낸드|NAND|메모리)"
_PRICE_WORDS = r"(?:가격|값|고정가|현물가|계약가|판가|인상|인하|상승|하락|급등|급락|오름세|내림세|보합)"
MEMORY_PRICE_TITLE = re.compile(rf"{_MEMORY_WORDS}.*{_PRICE_WORDS}|{_PRICE_WORDS}.*{_MEMORY_WORDS}", re.I)

# ---------------------------------------------------------------- 특별 추적 주제(트랙)
# 같은 중요도로 따로 추적하는 주제들. 주제마다 검색 피드·제목 키워드·AI에게 줄 설명이 다르다.
@dataclass(frozen=True)
class Track:
    key: str            # 저장소 기록용 이름
    label: str          # 메시지 머리말 (예: "🏛 김용범호 · 자본시장 대전환")
    feeds: tuple        # (언론사, RSS 주소) 목록
    keywords: re.Pattern
    relevance: str      # 어떤 기사를 남길지 (AI 분류용)
    background: str     # 요약할 때 알려 줄 배경 사실
    focus: str          # 요약할 때 무엇을 중심으로 쓸지


KIM_TRACK = Track(
    key="kim",
    label="🏛 김용범호 · 자본시장 대전환",
    feeds=(
        ("", _bing("자본시장대전환위", last_24h=True)),
        ("", _bing("자대위", last_24h=True)),  # 제목에 약자만 쓰는 기사
        ("", _bing("김용범", last_24h=True)),
        ("", _bing("자본시장대전환위")),
        ("", _bing("자대위")),
        ("", _bing("자본시장 대전환위원회")),
        ("", _bing("주식시장 대전환")),
        ("", _bing("김용범 자본시장")),
        ("", _bing("김용범 위원장 증시")),
    ),
    keywords=re.compile(
        r"김용범|대전환위|자대위|자본시장\s*대전환|주식시장\s*대전환|자본시장대전환|주식시장대전환"
    ),
    relevance="김용범 위원장/자본시장대전환위원회·주식시장 대전환 정책과 실제로 관련된 기사",
    background=(
        "자본시장대전환위원회(자대위)는 대통령 소속 자문기구이며, 위원장은 김용범 메리츠금융지주 "
        "부회장(민간 출신)이다. '김용범호'는 이 위원회를 뜻한다."
    ),
    focus=(
        "'김용범호 자본시장 대전환' 정책을 추적하는 개인 투자자용 브리핑. "
        "points 에는 제도·법안명·대상·일정·숫자를 담는다."
    ),
)

COMMITTEE_WORDS = re.compile(r"대전환|자대위|위원회|위원장")

# 사용자 요청(2026-12-14): 미리캐피탈도 김용범호와 같은 중요도로, 단 별도 칸으로 추적
MIRI_TRACK = Track(
    key="miri",
    label="🔎 미리캐피탈 동향",
    feeds=(
        ("", _bing("미리캐피탈", last_24h=True)),
        ("", _bing("미리캐피탈")),
        ("", _bing("Miri Capital Korea")),
    ),
    keywords=re.compile(r"미리\s*캐피탈|Miri\s*Capital", re.IGNORECASE),
    relevance="미리캐피탈(Miri Capital, 미국계 운용사)의 한국 기업 투자·인수·지분 변동·회수(엑시트) 소식",
    background=(
        "미리캐피탈(Miri Capital)은 한국 중소형주에 투자하는 미국계 운용사다. "
        "자본시장대전환위원회와의 관계는 기사에 나온 경우에만 쓴다."
    ),
    focus=(
        "미리캐피탈의 한국 투자를 추적하는 개인 투자자용 브리핑. points 에는 대상 종목명, "
        "지분율·금액·가격, 투자 목적(일반투자/경영참여 등), 함께 한 투자자, 일정을 기사에 나온 대로 담는다. "
        "impact 에는 해당 종목과 비슷한 처지의 종목에 주는 의미를 쓴다."
    ),
)

# 사용자 요청(2026-12-16): 브룩필드의 한국 투자 움직임도 별도 칸으로 계속 추적
BROOKFIELD_TRACK = Track(
    key="brookfield",
    label="🏗 브룩필드 동향",
    feeds=(
        ("", _bing("브룩필드", last_24h=True)),
        ("", _bing("브룩필드")),
        ("", _bing("브룩필드 한국 투자")),
        ("", _bing("브룩필드 네이버 AI팩토리")),
        ("", _bing("Brookfield Korea")),
    ),
    keywords=re.compile(r"브룩필드|\bBrookfield\b", re.IGNORECASE),
    relevance=(
        "글로벌 대체투자 운용사 브룩필드(Brookfield)의 한국 투자·인수·매각·자금조달, 한국 기업과의 거래, "
        "한국 투자 목표 변경 소식. 해외 소식은 한국 기업·산업에 직접 영향을 주는 대형 AI 인프라·전력 투자만 남긴다. "
        "브룩필드 계열 상장사의 주가·배당·정례 실적·투자의견 기사와, 브룩필드가 이름만 스쳐 나오는 기사는 제외"
    ),
    background="브룩필드(Brookfield)는 캐나다계 글로벌 대체투자 운용사다.",
    focus=(
        "브룩필드의 한국 투자를 추적하는 개인 투자자용 브리핑. points 에는 거래 상대 기업, 대상 자산·사업, "
        "금액·지분율, 거래 단계(검토/우선협상/계약/완료), 함께 한 투자자, 일정을 기사에 나온 대로 담는다. "
        "회사가 밝힌 목표·전망과 실제로 체결된 거래를 구분해서 쓴다. "
        "impact 에는 거래 상대로 기사에 나온 상장사와 해당 업종에 주는 의미를 쓴다."
    ),
)

# 사용자 요청(2026-12-19): 신세계 지분을 산 행동주의 펀드 팰리서캐피탈도 별도 칸으로 추적
PALLISER_TRACK = Track(
    key="palliser",
    label="📣 팰리서캐피탈 동향",
    feeds=(
        ("", _bing("팰리서캐피탈", last_24h=True)),
        ("", _bing("팰리서캐피털", last_24h=True)),
        ("", _bing("팰리서 행동주의")),
        ("", _bing("팰리서 신세계")),
        ("", _bing("Palliser Capital Korea")),
    ),
    keywords=re.compile(r"팰리서|팔리서|Palliser\s+Capital", re.IGNORECASE),
    relevance=(
        "영국계 행동주의 투자회사 팰리서캐피탈(Palliser Capital)의 한국 기업 지분 매입·매각, 주주서한·주주제안, "
        "요구에 대한 회사 쪽 답변, 주주총회 표 대결 소식. 한국과 무관한 해외 투자 소식과 이름만 스쳐 나오는 기사는 제외"
    ),
    background="팰리서캐피탈(Palliser Capital)은 영국계 행동주의 투자회사다.",
    focus=(
        "팰리서캐피탈의 한국 투자를 추적하는 개인 투자자용 브리핑. points 에는 대상 종목명, 지분율·금액, "
        "요구 사항, 회사 쪽 반응, 주주총회 등 일정을 기사에 나온 대로 담는다. "
        "팰리서의 주장(목표 주가·상승 여력 등)과 확인된 사실을 구분해서 쓴다. "
        "impact 에는 해당 종목과 비슷한 처지의 종목에 주는 의미를 쓴다."
    ),
)

TRACKS: tuple[Track, ...] = (KIM_TRACK, MIRI_TRACK, BROOKFIELD_TRACK, PALLISER_TRACK)

# 예전 이름 호환
KIM_FEEDS = list(KIM_TRACK.feeds)
KIM_KEYWORDS = KIM_TRACK.keywords


def _custom_track(name: str) -> Track:
    """사용자가 적은 주제 이름만으로 만드는 추적 주제. 기사에 이름의 낱말이 모두 있어야 후보가 된다."""
    words = "".join(f"(?=.*{re.escape(w)})" for w in name.split())
    return Track(
        key="topic-" + hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:10],
        label=f"🔖 {name}",
        feeds=(("", _bing(name, last_24h=True)), ("", _bing(name))),
        keywords=re.compile(words, re.IGNORECASE | re.DOTALL),
        relevance=f"'{name}'을(를) 중심으로 다룬, 한국 주식 투자자에게 의미 있는 새 소식",
        background="따로 확인해 둔 배경 사실은 없다. 기사에 나온 내용만 쓴다.",
        focus=f"'{name}' 주제를 추적하는 개인 투자자용 브리핑. points 에는 회사명·금액·일정·숫자를 기사에 나온 대로 담는다.",
    )


def active_tracks() -> tuple[Track, ...]:
    """추적할 주요관심사. NEWS_INTERESTS(쉼표·세미콜론·줄바꿈으로 구분)에 적은 순서대로 고른다.

    미리 만들어 둔 주제(TRACKS)와 이름이 맞으면 그 설정을 쓰고, 아니면 이름으로 새 주제를 만든다.
    값이 없으면 TRACKS 를 모두 쓴다.
    """
    names = [" ".join(n.split()) for n in re.split(r"[,;\n]+", os.getenv("NEWS_INTERESTS", ""))]
    picked: dict[str, Track] = {}
    for name in filter(None, names):
        track = next((t for t in TRACKS if t.keywords.search(name)), None) or _custom_track(name)
        picked.setdefault(track.key, track)
    return tuple(picked.values()) or TRACKS


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


MAX_GENERAL_PER_RUN = _env_int("NEWS_ALERT_MAX_PER_RUN", 5)
MIN_SCORE = _env_int("NEWS_ALERT_MIN_SCORE", 7)
MIN_GENERAL_SCORE = _env_int("NEWS_ALERT_GENERAL_MIN_SCORE", 8)   # 주요기사는 기준을 더 높게(하루 수백 건이 뽑히지 않게)
REPEAT_HOURS = _env_int("NEWS_ALERT_REPEAT_HOURS", 48)            # 이 시간 안에 고른 소식과 같은 사건이면 다시 보내지 않음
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
        # 같은 사건 묶음 번호(event)와 속보였는지(breaking). 예전 기록 파일에는 없던 칸이라 있으면 건너뜀
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(sent)")}
        for name in ("event", "breaking"):
            if name not in columns:
                self.db.execute(f"ALTER TABLE sent ADD COLUMN {name} INTEGER")
        # 마지막으로 처리한 시각 등 작은 기록
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        # 김용범호·미리캐피탈 요약 보관 (아침 브리핑이 AI를 다시 부르지 않고 가져다 씀)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS digest (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "track TEXT, headline TEXT, payload TEXT, ts REAL)"
        )
        # 보낼 소식함: 고르거나 요약한 소식을 넣어 두고, 텔레그램에 실제로 보낸 것만 지운다.
        # (발송에 실패해도 잃어버리지 않고, 아침 브리핑과 낮 알림이 같은 목록을 나눠 쓴다)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "track TEXT, payload TEXT, ts REAL)"
        )
        self.db.commit()

    def is_seen(self, k: str) -> bool:
        return self.db.execute("SELECT 1 FROM seen WHERE k=?", (k,)).fetchone() is not None

    def mark_seen(self, keys: list[str]) -> None:
        now = time.time()
        self.db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", [(k, now) for k in keys])
        self.db.execute("DELETE FROM seen WHERE ts < ?", (now - 14 * 86400,))
        self.db.commit()

    def add_sent(self, track: str, title: str, event: Optional[int] = None, breaking: bool = False) -> int:
        """고른 소식을 기록하고 사건 번호를 돌려준다. event 가 없으면 새 사건이다."""
        cur = self.db.execute(
            "INSERT INTO sent (track, title, ts, event, breaking) VALUES (?, ?, ?, ?, ?)",
            (track, title, time.time(), event, int(breaking)),
        )
        if event is None:
            event = cur.lastrowid
            self.db.execute("UPDATE sent SET event=? WHERE id=?", (event, event))
        self.db.commit()
        return event

    def forget_sent(self, track: str, titles: list[str]) -> None:
        """골랐지만 보내지 않고 버린 소식은 '보낸 소식'에서 빼서, 뒤에 나온 같은 사건 기사를 막지 않게 한다."""
        self.db.executemany("DELETE FROM sent WHERE track=? AND title=?", [(track, t) for t in titles])
        self.db.commit()

    def recent_sent(self, track: str | tuple[str, ...], hours: int) -> list[str]:
        tracks = (track,) if isinstance(track, str) else track
        rows = self.db.execute(
            f"SELECT title FROM sent WHERE track IN ({','.join('?' * len(tracks))}) AND ts>? ORDER BY ts DESC LIMIT 200",
            (*tracks, time.time() - hours * 3600),
        ).fetchall()
        return [r[0] for r in rows]

    def recent_events(self, hours: int) -> list[dict]:
        """최근에 고른 소식 전부(모든 칸)."""
        rows = self.db.execute(
            "SELECT id, track, title, ts, COALESCE(event, id), COALESCE(breaking, 0) FROM sent WHERE ts>? ORDER BY ts",
            (time.time() - hours * 3600,),
        ).fetchall()
        return [dict(zip(("id", "track", "title", "ts", "event", "breaking"), r)) for r in rows]

    def is_empty(self) -> bool:
        """아직 초기화(첫 실행)를 안 했는지. 첫 실행 때 기사가 0건이었어도 초기화 기록이 남으면 False."""
        if self.get_meta("last_track_ts"):
            return False
        return self.db.execute("SELECT COUNT(*) FROM seen").fetchone()[0] == 0

    def get_meta(self, k: str) -> Optional[str]:
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else None

    def set_meta(self, k: str, v: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (k, v))
        self.db.commit()

    def add_digest(self, track: str, headline: str, payload: dict) -> None:
        now = time.time()
        self.db.execute(
            "INSERT INTO digest (track, headline, payload, ts) VALUES (?, ?, ?, ?)",
            (track, headline, json.dumps(payload, ensure_ascii=False), now),
        )
        self.db.execute("DELETE FROM digest WHERE ts < ?", (now - 7 * 86400,))
        self.db.commit()

    def use_memory_copy(self) -> None:
        """시험 실행용: 지금 기록을 메모리에 복사해 쓰고 실제 파일은 건드리지 않는다."""
        mem = sqlite3.connect(":memory:")
        self.db.backup(mem)
        self.db.close()
        self.db = mem

    def add_outbox(self, track: str, payload: dict) -> None:
        self.db.execute(
            "INSERT INTO outbox (track, payload, ts) VALUES (?, ?, ?)",
            (track, json.dumps(payload, ensure_ascii=False), time.time()),
        )
        self.db.commit()

    def outbox(self, track: Optional[str] = None) -> list[dict]:
        """아직 안 보낸 소식(오래된 순). 이틀 넘게 못 보낸 것은 버린다."""
        self.db.execute("DELETE FROM outbox WHERE ts < ?", (time.time() - 48 * 3600,))
        self.db.commit()
        rows = self.db.execute("SELECT id, track, payload FROM outbox ORDER BY id").fetchall()
        return [{**json.loads(p), "id": i, "track": t} for i, t, p in rows if track in (None, t)]

    def clear_outbox(self, ids: list[int]) -> None:
        self.db.executemany("DELETE FROM outbox WHERE id=?", [(i,) for i in ids])
        self.db.commit()

    def recent_digests(self, track: str, hours: int) -> list[dict]:
        rows = self.db.execute(
            "SELECT headline, payload, ts FROM digest WHERE track=? AND ts>? ORDER BY ts DESC",
            (track, time.time() - hours * 3600),
        ).fetchall()
        out = []
        for headline, payload, ts in rows:
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            data["headline"], data["ts"] = headline, ts
            out.append(data)
        return out


# ---------------------------------------------------------------- 수집
def _parse_dt(entry) -> Optional[datetime]:
    st = entry.get("published_parsed") or entry.get("updated_parsed")
    if not st:
        return None
    return datetime(*st[:6], tzinfo=timezone.utc)


def short_url(url: str) -> str:
    """한글 제목이 %EC%82%BC… 로 길게 붙는 MSN 주소를 기사 번호만 남겨 줄인다. 다른 주소는 그대로."""
    m = re.match(r"https?://(?:www\.)?msn\.com/([a-z]{2}-[a-z]{2})/(?:[^?#]*/)?(ar-\w+)/?(?:[?#]|$)", url or "", re.I)
    return f"https://www.msn.com/{m.group(1)}/news/other/{m.group(2)}" if m else url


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
            link = short_url((qs.get("url") or [link])[0])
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


# 영상·사진 묶음과 날씨 표처럼 읽을 기사가 아닌 것 (연합뉴스 국제면에 많다)
NOISE_TITLE = re.compile(r"^\s*\[(?:쇼츠|영상|포토|그래픽)\]|세계의 날씨")


def collect(feeds: list[tuple[str, str]]) -> list[Item]:
    out: list[Item] = []
    for src, url in feeds:
        out.extend(it for it in fetch_feed(src, url) if not NOISE_TITLE.search(it.title))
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
def _model_chain(model: Optional[str]) -> list[str]:
    """먼저 쓸 모델 + 실패(과부하·한도 초과) 때 넘어갈 모델들. 중복은 뺀다.

    무료 한도는 모델마다 따로 세므로, 일마다 쓰는 모델을 나눠 둔다.
    - model 을 준 경우(아침 브리핑 등): 그 모델 → LITELLM_FALLBACK_MODELS → 가벼운 모델
    - 안 준 경우(30분마다 도는 뉴스 봇): NEWS_ALERT_MODEL → NEWS_ALERT_FALLBACK_MODELS
      (뉴스 봇이 아침 분석·브리핑용 모델의 한도를 쓰지 않게 가벼운 모델끼리만 넘어감)
    """
    def _split(value: Optional[str]) -> list[str]:
        return [m.strip() for m in (value or "").split(",") if m.strip()]

    lite = "gemini/gemini-3.5-flash-lite"  # 무료 하루 500번
    if model:
        chain = [model] + _split(os.getenv("LITELLM_FALLBACK_MODELS")) + [lite]
    else:
        first = os.getenv("NEWS_ALERT_MODEL") or "gemini/gemini-3.1-flash-lite"
        chain = [first] + (_split(os.getenv("NEWS_ALERT_FALLBACK_MODELS")) or [lite])
    out: list[str] = []
    for m in chain:
        if m not in out:
            out.append(m)
    return out


def llm_json(prompt: str, max_tokens: int = 16000, model: Optional[str] = None) -> object:
    """model 을 주지 않으면 NEWS_ALERT_MODEL(30분마다 도는 봇용 가벼운 모델)을 쓴다.

    Gemini 무료 한도는 모델마다 따로 세므로, 자주 도는 봇과 아침 브리핑이 다른 모델을 쓰면
    봇이 아침 브리핑 몫까지 써 버리는 일을 막을 수 있다.
    모델이 과부하(503)나 한도 초과(429)로 실패하면 다음 모델로 넘어간다.
    """
    import litellm

    last_err: Exception | None = None
    for current in _model_chain(model):
        for _ in range(2):
            try:
                resp = litellm.completion(
                    model=current,
                    api_key=os.getenv("GEMINI_API_KEY"),
                    messages=[{"role": "user", "content": prompt}],
                    max_tokens=max_tokens,  # Gemini 3는 사고 토큰도 여기서 차감되므로 넉넉히
                    response_format={"type": "json_object"},
                    num_retries=2,  # 일시 오류는 같은 모델로 조금 더 시도
                )
            except Exception as e:  # noqa: BLE001 - 과부하·한도 초과 등: 다음 모델로
                last_err = e
                logger.warning("모델 %s 실패, 다음 모델로 넘어감: %s", current, str(e).splitlines()[0][:150])
                break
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
미국 의회·행정부의 정책 방향도 높은 점수: 관세·의료비·최저임금·에너지와 유가·전쟁 종식·규제처럼 물가나 업종을 바꿀 입법 계획과 발표.
미국 정책별 관련 업종(사업 구조로 추린 후보이며 확정된 사실이 아님. sector와 reason을 쓸 때 참고):
- 메디케이드·ACA 보조금 복원이나 삭감 연기: 수혜 병원·건강보험
- SNAP(식료품 지원) 복원: 수혜 식료품 유통·할인점
- 관세 인하: 수혜 소매 유통·의류·신발(한국 의류 수출 포함) / 철강 관세 인하면 피해 미국 철강
  자동차는 자동차 관세 인하가 제목에 있을 때만 수혜로 본다.
- 이란전 종식·유가 하락: 수혜 항공·크루즈·물류·전력 / 피해 정유·석유 개발(셰일)
- 최저임금 인상: 저가 유통·외식은 소비 증가와 인건비 부담이 엇갈리므로 수혜로 단정하지 않는다.
정책이 무산되거나 반대로 가면 수혜와 피해도 반대로 본다.
이런 정책은 발언·공약·법안 발의만으로는 industry를 true로 하지 않는다. 표결 통과·서명·시행·합의처럼 실제로 진전됐을 때만 true로 한다.
산업 뉴스도 똑같이 중요하다: 시장 전체를 움직이지 않아도 특정 상장 업종의 실적·투자·수요·규제에 뚜렷한 영향을 주면 높은 점수.
  (예: 대형 발전·인프라 사업의 금융 주선·착공·수주, 보험료·전기요금·운임·원자재·제품 가격의 인상·인하,
  업황을 바꾸는 규제·보조금·증설·감산. 호재와 악재 모두)
D램·낸드의 고정거래가격(계약가)·현물가격 변동과 가격 전망치 변경도 높은 점수: 오름세가 멈추거나 내림세로 바뀐 소식을 특히 챙긴다.
낮은 점수: 홍보성 기사, 상품 출시, 인사·행사·스폰서, 생활/부동산 팁, 칼럼성 잡담, 지엽적 지역 뉴스.

규칙:
- 같은 사건을 다룬 기사가 여럿이면 가장 좋은 하나만 고른다.
- 최근 이미 보낸 기사와 같은 사건이면 고르지 않는다(새로운 큰 진전이 있을 때만 예외).
- importance 1~10 점, {MIN_GENERAL_SCORE}점 이상만 포함, 최대 {MAX_GENERAL_PER_RUN}개, 중요도 순 정렬.
- 9~10점은 '속보'로 휴대폰을 바로 울린다. 업종 소식이 아니라 시장 전체를 움직일 방금 일어난 일에만 준다
  (예: 기준금리 결정, 지수 급락·서킷브레이커, 전쟁·대형 제재, 초대형 실적 충격·M&A).
- 8점은 오늘 새로 나온 주요 통계·정책 확정·대형 계약, 그리고 업종에 뚜렷한 영향을 주는 산업 뉴스에 준다.
  요금·보험료·제품 가격·수급 전망은 제목에 구체적인 수치나 시기가 있으면 8점을 줄 수 있다.
- 그 밖의 해설·전망·인터뷰·증권사 의견·목표주가·특징주·장중 시황은 최대 7점.
- sector: 가장 크게 영향받는 업종(예: 태양광, 손해보험). 시장 전체 소식이면 "시장 전체".
- industry: 특정 업종의 실적·투자·수요·규제에 뚜렷한 영향을 주는 산업 뉴스면 true(휴대폰을 바로 울린다).
  시장 전체 소식, 한 회사에만 해당하고 업종에는 영향이 작은 소식, 영향이 불분명한 소식은 false.
- reason: 그 업종에 왜 중요한지 40자 이내 한 구절. 호재·악재 방향이 분명하면 밝히고, 확정 전이면 미확정이라고 쓴다.
  제목에 없는 숫자·회사 이름·사실은 쓰지 않는다.
- ko_title: 한국어 기사면 원제 그대로, 영어 기사면 자연스러운 한국어 제목으로 번역.

최근 이미 보낸 기사:
{sent}

새 기사:
{lines}

JSON으로만 답하라: {{"picks": [{{"id": 번호, "importance": 점수, "ko_title": "...", "sector": "...", "industry": true 또는 false, "reason": "..."}}]}}"""
    data = llm_json(prompt)
    picks = data.get("picks", []) if isinstance(data, dict) else []
    picks = [p for p in picks if int(p.get("importance", 0)) >= MIN_GENERAL_SCORE]
    return picks[:MAX_GENERAL_PER_RUN]


def cluster_track(track: Track, items: list[Item], already_sent: list[str], model: Optional[str] = None) -> list[dict]:
    lines = "\n".join(f"{it.id}. [{it.source}] {it.title} | {it.summary[:120]}" for it in items)
    sent = "\n".join(f"- {t}" for t in already_sent) or "(없음)"
    prompt = f"""다음은 '{track.label}' 주제로 수집한 기사다.
1) {track.relevance}만 남겨라 (동명이인·무관한 기사는 제외).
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


def summarize_track(track: Track, headline: str, articles: list[dict], model: Optional[str] = None) -> dict:
    body = "\n\n".join(
        f"### [{a['source']}] {a['title']}\n{a['text'][:3500]}" for a in articles
    )
    prompt = f"""너는 증권사 리서치센터 애널리스트다.
주제: {headline}

배경(기사로 확인된 사실): {track.background}

엄격한 규칙:
- 정당명, 여당/야당, 소속 기관, 직함은 아래 기사 본문에 그대로 나온 경우에만 쓴다. 추측 금지.
- 정부 위원회를 특정 정당의 기구로 표현하지 마라(정당 '특위'가 별도로 나오면 구분해서 쓴다).
- 기사 본문에 없는 숫자·일정·인물·평가는 쓰지 않는다. 정보가 부족하면 항목을 짧게 쓰거나 빈 값으로 둔다.

아래 기사들(같은 사건)을 읽고 {track.focus}

- summary: 무슨 일이 있었는지 2문장 (본문 근거)
- points: 핵심 내용 3~5개 (각 1문장)
- impact: 주식시장·업종·투자자에게 의미 1~2문장 (과장 금지)
- next: 앞으로 지켜볼 일정/변수 1문장 (기사에 없으면 빈 문자열)

기사:
{body}

JSON으로만 답하라: {{"summary": "...", "points": ["..."], "impact": "...", "next": "..."}}"""
    data = llm_json(prompt, max_tokens=16000, model=model)
    return data if isinstance(data, dict) else {}


def analyze_track(
    track: Track,
    items: list[Item],
    already_sent: list[str],
    model: Optional[str] = None,
) -> list[dict]:
    """한 주제의 새 기사들을 AI 한 번 호출로 '관련 기사 고르기 + 묶기 + 묶음별 요약'까지 한다.

    (예전에는 묶기 1번 + 묶음마다 요약 1번씩이라 AI를 여러 번 불렀다.)
    기사 본문은 미리 읽어 둔다(인터넷만 쓰고 AI 한도는 쓰지 않음). 본문을 못 읽은 기사만 있는 묶음은
    요약하지 않고 제목·링크만 남긴다(추측 요약 금지).
    돌려주는 값: [{"headline", "summary", "points", "impact", "next", "articles": [enrich 결과]}]
    """
    arts = {it.id: enrich(it) for it in items}
    blocks = []
    for it in items:
        a = arts[it.id]
        body = a["text"][:1500] if a["full"] else "(본문 없음 — 이 기사 내용은 요약에 쓰지 말 것)"
        blocks.append(f"### id={it.id} [{it.source}] {it.title}\n{body}")
    sent = "\n".join(f"- {t}" for t in already_sent) or "(없음)"
    prompt = f"""너는 증권사 리서치센터 애널리스트다. 아래는 '{track.label}' 주제로 수집한 새 기사다.

배경(기사로 확인된 사실): {track.background}

할 일:
1) {track.relevance}만 남긴다 (동명이인·무관한 기사는 버린다).
2) 같은 사건/발표를 다룬 기사끼리 묶는다(cluster).
3) 최근 이미 보낸 주제와 같은 사건이면서 새로운 내용이 없으면 버린다.
4) 묶음마다 대표 제목(headline, 한국어, 40자 이내)과 기사 id(대표성 높은 순)를 적고, {track.focus}
   - summary: 무슨 일이 있었는지 2문장
   - points: 핵심 내용 3~5개 (각 1문장)
   - impact: 주식시장·업종·투자자에게 의미 1~2문장 (과장 금지)
   - next: 앞으로 지켜볼 일정/변수 1문장 (없으면 빈 문자열)
   묶음 안 기사가 모두 '(본문 없음)'이면 summary·points·impact·next 는 비워 둔다.

엄격한 규칙:
- 요약은 기사 본문에 나온 내용만 쓴다. 본문에 없는 숫자·일정·인물·평가는 쓰지 않는다.
- 정당명, 여당/야당, 소속 기관, 직함은 본문에 그대로 나온 경우에만 쓴다. 추측 금지.
- 정부 위원회를 특정 정당의 기구로 표현하지 마라.

최근 이미 보낸 주제:
{sent}

기사:
{chr(10).join(blocks)}

JSON으로만 답하라: {{"clusters": [{{"headline": "...", "ids": [번호], "summary": "...", "points": ["..."], "impact": "...", "next": "..."}}]}}"""
    data = llm_json(prompt, model=model)
    clusters = data.get("clusters", []) if isinstance(data, dict) else []
    out = []
    for c in clusters:
        members = [arts[i] for i in c.get("ids", []) if i in arts]
        if not members:
            continue
        if not any(m["full"] for m in members):
            for k in ("summary", "points", "impact", "next"):
                c[k] = [] if k == "points" else ""
        members.sort(key=lambda a: not is_direct_url(a.get("url")))  # 원문 주소 있는 기사 먼저
        c["articles"] = members
        c["headline"] = c.get("headline") or members[0]["title"]
        out.append(c)
    return out


def cluster_kim(items: list[Item], already_sent: list[str], model: Optional[str] = None) -> list[dict]:
    return cluster_track(KIM_TRACK, items, already_sent, model)


def summarize_kim(headline: str, articles: list[dict], model: Optional[str] = None) -> dict:
    return summarize_track(KIM_TRACK, headline, articles, model)


# ---------------------------------------------------------------- 관심종목 (STOCK_LIST)
def watchlist() -> list[str]:
    return [c for c in re.split(r"[,\s]+", os.getenv("STOCK_LIST", "")) if c]


# 관심종목마다 꼭 챙길 주제(사용자가 관심 두는 이유). 종목 이름 검색은 한 번에 10여 건만 와서
# 삼성전자처럼 기사가 많은 종목은 중요한 기사가 밀려난다. {종목코드: (검색어들, 제목에 있어야 할 낱말)}
STOCK_TOPICS: dict[str, tuple[tuple[str, ...], re.Pattern]] = {
    "005930.KS": (
        ("삼성전자 HBM", "삼성전자 파운드리 수주", "삼성전자 반도체 투자", "삼성전자 반도체 공장"),
        re.compile(r"HBM|파운드리", re.I),
    ),
    "000660.KS": (("SK하이닉스 HBM",), re.compile(r"HBM", re.I)),
    "066570.KS": (("LG전자 데이터센터 냉각", "LG전자 액침냉각"), re.compile(r"냉각|액침|공조|HVAC", re.I)),
    "383220.KS": (("F&F 테일러메이드",), re.compile(r"테일러메이드")),
    "007700.KS": (("F&F홀딩스 저PBR",), re.compile(r"PBR", re.I)),
    "489790.KS": (("한화세미텍",), re.compile(r"한화\s*세미텍")),  # HBM용 TC본더를 만드는 비상장 자회사
}


# 텔레그램에서 종목 이름 앞에 붙일 꼬리표(사용자 요청 2026-12-20). 검색과 AI 에는 원래 이름을 그대로 쓴다.
# 직접 = HBM 장비·부품의 수주·고객·공급이 확인된 곳, 간접 = 간접 수혜이거나 HBM 비중이 아직 불분명한 곳.
STOCK_TAGS: dict[str, str] = {
    **dict.fromkeys(("한미반도체", "테크윙", "디아이", "유니테스트", "ISC", "한화비전"), "HBM직접"),
    **dict.fromkeys(
        ("와이씨", "솔브레인", "케이씨텍", "피에스케이홀딩스", "리노공업", "엑시콘", "인텍플러스"), "HBM간접"
    ),
}


def tagged(name: str) -> str:
    """보여 줄 종목 이름. 예: '[HBM직접] 한미반도체'"""
    return f"[{STOCK_TAGS[name]}] {name}" if name in STOCK_TAGS else name


# 제목에 종목 이름이 그대로 없어도 그 종목 이야기로 볼 표현. {종목코드: 정규식}
# 삼성전자는 제목에 '삼성'·'Samsung'으로만 나오는 일이 많다. 계열사와 야구단 등은 빼고,
# 한국어 '삼성'은 전자 사업 낱말이 제목에 함께 있을 때만 후보로 넣는다(마지막 판단은 AI).
_SAMSUNG = (
    r"삼성(?!\s*(?:생명|화재|증권|카드|물산|SDI|SDS|전기|중공업|바이오|에피스|E&A|엔지니어링|자산|액티브|운용|선물|제약|공조|"
    r"출판|웰스토리|벤처|서울병원|병원|의료원|라이온즈|야구|배구|농구|썬더스|블루윙즈|동|역))"
)
_SAMSUNG_WORDS = r"(?:반도체|파운드리|HBM|D램|낸드|메모리|나노|칩|공장|팹|스마트폰|갤럭시|실적|영업이익)"
STOCK_ALIASES: dict[str, re.Pattern] = {
    "489790.KS": re.compile(r"한화\s*세미텍"),
    "005930.KS": re.compile(
        rf"{_SAMSUNG}.*{_SAMSUNG_WORDS}|{_SAMSUNG_WORDS}.*{_SAMSUNG}"
        r"|\bSamsung\b(?!\s+(?:Life|Fire|Securities|Card|C&T|SDI|SDS|Electro-|Heavy|Bio|Epis|E&A|Engineering|Asset|Lions))",
        re.I,
    ),
}


# '홀딩스'를 떼면 따로 상장된 다른 회사 이름이 되는 종목: 줄인 이름으로 찾지 않는다
FULL_NAME_ONLY = {"피에스케이홀딩스"}


def title_names(name: str) -> tuple[str, ...]:
    """기사 제목에서 찾을 이름. 제목에는 '메리츠금융지주'를 '메리츠금융'처럼 줄여 쓰는 일이 많다."""
    if name in FULL_NAME_ONLY:
        return (name,)
    short = re.sub(r"(지주|홀딩스)$", "", name).strip()
    return (name, short) if len(short) >= 3 and short != name else (name,)


def _quotes_naver(codes: list[str]) -> dict[str, dict]:
    """국내 종목 시세를 한 번에. 한글 이름도 함께 온다."""
    by_digits = {c.split(".")[0]: c for c in codes if re.fullmatch(r"\d{6}(\.K[SQ])?", c)}
    if not by_digits:
        return {}
    r = requests.get(
        "https://polling.finance.naver.com/api/realtime/domestic/stock/" + ",".join(by_digits),
        headers=UA, timeout=10,
    )
    r.raise_for_status()
    out = {}
    for d in r.json().get("datas", []):
        code = by_digits.get(d.get("itemCode"))
        if not code:
            continue
        at = datetime.fromisoformat(d["localTradedAt"]).astimezone(KST)
        is_open = d.get("marketStatus") == "OPEN"
        out[code] = {
            "name": d["stockName"],
            "price": float(d["closePrice"].replace(",", "")),
            "pct": float(d["fluctuationsRatio"].replace(",", "")),
            "currency": "KRW",
            "when": f"{at.month}/{at.day} " + (f"{at:%H:%M}" if is_open else "종가"),
            "open": is_open,
        }
    return out


def _quote_yahoo(code: str) -> dict:
    """해외 종목, 또는 네이버가 막혔을 때."""
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{code}",
        params={"range": "5d", "interval": "1d"}, headers=UA, timeout=10,
    )
    r.raise_for_status()
    m = r.json()["chart"]["result"][0]["meta"]
    at = datetime.fromtimestamp(m["regularMarketTime"], timezone.utc).astimezone(KST)
    return {
        "name": m.get("shortName") or code,
        "price": float(m["regularMarketPrice"]),
        "pct": float(m["regularMarketChangePercent"]),
        "currency": m.get("currency") or "",
        "when": f"{at.month}/{at.day} {at:%H:%M}",
    }


def fetch_quotes(store: "Store") -> list[dict]:
    """관심종목 시세(STOCK_LIST 순서). 못 받은 종목은 price=None 으로 두고 지어내지 않는다."""
    codes = watchlist()
    found: dict[str, dict] = {}
    try:
        found = _quotes_naver(codes)
    except Exception as e:  # noqa: BLE001
        logger.warning("네이버 시세 실패, Yahoo 로 대신함: %s", e)
    out = []
    for code in codes:
        known_name = store.get_meta(f"name:{code}")
        q = found.get(code)
        if q:
            store.set_meta(f"name:{code}", q["name"])
        else:
            try:
                q = _quote_yahoo(code)
                q["name"] = known_name or q["name"]
            except Exception as e:  # noqa: BLE001
                logger.warning("시세 실패 %s: %s", code, e)
                q = {"name": known_name or code, "price": None}
        out.append({"code": code, **q})
    return out


def fmt_quotes(quotes: list[dict]) -> str:
    lines = []
    for q in quotes:
        name = html.escape(tagged(q["name"]))
        if q["price"] is None:
            lines.append(f"⚪ {name}  시세 확인 못 함")
            continue
        mark = "🔺" if q["pct"] > 0 else "🟢▼" if q["pct"] < 0 else "▫️"
        price = f"{q['price']:,.0f}원" if q["currency"] == "KRW" else f"{q['price']:,.2f} {q['currency']}"
        lines.append(f"{mark} {name}  {price} ({q['pct']:+.2f}%) · {q['when']}")
    return "\n".join(lines)


def select_watch(items: list[Item], quotes: list[dict], already_sent: list[str]) -> list[dict]:
    """관심종목 기사 중 그 종목 주주가 알아야 할 것만 AI 한 번으로 고른다."""
    stocks = "\n".join(
        f"- {q['name']} ({q['code']})"
        + (f" — 핵심 주제: {', '.join(STOCK_TOPICS[q['code']][0])}" if q["code"] in STOCK_TOPICS else "")
        for q in quotes
    )
    sent = "\n".join(f"- {t}" for t in already_sent) or "(없음)"
    lines = "\n".join(f"{it.id}. [{it.source}] {it.title}" for it in items)
    prompt = f"""너는 아래 관심종목을 가진 개인 투자자를 위한 뉴스 큐레이터다.
새 기사 제목 중 관심종목의 주가·실적·지분·사업에 실제로 영향을 줄 기사만 골라라.

관심종목:
{stocks}

규칙:
- 이름이 비슷한 다른 회사(예: 케이씨 ≠ 케이씨에스·케이씨텍·삼양케이씨아이) 기사는 버린다.
- 제목에 그룹 이름만 있으면(예: '삼성', 'Samsung') 관심종목 회사의 이야기일 때만 고르고, 다른 계열사 이야기면 버린다.
- 홍보·신제품 행사·사회공헌·단순 시황 나열 기사는 버린다.
- 같은 사건은 가장 좋은 기사 하나만. 최근 이미 보낸 기사와 같은 사건이면 버린다(새로운 큰 진전만 예외).
- importance 1~10 점, {MIN_SCORE}점 이상만, 최대 {MAX_GENERAL_PER_RUN}개, 중요도 순.
- 8~10점은 '속보'로 휴대폰을 바로 울린다. 주가에 바로 영향을 줄 새 사실에만 준다
  (예: 실적 발표, 대규모 계약·투자, 인수·매각, 최대주주 변동, 유상증자, 규제·소송, 사고). 전망·해설·목표주가 기사는 최대 7점.
- 핵심 주제에서 양산 시기·생산능력·수주·고객사·인수 진행이 실제로 바뀌었다는 보도는 8점 이상이다.
- stock: 위 목록에 적힌 종목 이름 그대로. title: 한국어면 원제 그대로, 외국어면 한국어로 번역.

최근 이미 보낸 기사:
{sent}

새 기사:
{lines}

JSON으로만 답하라: {{"picks": [{{"id": 번호, "importance": 점수, "stock": "...", "title": "..."}}]}}"""
    data = llm_json(prompt)
    picks = data.get("picks", []) if isinstance(data, dict) else []
    names = {q["name"] for q in quotes}
    picks = [p for p in picks if int(p.get("importance", 0)) >= MIN_SCORE and p.get("stock") in names]
    return picks[:MAX_GENERAL_PER_RUN]


# ---------------------------------------------------------------- 같은 사건 거르기
# 선별 AI 는 '이미 보낸 기사' 긴 목록을 받아도 같은 사건을 자주 놓친다. 그래서 고른 소식마다
# 제목이 비슷한 이전 소식 몇 개만 추려, 같은 사건인지 따로 한 번 더 묻는다.
MAX_SIMILAR = 10            # 후보 하나에 견줄 이전 소식 수
MIN_SIMILARITY = 0.12       # 이보다 안 닮으면 견줄 필요도 없는 새 소식
SURE_SIMILARITY = 0.6       # AI 가 답하지 못했을 때 이만큼 닮았으면 같은 소식으로 봄


def _bigrams(title: str) -> set[str]:
    words = re.findall(r"[0-9a-z가-힣]+", title.lower())
    return {w[i:i + 2] for w in words for i in range(len(w) - 1)}


def find_similar(title: str, others: list[dict]) -> list[tuple[float, dict]]:
    """제목이 비슷한 이전 소식(비슷한 순). 흔한 글자 조각보다 드문 조각이 겹칠수록 높은 점수(0~1)."""
    grams = {id(o): _bigrams(o["title"]) for o in others}
    mine = _bigrams(title)
    weight = {
        g: math.log(1 + (len(others) + 1) / (1 + sum(g in s for s in grams.values()))) for g in mine
    }
    total = sum(weight.values()) or 1.0
    scored = [(sum(weight[g] for g in mine & grams[id(o)]) / total, o) for o in others]
    scored = [x for x in scored if x[0] >= MIN_SIMILARITY]
    return sorted(scored, key=lambda x: -x[0])[:MAX_SIMILAR]


def judge_repeats(cases: list[dict]) -> dict[str, dict]:
    """후보마다 이전 소식과 같은 사건인지, 새로 일어난 사실이 있는지 AI 한 번으로 묻는다.

    cases: [{"ref", "title", "similar": [{"ref", "title"}]}]
    돌려주는 값: {후보 ref: {"same": 이전 소식 ref 또는 None, "new_fact": 새 사실 또는 ""}}
    """
    blocks = "\n\n".join(
        f"후보 {c['ref']}: {c['title']}\n이전 소식:\n" + "\n".join(f"- {s['ref']}: {s['title']}" for s in c["similar"])
        for c in cases
    )
    prompt = f"""너는 뉴스 알림의 중복을 걸러 내는 편집자다. 후보마다 바로 아래 '이전 소식' 중 같은 사건이 있는지 판단하라.

같은 사건이다:
- 같은 회사·기관의 같은 결정·계약·투자·발표·실적·사고를 다룬 기사. 언론사, 표현, 강조점, 숫자 반올림이 달라도 같다.
- 그 사건의 해설·반응·의미·전망·뒷이야기 기사.
다른 사건이다:
- 회사만 같고 다룬 일이 다르다. 업종이나 주제만 비슷하다. 다른 나라·기관의 결정이다.

new_fact 는 같은 사건일 때만, 후보 제목에 '이전 소식' 어디에도 없는 새로 일어난 일이 있을 때만 적는다
(예: 검토→계약 체결, 계약→취소, 금액 변경, 승인·판결). 표현이나 관점, 배경 설명, 세부 수치가 더해진 것뿐이면 빈 문자열.

{blocks}

모든 후보에 답하라. same 은 같은 사건인 이전 소식의 기호 하나, 없으면 null.
JSON으로만 답하라: {{"results": [{{"id": "후보 기호", "same": "기호 또는 null", "new_fact": ""}}]}}"""
    data = llm_json(prompt)
    out = {}
    for r in (data.get("results") or []) if isinstance(data, dict) else []:
        same = r.get("same")
        out[str(r.get("id"))] = {
            "same": None if same in (None, "", "null") else str(same),
            "new_fact": str(r.get("new_fact") or "").strip(),
        }
    return out


def admit(drafts: list[tuple[str, dict]], store: "Store") -> None:
    """고른 소식 중 새 소식만 '보낼 소식함'에 넣는다.

    - 이미 고른 소식과 같은 사건이고 새 사실이 없으면 버린다(칸이 달라도 견준다).
    - 새 사실이 있으면 넣되, 이미 속보로 나간 사건이면 속보로 울리지 않고 모음에 담는다.
    - 주요관심사(김용범호 등)는 같은 주제 안에서만 견주고, 새 사실이 있으면 그대로 속보다.
    """
    general_tracks = ("watch", "general")
    drafts = sorted(drafts, key=lambda d: (d[0] in general_tracks, -d[1].get("importance", 0)))
    known = [{**e, "ref": f"P{e['id']}"} for e in store.recent_events(REPEAT_HOURS)]
    cases = []
    for n, (track, payload) in enumerate(drafts, 1):
        title = payload.get("title") or payload["headline"]
        pool = known if track in general_tracks else [k for k in known if k["track"] == track]
        similar = find_similar(title, pool)
        case = {"ref": f"N{n}", "title": title, "track": track, "payload": payload, "scores": similar,
                "similar": [s for _, s in similar]}
        cases.append(case)
        known.append({"ref": case["ref"], "title": title, "track": track})  # 이번에 함께 고른 것끼리도 견줌

    verdicts: dict[str, dict] = {}
    for c in cases:  # 제목이 똑같으면 물어볼 것도 없이 같은 소식
        twin = next((s for s in c["similar"] if _norm_title(s["title"]) == _norm_title(c["title"])), None)
        if twin:
            verdicts[c["ref"]] = {"same": twin["ref"], "new_fact": ""}
    asked = [c for c in cases if c["similar"] and c["ref"] not in verdicts]
    if asked:
        try:
            verdicts = {**judge_repeats(asked), **verdicts}
        except Exception as e:  # noqa: BLE001 - 소식을 잃지 않게 제목이 거의 같은 것만 거르고 계속
            logger.warning("같은 사건 확인 실패, 제목이 거의 같은 것만 거름: %s", e)

    by_ref = {k["ref"]: k for k in known}
    for c in cases:
        track, payload = c["track"], dict(c["payload"])
        verdict = verdicts.get(c["ref"])
        if verdict is None:
            best = c["scores"][0] if c["scores"] else None
            verdict = {"same": best[1]["ref"] if best and best[0] >= SURE_SIMILARITY else None, "new_fact": ""}
        shown = {s["ref"] for s in c["similar"]}
        before = by_ref[verdict["same"]] if verdict["same"] in shown else None  # 목록에 없는 답은 무시
        mine = by_ref[c["ref"]]
        if before and not verdict["new_fact"]:
            mine.update(event=before["event"], breaking=before["breaking"])
            logger.info("같은 사건이라 뺌: %s ← %s", c["title"], before["title"])
            continue
        event = None
        if before:
            event = before["event"]
            already = any(k.get("event") == event and k.get("breaking") for k in known)
            if track in general_tracks and already:
                payload["followup"] = True
            # 같은 사건의 아직 안 보낸 모음 소식은 새 소식으로 바꿔 한 건만 남긴다
            store.clear_outbox([
                d["id"] for d in store.outbox()
                if d.get("event") == event and d["track"] in general_tracks and not is_breaking(d)
            ])
        breaking = is_breaking({**payload, "track": track})
        event = store.add_sent(track, c["title"], event, breaking)
        mine.update(event=event, breaking=breaking)
        store.add_outbox(track, {**payload, "event": event})
        if track not in general_tracks:
            store.add_digest(track, payload["headline"], {k: v for k, v in payload.items() if k != "headline"})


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
            raise SystemExit(".env(또는 GitHub Secrets)에 TELEGRAM_BOT_TOKEN 과 TELEGRAM_CHAT_ID 를 설정하세요 (또는 --dry-run).")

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


MESSAGE_LIMIT = 3900  # 텔레그램 한 통 최대 4096자보다 조금 작게
GENERAL_LABEL = "📰 주요기사"
IMPORTANT_MARK = "❗중요"  # 업종에 뚜렷한 영향을 주는 산업 뉴스
WATCH_LABEL = "📊 관심종목"
WATCH_NEWS_LABEL = "🗂 관심종목 새 소식"


def why_line(d: dict) -> str:
    """'업종: 이유' 한 줄. AI가 이유를 주지 않았으면 빈 문자열."""
    sector, reason = (" ".join(str(d.get(k) or "").split()) for k in ("sector", "reason"))
    if not reason:
        return ""
    return f"{sector}: {reason}" if sector else reason


def fmt_general(d: dict) -> str:
    e = html.escape
    mark = f"<b>{IMPORTANT_MARK}</b> " if d.get("industry") else ""
    msg = f"• {mark}<b>[{e(d['source'])}]</b> {e(d['title'])}"
    if d["source"] == "Bloomberg" and d["title"] != d["orig_title"]:
        msg += f"\n<i>{e(d['orig_title'])}</i>"
    if why_line(d):
        msg += f"\n→ {e(why_line(d))}"
    return msg + f"\n{e(short_url(d['url']))}"


def fmt_watch(d: dict) -> str:
    e = html.escape
    return f"• <b>{e(tagged(d['stock']))}</b> [{e(d['source'])}] {e(d['title'])}\n{e(short_url(d['url']))}"


def fmt_topic(d: dict) -> str:
    """김용범호·미리캐피탈 소식 하나. 너무 길면 핵심 내용을 뒤에서부터 줄인다."""
    e = html.escape
    points = list(d.get("points") or [])
    while True:
        parts = [f"▶ <b>{e(d['headline'])}</b>"]
        if d.get("summary"):
            parts.append(e(d["summary"]))
        parts += [f"• {e(p)}" for p in points]
        if d.get("impact"):
            parts.append(f"📈 <b>시장 영향</b>: {e(d['impact'])}")
        if d.get("next"):
            parts.append(f"👀 <b>체크 포인트</b>: {e(d['next'])}")
        for a in (d.get("articles") or [])[:3]:
            # 링크를 글자 뒤에 숨기면 텔레그램이 "Open this link?" 확인창을 띄우므로 주소를 그대로 노출
            parts.append(f"📰 [{e(a['source'])}] {e(a['title'])}")
            if is_direct_url(a.get("url")):
                parts.append(e(short_url(a["url"])))
        text = "\n".join(parts)
        if len(text) <= MESSAGE_LIMIT - 200 or not points:
            return text
        points.pop()


def compose(
    rows: list[dict], now_kst: datetime, quotes: str = "", title: str = "🗞 <b>[뉴스 모음]</b>"
) -> list[tuple[str, list[int]]]:
    """보낼 소식을 한 통으로 묶는다. 한 통에 안 들어갈 때만 소식 단위로 나눈다.

    quotes: 관심종목 시세 칸(첫 통 맨 위에 한 번만). 소식 없이 시세만 있어도 한 통을 만든다.

    돌려주는 값: [(메시지, 그 안에 담긴 소식 id들)]
    """
    head = f"{title} {now_kst.month}/{now_kst.day}({'월화수목금토일'[now_kst.weekday()]}) {now_kst:%H:%M}"
    sections = (
        [("watch", WATCH_NEWS_LABEL, fmt_watch)]
        + [(t.key, t.label, fmt_topic) for t in {t.key: t for t in active_tracks() + TRACKS}.values()]
        + [("general", GENERAL_LABEL, fmt_general)]
    )
    out: list[tuple[str, list[int]]] = []
    text, ids = head + (f"\n\n<b>{WATCH_LABEL}</b>\n{quotes}" if quotes else ""), []
    for key, label, fmt in sections:
        shown_label = False
        for d in (r for r in rows if r["track"] == key):
            block = fmt(d)
            add = ("" if shown_label else f"\n\n<b>{html.escape(label)}</b>") + "\n\n" + block
            if ids and len(text) + len(add) > MESSAGE_LIMIT:
                out.append((text, ids))
                text, ids = f"{head} (이어서)", []
                add = f"\n\n<b>{html.escape(label)}</b>\n\n" + block
            text += add
            ids.append(d["id"])
            shown_label = True
    if ids or (quotes and not out):
        out.append((text, ids))
    return out


def is_direct_url(url: Optional[str]) -> bool:
    """언론사 원문 주소인지(구글뉴스 우회 주소가 아닌지)."""
    return bool(url) and url.startswith("http") and "news.google.com" not in url


# ---------------------------------------------------------------- 실행
QUIET_HOURS = os.getenv("NEWS_ALERT_QUIET_HOURS", "23-6")   # 한국 시간, 이 시간대엔 쉼 ('' 이면 안 쉼)
MIN_NEW_GENERAL = _env_int("NEWS_ALERT_MIN_NEW", 1)          # 새 일반 기사가 이보다 적으면 AI 안 부르고 모아 둠
MAX_WAIT_HOURS = _env_int("NEWS_ALERT_MAX_WAIT_HOURS", 3)    # 그래도 이 시간 넘게 모았으면 처리
BREAKING_GENERAL = _env_int("NEWS_ALERT_BREAKING_SCORE", 9)         # 주요기사: 이 점수부터 속보
BREAKING_WATCH = _env_int("NEWS_ALERT_BREAKING_WATCH_SCORE", 8)     # 관심종목 기사: 이 점수부터 속보
BRIEF_HOURS = _env_int("NEWS_ALERT_BRIEF_HOURS", 3)                 # 속보가 아닌 소식을 묶어 보내는 간격
MAX_BRIEF_GENERAL = _env_int("NEWS_ALERT_BRIEF_MAX", 7)             # 한 통에 담을 주요기사 수(중요한 순)
OVERNIGHT_HOURS = _env_int("NEWS_ALERT_OVERNIGHT_HOURS", 12)        # 아침 브리핑이 '밤사이'로 보는 시간
MOVE_STEP = _env_int("NEWS_ALERT_MOVE_PCT", 5)                      # 관심종목이 이만큼(%) 움직일 때마다 속보, 0이면 끔
MAX_GENERAL_CANDIDATES = 250                                        # 한 번에 AI에 넘길 일반 기사 수
MAX_TRACK_ITEMS = _env_int("NEWS_ALERT_MAX_TRACK_ITEMS", 8)  # 한 번에 AI에 넘길 주제 기사 수


def in_quiet_hours(now_kst: datetime, spec: Optional[str] = None) -> bool:
    spec = QUIET_HOURS if spec is None else spec
    m = re.fullmatch(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*", spec or "")
    if not m:
        return False
    start, end = int(m.group(1)), int(m.group(2))
    h = now_kst.hour
    return start <= h < end if start < end else (h >= start or h < end)


def _window_start(store: "Store", meta_key: str, now: datetime) -> datetime:
    """기사를 볼 시작 시각: 기본 MAX_AGE_HOURS 전, 마지막 처리 뒤 쉬었다면 그때부터(최대 24시간)."""
    start = now - timedelta(hours=MAX_AGE_HOURS)
    last = store.get_meta(meta_key)
    if last:
        since_last = datetime.fromtimestamp(float(last), timezone.utc) - timedelta(hours=1)
        start = min(start, since_last)
    return max(start, now - timedelta(hours=24))


def run_track(track: Track, items: list[Item], store: "Store") -> list[tuple[str, dict]]:
    """새 기사를 묶고 요약해서 보낼 후보로 돌려준다."""
    if not items:
        return []
    # 새 것부터 MAX_TRACK_ITEMS 개만 이번에 처리 (나머지는 '안 본 것'으로 남겨 다음 실행 때)
    items = sorted(items, key=lambda x: x.published or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    batch = items[:MAX_TRACK_ITEMS]
    for i, it in enumerate(batch, 1):
        it.id = i
    try:
        clusters = analyze_track(track, batch, store.recent_sent(track.key, 72))
    except Exception as e:  # noqa: BLE001
        logger.error("%s 분석 실패(다음 실행 때 재시도): %s", track.label, e)
        return []
    drafts = []
    for c in clusters:
        if not c.get("summary") and not c.get("points"):
            c["headline"] = c["articles"][0]["title"]  # 요약을 못 했으면 '○○ 관련 기사' 대신 기사 제목 그대로
        payload = {k: c.get(k) for k in ("summary", "points", "impact", "next")} | {"articles": [
            {"source": a["source"], "title": a["title"], "url": a["url"]} for a in c["articles"][:3]
        ]}
        drafts.append((track.key, {"headline": c["headline"], **payload}))
    store.mark_seen([it.key for it in batch])
    return drafts


def balance_sources(items: list[Item], limit: int) -> list[Item]:
    """limit 건을 언론사별로 돌아가며 새 기사부터 고른다(목록 뒤쪽 언론사가 통째로 잘리지 않게)."""
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    by_source: dict[str, list[Item]] = {}
    for it in sorted(items, key=lambda x: x.published or oldest, reverse=True):
        by_source.setdefault(it.source, []).append(it)
    rounds = zip_longest(*by_source.values())
    return [it for group in rounds for it in group if it is not None][:limit]


def run_general(new_general: list[Item], store: "Store", now: datetime, hold_if_few: bool) -> list[tuple[str, dict]]:
    """일반 기사 중 중요한 것만 골라 보낼 후보로 돌려준다."""
    if not new_general:
        return []
    waited_hours = (now.timestamp() - float(store.get_meta("last_general_ts") or 0)) / 3600
    if hold_if_few and len(new_general) < MIN_NEW_GENERAL and waited_hours < MAX_WAIT_HOURS:
        logger.info("새 일반 기사 %d건뿐이라 AI를 부르지 않고 다음 실행까지 모아 둠", len(new_general))
        return []
    cand = balance_sources(new_general, MAX_GENERAL_CANDIDATES)
    for i, it in enumerate(cand, 1):
        it.id = i
    by_id = {it.id: it for it in cand}
    try:
        picks = select_general(cand, store.recent_sent(("general", "watch"), 24))
    except Exception as e:  # noqa: BLE001
        logger.error("주요기사 선별 실패(다음 실행 때 재시도): %s", e)
        return []
    drafts = []
    for p in picks:
        it = by_id.get(int(p.get("id", -1)))
        if not it:
            continue
        url = it.link
        if it.via_gnews:
            url = (resolve_via_search(it) or {}).get("url") or ""
        if not is_direct_url(url):
            logger.info("원문 주소를 찾지 못해 건너뜀: %s", it.title)
            continue
        ko_title = p.get("ko_title") or it.title
        drafts.append(("general", {
            "source": it.source, "title": ko_title, "orig_title": it.title, "url": url,
            "importance": int(p.get("importance", 0)),
            "sector": p.get("sector") or "", "reason": p.get("reason") or "",
            "industry": p.get("industry") is True,
        }))
    store.mark_seen([it.key for it in cand])
    store.set_meta("last_general_ts", str(now.timestamp()))
    return drafts


def run_watch(items: list[Item], quotes: list[dict], store: "Store") -> list[tuple[str, dict]]:
    """관심종목 기사 중 중요한 것만 골라 보낼 후보로 돌려준다."""
    cand = [it for it in items if is_direct_url(it.link)][:80]
    if not cand:
        return []
    for i, it in enumerate(cand, 1):
        it.id = i
    by_id = {it.id: it for it in cand}
    try:
        picks = select_watch(cand, quotes, store.recent_sent(("watch", "general"), 48))
    except Exception as e:  # noqa: BLE001
        logger.error("관심종목 기사 선별 실패(다음 실행 때 재시도): %s", e)
        return []
    drafts = []
    for p in picks:
        it = by_id.get(int(p.get("id", -1)))
        if not it:
            continue
        title = p.get("title") or it.title
        drafts.append(("watch", {
            "stock": p["stock"], "source": it.source, "title": title, "url": it.link,
            "importance": int(p.get("importance", 0)),
        }))
    store.mark_seen([it.key for it in cand])
    return drafts


def is_breaking(d: dict) -> bool:
    if d.get("followup"):
        return False  # 이미 속보로 알린 사건의 후속 소식은 모음에 담는다
    if d["track"] == "general":
        return bool(d.get("industry")) or d.get("importance", 0) >= BREAKING_GENERAL
    if d["track"] == "watch":
        return d.get("importance", 0) >= BREAKING_WATCH
    return True  # 김용범호·미리캐피탈·브룩필드 새 소식은 항상 바로


def is_industry_alert(d: dict) -> bool:
    """바로 보내되 시장 전체 속보와는 다른 통으로 보낼 산업 뉴스."""
    return d["track"] == "general" and bool(d.get("industry")) and d.get("importance", 0) < BREAKING_GENERAL


def big_moves(quotes: list[dict], store: "Store", today: str) -> list[tuple[dict, str]]:
    """장중에 ±MOVE_STEP% 단위를 새로 넘은 관심종목. 같은 날 같은 단계는 한 번만. AI 호출 없음."""
    out = []
    for q in quotes:
        if not MOVE_STEP or not q.get("open") or q["price"] is None:
            continue
        level = int(abs(q["pct"]) // MOVE_STEP)
        if not level:
            continue
        sign = "+" if q["pct"] > 0 else "-"
        day, _, last = (store.get_meta(f"move:{q['code']}") or "").partition("|")
        if day == today and last[:1] == sign and int(last[1:]) >= level:
            continue
        out.append((q, f"{today}|{sign}{level}"))
    return out


def flush(store: "Store", tg: "Telegram", now: datetime, quotes: list[dict]) -> bool:
    """속보는 바로, 나머지는 BRIEF_HOURS 마다 한 통으로 보낸다.

    보낸 것만 지우므로 실패한 것은 다음 실행 때 다시 보낸다.
    """
    now_kst = now.astimezone(KST)
    rows = store.outbox()
    ok = True

    def deliver(messages: list[tuple[str, list[int]]], what: str) -> bool:
        good = True
        for text, ids in messages:
            if tg.send(text):
                store.clear_outbox(ids)
                logger.info("%s: %s %d건", "시험 출력" if tg.dry_run else "텔레그램 발송 완료", what, len(ids))
            else:
                good = False
        return good

    industry = [d for d in rows if is_breaking(d) and is_industry_alert(d)]
    breaking = [d for d in rows if is_breaking(d) and not is_industry_alert(d)]
    moves = big_moves(quotes, store, f"{now_kst:%Y-%m-%d}")
    if breaking or moves:
        # 시세는 속보에 나온 종목만
        names = {d["stock"] for d in breaking if d["track"] == "watch"} | {q["name"] for q, _ in moves}
        prices = fmt_quotes([q for q in quotes if q["name"] in names])
        if deliver(compose(breaking, now_kst, prices, title="🚨 <b>[속보]</b>"), "속보"):
            for q, mark in moves:
                store.set_meta(f"move:{q['code']}", mark)
        else:
            ok = False

    if industry and not deliver(compose(industry, now_kst, title=f"{IMPORTANT_MARK} <b>[산업 뉴스]</b>"), "산업 뉴스"):
        ok = False

    rest = [d for d in rows if not is_breaking(d)]
    due = now.timestamp() - float(store.get_meta("last_brief_ts") or 0) >= BRIEF_HOURS * 3600
    if rest and due:
        general = sorted((d for d in rest if d["track"] == "general"), key=lambda d: -d.get("importance", 0))
        picked = [d for d in rest if d["track"] != "general"] + general[:MAX_BRIEF_GENERAL]
        if deliver(compose(picked, now_kst, fmt_quotes(quotes)), "모음"):
            dropped = general[MAX_BRIEF_GENERAL:]  # 덜 중요한 것은 보내지 않고 버림
            store.clear_outbox([d["id"] for d in dropped])
            store.forget_sent("general", [d["title"] for d in dropped])
            store.set_meta("last_brief_ts", str(now.timestamp()))
        else:
            ok = False
    elif rest:
        logger.info("속보가 아닌 소식 %d건은 다음 모음 때까지 보관", len(rest))
    return ok


def run_once(dry_run: bool, init_only: bool = False, collect_only: bool = False) -> bool:
    """한 번 실행. collect_only 면 모으고 요약만 하고 보내지 않는다(아침 브리핑이 담아서 보냄).

    돌려주는 값: 보내야 할 것을 모두 보냈으면 True.
    """
    store = Store(DB_PATH)
    if dry_run:
        store.use_memory_copy()
    tg = None if collect_only else Telegram(dry_run)
    now = datetime.now(timezone.utc)

    if not init_only and not dry_run and not collect_only and in_quiet_hours(now.astimezone(KST)):
        logger.info("쉬는 시간(%s시, 한국 시간)이라 건너뜀 — 그동안 나온 기사는 다음 실행 때 모아서 봄", QUIET_HOURS)
        return True

    memory_prices = [it for it in collect(MEMORY_PRICE_FEEDS) if MEMORY_PRICE_TITLE.search(it.title)]
    general = dedupe(collect(GENERAL_FEEDS) + memory_prices)
    tracks = active_tracks()
    searched = {t.key: dedupe(collect(list(t.feeds))) for t in tracks}
    quotes = fetch_quotes(store)
    stock_names = [q["name"] for q in quotes if q["name"] != q["code"]]  # 이름을 모르면 검색하지 않음
    stock_names = list(dict.fromkeys(t for n in stock_names for t in title_names(n)))
    stock_news = dedupe(collect([("", _bing(f'"{n}"', last_24h=True)) for n in stock_names])) if stock_names else []
    topics = [STOCK_TOPICS[q["code"]] for q in quotes if q["code"] in STOCK_TOPICS]
    aliases = [STOCK_ALIASES[q["code"]] for q in quotes if q["code"] in STOCK_ALIASES]

    def about_stock(title: str) -> bool:
        return any(n in title for n in stock_names) or any(a.search(title) for a in aliases)

    topic_news = [
        it for queries, words in topics
        for it in collect([("", _bing(query, last_24h=True)) for query in queries])
        if words.search(it.title) or about_stock(it.title)
    ]

    if init_only or (store.is_empty() and not dry_run and not collect_only):
        # 첫 실행: 지금 있는 기사는 '본 것'으로만 기록해 폭탄 발송 방지. 대신 연결 확인 메시지를 한 통 보냄
        all_items = general + stock_news + topic_news + [it for items in searched.values() for it in items]
        if tg and not init_only and not tg.send(
            "✅ <b>뉴스 알림 연결 완료</b>\n다음 실행부터 새 소식을 한 통으로 묶어 보내드려요."
        ):
            logger.error("연결 확인 메시지를 보내지 못함 — 토큰과 Chat ID 를 확인하세요")
            return False
        store.mark_seen([it.key for it in all_items])
        store.set_meta("last_track_ts", str(now.timestamp()))
        store.set_meta("last_general_ts", str(now.timestamp()))
        logger.info("초기화 완료: 기존 기사 %d건 기록", len(all_items))
        return True

    track_from = _window_start(store, "last_track_ts", now)
    general_from = _window_start(store, "last_general_ts", now)
    # 검색에는 기사가 몇 시간 늦게 올라오기도 하므로 넉넉히 본다(이미 본 기사는 fresh 가 거른다).
    watch_from = min(track_from, now - timedelta(hours=OVERNIGHT_HOURS))
    if collect_only:
        # 아침 브리핑은 하루 한 번(GitHub)이라 '마지막 실행 이후' 대신 정해진 시간만 본다:
        # 기사는 밤사이 것만(낮 소식은 PC 속보가 이미 보냄), 김용범호·미리캐피탈은 브리핑 칸과 같은 36시간.
        general_from = watch_from = now - timedelta(hours=OVERNIGHT_HOURS)
        track_from = now - timedelta(hours=36)

    def fresh(it: Item, since: datetime) -> bool:
        return not store.is_seen(it.key) and (it.published is None or it.published >= since)

    # 주제별 후보: 그 주제 검색 결과 + 일반 피드 중 제목에 키워드가 있는 기사.
    # 한 기사는 먼저 나온 주제 하나에만 넣는다.
    taken: set[str] = set()
    per_track: dict[str, list[Item]] = {}
    # 김용범 위원장은 메리츠금융지주 부회장이기도 해서, 위원회 얘기가 아닌 회사 기사는 관심종목 쪽으로 보낸다.
    def company_only(it: Item) -> bool:
        return any(n in it.title for n in stock_names) and not COMMITTEE_WORDS.search(it.title)

    for t in tracks:
        pool = dedupe(searched[t.key] + [it for it in general if t.keywords.search(it.title)])
        cands = [
            it for it in pool
            if t.keywords.search(it.title + " " + it.summary) and fresh(it, track_from) and it.key not in taken
            and not (t is KIM_TRACK and company_only(it))
        ]
        taken.update(it.key for it in cands)
        per_track[t.key] = cands
    # 관심종목: 제목에 종목 이름이나 별칭(STOCK_ALIASES)이 있는 기사(종목 검색 결과 + 일반 피드)
    topic_keys = {it.key for it in topic_news}
    new_watch = [
        it for it in dedupe(topic_news + stock_news + general + searched.get(KIM_TRACK.key, []))
        if (it.key in topic_keys or about_stock(it.title)) and fresh(it, watch_from) and it.key not in taken
    ]
    taken.update(it.key for it in new_watch)
    new_general = [it for it in general if fresh(it, general_from) and it.key not in taken]
    logger.info(
        "새 기사: 일반 %d건, 관심종목 %d건, %s",
        len(new_general),
        len(new_watch),
        ", ".join(f"{t.label.split(' ', 1)[1]} 후보 {len(per_track[t.key])}건" for t in tracks),
    )

    drafts: list[tuple[str, dict]] = []
    for t in tracks:
        drafts += run_track(t, per_track[t.key], store)
    drafts += run_watch(new_watch, quotes, store)
    store.set_meta("last_track_ts", str(now.timestamp()))
    drafts += run_general(new_general, store, now, hold_if_few=not collect_only)
    admit(drafts, store)

    if collect_only:
        logger.info("모으기만 함: 보낼 소식 %d건을 아침 브리핑에 넘김", len(store.outbox()))
        return True
    sent = flush(store, tg, now, quotes)
    return kcif.run(store, tg.send, llm_json, now, _model_chain(None)[:2]) and sent


class _ErrorCounter(logging.Handler):
    """AI 선별 실패처럼 기록만 남기고 넘어간 오류도 세어 둔다(아침 모으기를 실패로 알리기 위해)."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


def main() -> None:
    ap = argparse.ArgumentParser(description="경제 주요기사 텔레그램 알림 봇")
    ap.add_argument("--dry-run", action="store_true", help="텔레그램 대신 콘솔에 출력 (기록도 남기지 않음)")
    ap.add_argument("--loop", type=int, default=0, help="N초마다 반복 실행")
    ap.add_argument("--init", action="store_true", help="현재 기사들을 본 것으로만 기록하고 종료")
    ap.add_argument("--collect-only", action="store_true", help="모으고 요약만 하고 보내지 않음 (아침 브리핑용)")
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

    errors = _ErrorCounter()
    if args.collect_only:
        logger.addHandler(errors)

    while True:
        ok = False
        try:
            ok = run_once(args.dry_run, init_only=args.init, collect_only=args.collect_only)
        except SystemExit:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("실행 중 오류")
        if not args.loop or args.init:
            if not ok or errors.count:  # GitHub Actions 에서 실패로 보이게
                raise SystemExit(1)
            break
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
