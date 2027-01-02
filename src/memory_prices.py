# -*- coding: utf-8 -*-
"""
D램·낸드 계약가(고정거래가격)를 달마다 기록하고, 아침 브리핑에 전월 대비 변화를 한 줄 넣는다.

- 계약가는 트렌드포스(D램익스체인지)가 매달 마지막 영업일쯤 발표한다. 그 사이트는 이용약관이 자동 수집을 막으므로
  접속하지 않고, 수치를 보도한 국내 기사를 찾아 읽는다.
- 숫자는 정해진 문장 규칙으로만 뽑고 AI 는 쓰지 않는다. 언론사 두 곳 이상이 같은 값을 적었을 때만 기록한다.
- 기록은 뉴스 봇과 같은 파일(data/news_alert.db)에 둔다. 한 번 기록한 값은 바꾸지 않는다.
- 새 달 값을 아직 못 찾았으면 마지막으로 기록한 달을 그 달 이름과 함께 보여 준다.
- MORNING_BRIEF_MEMORY=false 면 끈다.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class Product:
    key: str
    label: str
    words: re.Pattern


# 기사에서 찾을 제품. 용량은 칩 단위(Gb)만 본다. 모듈(GB)은 가격이 전혀 다르다.
PRODUCTS: Tuple[Product, ...] = (
    Product("ddr5_16gb", "DDR5 16Gb", re.compile(r"(?:DDR5|DDR\)5).*?(?<!\d)16(?:Gb|기가비트)")),
    Product("ddr4_8gb", "DDR4 8Gb", re.compile(r"(?:DDR4|DDR\)4).*?(?<!\d)8(?:Gb|기가비트)")),
    Product("nand_128gb", "낸드 128Gb", re.compile(r"(?<!\d)128(?:Gb|기가비트)")),
)

# 기능을 만든 날(2027-01-02) 기사로 확인한 값(달러). 기록 파일이 새로 만들어져도 여기서 이어진다.
SEED: Dict[str, Dict[str, float]] = {
    "2026-10": {"ddr5_16gb": 50.0, "ddr4_8gb": 27.5, "nand_128gb": 30.61},
    "2026-11": {"ddr5_16gb": 51.0, "ddr4_8gb": 28.0, "nand_128gb": 28.17},
    "2026-12": {"ddr5_16gb": 46.0, "ddr4_8gb": 28.0, "nand_128gb": 24.25},
}

QUERIES = ("D램 고정거래가격", "PC용 D램 고정거래가격", "DDR5 16Gb 고정거래가격", "낸드 고정거래가격")
MIN_SOURCES = 2
MAX_ARTICLES = 20
SEARCH_FROM, SEARCH_UNTIL = 28, 15  # 그달 28일부터 다음 달 15일까지만 새 값을 찾는다
SAME = 0.006  # 28.17 과 28.2 처럼 반올림만 다른 값은 같은 값으로 본다


# ---------------------------------------------------------------------------
# 달 계산
# ---------------------------------------------------------------------------

def _shift(month: str, by: int) -> str:
    year, mon = map(int, month.split("-"))
    total = year * 12 + mon - 1 + by
    return f"{total // 12}-{total % 12 + 1:02d}"


def target_month(today: date) -> Optional[str]:
    """지금 찾아볼 달. 발표 때가 아니면 None."""
    this = f"{today:%Y-%m}"
    if today.day >= SEARCH_FROM:
        return this
    return _shift(this, -1) if today.day <= SEARCH_UNTIL else None


# ---------------------------------------------------------------------------
# 기사에서 숫자 뽑기
# ---------------------------------------------------------------------------

_USD = r"(\d+(?:\.\d+)?)\s*달러"
_NOW = re.compile(_USD + r"(?:\s*\([^)]*\))?(?:로|를)")  # '46달러로', '46달러(약 6만원)로' — 이번 값은 늘 이 꼴
_NOT_CHIP_CONTRACT = re.compile(r"현물|기가바이트|\dGB|전년|1년 전")


def parse_article(text: str, month: str, published: date) -> Dict[str, Tuple[float, Optional[float]]]:
    """기사 본문에서 month 의 계약가를 뽑는다: {제품: (이번 달, 전월 또는 None)}.

    애매한 문장(제품이 둘, 다른 달, 모듈·현물 가격)은 버린다. 적힌 등락률이 숫자와 안 맞아도 버린다.
    """
    mon = int(month[-2:])
    if not re.search(rf"(?<!\d){mon}월", text):
        return {}
    early = f"{published:%Y-%m}" == month  # 그달 안에 나온 기사의 '지난달'은 전월, 다음 달 기사의 '지난달'은 그달
    out: Dict[str, Tuple[float, Optional[float]]] = {}
    for sentence in re.split(r"(?<=다\.)\s*|(?<=\.)\s+|\n", text):
        if "고정거래가" not in sentence or _NOT_CHIP_CONTRACT.search(sentence):
            continue
        now = _NOW.search(sentence)
        found = [p for p in PRODUCTS if p.words.search(sentence)]
        if not now or len(found) != 1 or found[0].key in out:
            continue
        before = sentence[: now.start()]
        months = {int(m) for m in re.findall(r"(?<!\d)(\d{1,2})월", before)}
        if months and mon not in months:
            continue
        if early and re.search(r"지난달|전월|전달", before) and "이달" not in before and not months:
            continue
        if not early and "이달" in before:
            continue
        price = float(now.group(1))
        others = [float(x) for x in re.findall(_USD, sentence[: now.start()] + " " + sentence[now.end():])]
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", sentence)
        previous: Optional[float] = None
        if pct:
            down = re.search(r"내렸|내린|하락|급락|떨어|낮아|폭락|감소", sentence[pct.end():])
            change = float(pct.group(1)) * (-1 if down else 1)
            previous = next((x for x in others if x and abs((price / x - 1) * 100 - change) <= 0.6), None)
            if others and previous is None:
                continue
        elif re.search(r"(?:전월|전달|지난달|\d월)[과와]\s*(?:같|동일)", sentence):
            previous = price
        out[found[0].key] = (price, previous)
    return out


def agree(values: Sequence[Tuple[str, float]]) -> Optional[float]:
    """(언론사, 값) 목록에서 MIN_SOURCES 곳 이상이 같이 적은 값. 서로 다른 값이 맞서면 None."""
    groups: List[List[Tuple[str, float]]] = []
    for source, value in values:
        group = next((g for g in groups if abs(g[0][1] / value - 1) <= SAME), None)
        if group is None:
            groups.append([(source, value)])
        else:
            group.append((source, value))
    counts = sorted(((len({s for s, _ in g}), g) for g in groups), key=lambda x: -x[0])
    if not counts or counts[0][0] < MIN_SOURCES or (len(counts) > 1 and counts[1][0] == counts[0][0]):
        return None
    return max((v for _, v in counts[0][1]), key=lambda v: len(f"{v:g}"))  # 가장 자세히 적은 값


# ---------------------------------------------------------------------------
# 기사 찾기
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Article:
    source: str
    published: date
    text: str


def fetch_articles(month: str) -> List[Article]:
    """month 계약가 발표 즈음(그달 25일~다음 달 15일)에 나온 기사."""
    from news_alert import bot as nb

    items = nb.dedupe([it for q in QUERIES for it in nb.fetch_feed("", nb._bing(q))])
    start = date.fromisoformat(f"{month}-25")
    until = date.fromisoformat(f"{_shift(month, 1)}-15")
    picked = []
    for it in items:
        day = it.published.astimezone(KST).date() if it.published else None
        # MSN 은 본문이 비어서 읽을 수 없다
        if day and start <= day <= until and "msn.com" not in it.link and nb.MEMORY_PRICE_TITLE.search(it.title):
            picked.append((it, day))
    picked = picked[:MAX_ARTICLES]
    with ThreadPoolExecutor(max_workers=6) as pool:
        texts = list(pool.map(lambda x: nb.fetch_article_text(x[0].link), picked))
    return [Article(it.source, day, text) for (it, day), text in zip(picked, texts) if text]


# ---------------------------------------------------------------------------
# 기록
# ---------------------------------------------------------------------------

class Book:
    """달·제품별 계약가 기록."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS contract_price (month TEXT, product TEXT, price REAL, PRIMARY KEY (month, product))"
        )
        for month, prices in SEED.items():
            for product, price in prices.items():
                self.add(month, product, price)

    def add(self, month: str, product: str, price: float) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO contract_price VALUES (?, ?, ?)", (month, product, price))

    def get(self, month: str, product: str) -> Optional[float]:
        row = self.db.execute(
            "SELECT price FROM contract_price WHERE month=? AND product=?", (month, product)
        ).fetchone()
        return row[0] if row else None

    def last_month(self, product: str) -> Optional[str]:
        return self.db.execute("SELECT MAX(month) FROM contract_price WHERE product=?", (product,)).fetchone()[0]

    def close(self) -> None:
        self.db.close()


def update(book: Book, today: date, fetch: Callable[[str], List[Article]] = fetch_articles) -> None:
    """발표 때이고 아직 없는 값이 있으면 기사에서 찾아 기록한다."""
    month = target_month(today)
    if month is None or all(book.get(month, p.key) is not None for p in PRODUCTS):
        return
    articles = fetch(month)
    parsed = [(a.source, parse_article(a.text, month, a.published)) for a in articles]
    for p in PRODUCTS:
        if book.get(month, p.key) is not None:
            continue
        rows = [(source, *found[p.key]) for source, found in parsed if p.key in found]
        price = agree([(source, now) for source, now, _ in rows])
        if price is None:
            logger.info("[계약가] %s %s: 아직 확인 못 함 (기사 %d건)", month, p.label, len(rows))
            continue
        book.add(month, p.key, price)
        logger.info("[계약가] %s %s: $%g 기록 (기사 %d건)", month, p.label, price, len(rows))
        previous = agree([(source, before) for source, _, before in rows if before is not None])
        if previous is not None:  # 지난달 기록을 놓쳤어도 전월 대비를 낼 수 있게. 이미 있으면 그대로 둔다
            book.add(_shift(month, -1), p.key, previous)


# ---------------------------------------------------------------------------
# 브리핑 한 줄
# ---------------------------------------------------------------------------

def _line(book: Book) -> str:
    latest = {p.key: book.last_month(p.key) for p in PRODUCTS}
    newest = max(m for m in latest.values() if m)
    parts = []
    for p in PRODUCTS:
        month = latest[p.key]
        if month is None:
            continue
        price, before = book.get(month, p.key), book.get(_shift(month, -1), p.key)
        late = "" if month == newest else f"({int(month[-2:])}월)"
        if before is None:
            change = "전월 값 없음"
        else:
            pct = round((price / before - 1) * 100, 1)
            change = f"{pct:+.1f}%" if pct else "변동 없음"
        parts.append(f"{p.label}{late} ${price:g} ({change})")
    return f"**메모리 계약가** {int(newest[-2:])}월, 전월 대비 · " + " · ".join(parts)


def build_brief_lines(
    now: Optional[datetime] = None, path: Optional[Path] = None,
    fetch: Callable[[str], List[Article]] = fetch_articles,
) -> List[str]:
    """아침 브리핑에 넣을 줄. 기사를 못 읽어도 기록해 둔 값은 보여 준다."""
    if path is None:
        from news_alert import bot as nb

        path = nb.DB_PATH
    book = Book(path)
    try:
        try:
            update(book, (now or datetime.now(KST)).astimezone(KST).date(), fetch)
        except Exception as exc:  # 새 값 찾기에 실패해도 지난 기록은 보여 준다
            logger.warning("[계약가] 새 값 찾기 실패: %s", exc)
        return [_line(book)]
    finally:
        book.close()


def enabled() -> bool:
    return os.getenv("MORNING_BRIEF_MEMORY", "true").strip().lower() not in {"0", "false", "no", "off"}
