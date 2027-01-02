# -*- coding: utf-8 -*-
"""
아침 한 장 브리핑 (디스코드용 짧은 메시지)

긴 분석은 reports/ 보고서 파일에 그대로 두고, 디스코드에는 휴대폰 한 화면에
들어오는 요약만 보낸다. 구성:

1. 오늘 자세: 코스피·코스닥·나스닥이 35일 평균 위면 단기 ✓, 120일 평균 위면 스윙 ✓
2. 지난밤 미국: S&P500·나스닥·필라델피아 반도체 지수의 마지막 거래일 등락률
   + 메모리 계약가: 마지막으로 발표된 달의 D램·낸드 계약가와 전월 대비 변화 (src/memory_prices.py)
3. 아이디어 판정: 등록해 둔 아이디어의 맞음·틀림이 정해진 날에만 (전체는 토요일 주간 점검, src/idea_tracker.py)
4. 종목마다 세 줄: 결론 / 오늘 볼 가격(20일 평균, 최근 20일 최고가) / 미국 짝꿍들 등락률과 평균
   + 근거 뉴스 한 건(제목과 링크)

숫자는 모두 Yahoo Finance에서 실제로 받아 온 값만 쓴다. 받지 못한 값은
"확인 못 함"으로 적고 지어내지 않는다.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

NA = "확인 못 함"
KST = timezone(timedelta(hours=9))  # GitHub 컴퓨터는 UTC 라서, 날짜는 늘 한국 시간으로 적는다

# 오늘 자세: (표시 이름, Yahoo 기호)
POSTURE_INDICES: Tuple[Tuple[str, str], ...] = (
    ("코스피", "^KS11"),
    ("코스닥", "^KQ11"),
    ("나스닥", "^IXIC"),
)
SHORT_MA = 35
SWING_MA = 120

# 지난밤 미국: (표시 이름, Yahoo 기호)
US_INDICES: Tuple[Tuple[str, str], ...] = (
    ("S&P500", "^GSPC"),
    ("나스닥", "^IXIC"),
    ("필라델피아 반도체", "^SOX"),
)

PRICE_WINDOW = 20


@dataclass(frozen=True)
class Peer:
    symbol: str
    name: str
    reason: str = ""


# 종목 → 미국 같은 업종 짝꿍들. 사업이 비슷한 회사 중 최근 1년 주간 등락이 더 비슷했던 곳으로 골랐다(2026-12-15).
# MORNING_BRIEF_PEERS 환경변수에 적은 종목은 그 내용으로 바뀐다(같은 종목을 여러 번 적으면 짝꿍이 여러 개).
_MEMORY = "메모리·저장장치 업체"
_GOLF = "테일러메이드와 경쟁하는 골프 업체 2곳 + 의류 대표, 주가는 따로 움직이는 편"
DEFAULT_PEERS: Dict[str, Tuple[Peer, ...]] = {
    "005930.KS": (Peer("MU", "마이크론", _MEMORY), Peer("SNDK", "샌디스크"), Peer("WDC", "웨스턴디지털")),
    "000660.KS": (Peer("MU", "마이크론", _MEMORY), Peer("SNDK", "샌디스크"), Peer("WDC", "웨스턴디지털")),
    "005380.KS": (Peer("GM", "GM", "미국 대형 완성차 업체"),),
    "029460.KS": (
        Peer("ENTG", "인테그리스", "반도체 장비·소재 업체"),
        Peer("LRCX", "램리서치"),
        Peer("AMAT", "어플라이드머티어리얼즈"),
    ),
    "066570.KS": (
        Peer("VRT", "버티브", "AI 데이터센터 냉각·공조 업체"),
        Peer("NVT", "엔벤트"),
        Peer("JCI", "존슨콘트롤즈"),
    ),
    "138040.KS": (Peer("AIG", "AIG", "미국 보험사"), Peer("HIG", "하트퍼드"), Peer("MET", "메트라이프")),
    "180640.KS": (
        Peer("DAL", "델타항공", "미국 대형 항공사, 주가는 따로 움직이는 편"),
        Peer("UAL", "유나이티드항공"),
        Peer("AAL", "아메리칸항공"),
    ),
    "383220.KS": (Peer("CALY", "캘러웨이골프", _GOLF), Peer("GOLF", "아쿠쉬네트(타이틀리스트)"), Peer("NKE", "나이키")),
    "007700.KS": (Peer("CALY", "캘러웨이골프", _GOLF), Peer("GOLF", "아쿠쉬네트(타이틀리스트)"), Peer("NKE", "나이키")),
}

# 뉴스 제목에서 우선 고를 영어 키워드 (Yahoo 뉴스가 영어라서)
NEWS_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "005930.KS": ("samsung",),
    "000660.KS": ("sk hynix", "hynix"),
    "005380.KS": ("hyundai",),
    "029460.KS": ("kc co",),
}

ADVICE_EMOJI = {
    "매수": "🟢", "추가 매수": "🟢", "추가매수": "🟢",
    "보유": "🔵", "관망": "⚪",
    "비중 축소": "🟠", "비중축소": "🟠",
    "매도": "🔴",
}

WEEKDAY_KO = "월화수목금토일"


# ---------------------------------------------------------------------------
# 데이터 받기 (테스트에서 바꿔 끼울 수 있게 함수 하나로 모음)
# ---------------------------------------------------------------------------

def _yf_history(symbol: str, period: str = "1y"):
    import yfinance as yf

    hist = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
    if hist is None or hist.empty:
        return None
    from data_provider.kr_index_fill import fill_missing_kr_index_rows

    return fill_missing_kr_index_rows(hist, symbol).dropna(subset=["Close"])


def _yf_news(symbol: str) -> List[Dict[str, Any]]:
    import yfinance as yf

    return list(yf.Ticker(symbol).news or [])


HistoryFetcher = Callable[[str], Any]
NewsFetcher = Callable[[str], List[Dict[str, Any]]]


# ---------------------------------------------------------------------------
# 계산 (받아 온 값만으로)
# ---------------------------------------------------------------------------

def _last_change_pct(hist) -> Tuple[Optional[float], Optional[date]]:
    if hist is None or len(hist) < 2:
        return None, None
    last = float(hist["Close"].iloc[-1])
    prev = float(hist["Close"].iloc[-2])
    if prev == 0:
        return None, None
    return (last / prev - 1.0) * 100.0, hist.index[-1].date()


def _above_ma(hist, window: int) -> Optional[bool]:
    if hist is None or len(hist) < window:
        return None
    closes = hist["Close"]
    return float(closes.iloc[-1]) > float(closes.iloc[-window:].mean())


def _fmt_pct(value: Optional[float]) -> str:
    if value is None:
        return NA
    return f"{value:+.2f}%"


def _fmt_won(value: Optional[float]) -> str:
    if value is None:
        return NA
    return f"{value:,.0f}원"


def _mark(flag: Optional[bool]) -> str:
    if flag is None:
        return NA
    return "✓" if flag else "✗"


def _safe(fetch: Callable[[], Any], what: str):
    try:
        return fetch()
    except Exception as exc:  # 네트워크/데이터 오류는 "확인 못 함"으로 처리
        logger.warning("[아침 브리핑] %s 받기 실패: %s", what, exc)
        return None


def _load_peers() -> Dict[str, Tuple[Peer, ...]]:
    custom: Dict[str, Tuple[Peer, ...]] = {}
    raw = os.getenv("MORNING_BRIEF_PEERS", "").strip()
    for item in filter(None, (part.strip() for part in raw.split(";"))):
        try:
            code, rest = item.split("=", 1)
            symbol, name, reason = (rest.split("|") + ["", ""])[:3]
            peer = Peer(symbol.strip(), name.strip() or symbol.strip(), reason.strip())
            key = code.strip().upper()
            custom[key] = custom.get(key, ()) + (peer,)
        except ValueError:
            logger.warning("[아침 브리핑] MORNING_BRIEF_PEERS 항목 형식이 잘못됨: %s", item)
    return {**DEFAULT_PEERS, **custom}


def _peer_line(peers: Sequence[Peer], change_pct: Callable[[str], Optional[float]]) -> str:
    """짝꿍 등락률 한 줄. 둘 이상 받았으면 평균도 적는다."""
    if not peers:
        return f"　짝꿍: {NA} (짝꿍이 정해지지 않은 종목)"
    changes = [(peer, change_pct(peer.symbol)) for peer in peers]
    known = [pct for _, pct in changes if pct is not None]
    average = f" 평균 {_fmt_pct(sum(known) / len(known))}" if len(known) >= 2 else ""
    each = " · ".join(f"{peer.name} {_fmt_pct(pct)}" for peer, pct in changes)
    reason = next((peer.reason for peer in peers if peer.reason), "")
    return f"　짝꿍{average}: {each}" + (f" ({reason})" if reason else "")


_NUMBER_RE = re.compile(r"\d")
_MA_TOKEN_RE = re.compile(r"MA\d+", re.IGNORECASE)


def _conclusion_sentence(result) -> Optional[str]:
    """AI 한 줄 결론. 숫자(가격 등)가 들어 있으면 검증할 수 없으니 빼고 쓴다."""
    dashboard = getattr(result, "dashboard", None) or {}
    core = dashboard.get("core_conclusion") or {}
    sentence = (core.get("one_sentence") or getattr(result, "analysis_summary", "") or "").strip()
    if not sentence:
        return None
    if _NUMBER_RE.search(_MA_TOKEN_RE.sub("", sentence)):
        return None
    sentence = sentence.splitlines()[0]
    return sentence if len(sentence) <= 60 else sentence[:59] + "…"


def _link_text(text: str) -> str:
    """링크 글자에 [ ] 가 있으면 [글자](<주소>) 형식이 깨지므로 ( ) 로 바꾼다. 예: '[매플 특강]'."""
    return text.replace("[", "(").replace("]", ")")


def _pick_news(code: str, items: Sequence[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    parsed: List[Tuple[str, str]] = []
    for item in items:
        content = item.get("content", item) if isinstance(item, dict) else {}
        title = (content.get("title") or "").strip()
        url = None
        for key in ("canonicalUrl", "clickThroughUrl"):
            value = content.get(key)
            if isinstance(value, dict) and value.get("url"):
                url = value["url"]
                break
        url = url or content.get("link")
        if title and url:
            parsed.append((title, url))
    if not parsed:
        return None
    keywords = NEWS_KEYWORDS.get(code.upper(), ())
    for title, url in parsed:
        if any(k in title.lower() for k in keywords):
            return title, url
    return parsed[0]


# ---------------------------------------------------------------------------
# 시장 전체 칸 (시장 전체 리뷰를 짧게)
# ---------------------------------------------------------------------------
# (브리핑에 적을 이름, 리뷰의 소제목에서 찾을 말, 최대 글자 수)
_MARKET_PARTS = (
    ("", ("시장 요약", "시황 요약"), 260),
    ("🔮 전망", ("전망",), 220),
    ("🎯 대응", ("대응", "전략"), 160),
    ("⚠️ 위험", ("리스크", "위험"), 200),
)
# 뉴스 검색 키가 없으면 리뷰가 '주요 뉴스가 없다'고 쓰는데, 실제로는 못 찾아본 것이라 싣지 않는다.
_NO_NEWS_RE = re.compile(r"(뉴스|촉매|모멘텀|재료).{0,25}(부재|없)")


def build_market_section(report: Optional[str]) -> List[str]:
    """시장 전체 리뷰(긴 글)에서 요약·전망·대응·위험만 뽑는다. AI 호출 없음. 뽑을 것이 없으면 빈 목록."""
    sections = re.findall(r"^#{2,4}\s+(.+?)\s*\n(.*?)(?=^#{1,4}\s|\Z)", report or "", flags=re.M | re.S)
    lines: List[str] = []
    used = set()
    for label, words, limit in _MARKET_PARTS:
        for i, (title, body) in enumerate(sections):
            if i in used or not body.strip() or not any(w in title for w in words):
                continue
            used.add(i)
            text = ""
            for raw in re.split(r"\n+|(?<=[.!?])\s+", body):
                sentence = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", raw).replace("**", "").strip()
                # 리뷰는 만든 날짜를 적는데 아침에는 전 거래일 종가이므로 날짜를 뺀다(기준일은 머리말에 있음)
                sentence = re.sub(r"\d{4}년\s*\d{1,2}월\s*\d{1,2}일(?:\s*기준)?\s*", "", sentence)
                if not sentence or sentence.startswith(("|", ">", "---")) or _NO_NEWS_RE.search(sentence):
                    continue
                if text and len(text) + len(sentence) > limit:
                    break
                sep = " " if not text or text.endswith((".", "!", "?")) else " / "
                text = (text + sep + sentence).strip()
            if text:
                text = _link_text(text if len(text) <= limit + 80 else text[: limit + 79] + "…")
                lines.append(f"　{label}: {text}" if label else f"　{text}")
            break
    return ["", "**🌏 시장 전체**", *lines] if lines else []


# ---------------------------------------------------------------------------
# 메시지 만들기
# ---------------------------------------------------------------------------

def build_morning_brief(
    results: Sequence[Any],
    *,
    now: Optional[datetime] = None,
    history_fetcher: HistoryFetcher = _yf_history,
    news_fetcher: NewsFetcher = _yf_news,
    include_kim: Optional[bool] = None,
    kim_section_builder: Optional[Callable[[], List[str]]] = None,
    market_report: Optional[str] = None,
    include_ideas: Optional[bool] = None,
    idea_section_builder: Optional[Callable[[], List[str]]] = None,
    include_memory: Optional[bool] = None,
    memory_section_builder: Optional[Callable[[], List[str]]] = None,
) -> str:
    if include_kim is None:
        # 테스트처럼 데이터 함수를 바꿔 끼운 경우에는 인터넷이 필요한 김용범호 섹션을 끔
        include_kim = kim_section_enabled() and history_fetcher is _yf_history
    kim_section_builder = kim_section_builder or build_kim_section
    from src import idea_tracker, memory_prices

    if include_ideas is None:
        include_ideas = idea_tracker.ideas_enabled() and history_fetcher is _yf_history
    idea_section_builder = idea_section_builder or idea_tracker.build_brief_lines
    if include_memory is None:
        include_memory = memory_prices.enabled() and history_fetcher is _yf_history
    memory_section_builder = memory_section_builder or memory_prices.build_brief_lines
    now = now or datetime.now(KST)
    cache: Dict[str, Any] = {}

    def hist(symbol: str):
        if symbol not in cache:
            cache[symbol] = _safe(lambda: history_fetcher(symbol), f"{symbol} 시세")
        return cache[symbol]

    lines: List[str] = []

    # 머리말: 기준일은 코스피 마지막 거래일(실제 받은 값)
    kospi = hist("^KS11")
    base_day = kospi.index[-1].date() if kospi is not None and len(kospi) else None
    base_text = f"{base_day.month}/{base_day.day} 종가 기준" if base_day else f"기준일 {NA}"
    lines.append(
        f"🌅 [**아침 브리핑**] {now.month}/{now.day}({WEEKDAY_KO[now.weekday()]}) · {base_text}"
    )

    # 1) 오늘 자세
    posture = []
    for label, symbol in POSTURE_INDICES:
        h = hist(symbol)
        posture.append(f"{label} 단기{_mark(_above_ma(h, SHORT_MA))} 스윙{_mark(_above_ma(h, SWING_MA))}")
    lines.append("**오늘 자세** " + " | ".join(posture))

    # 2) 지난밤 미국
    us_parts = []
    us_day: Optional[date] = None
    for label, symbol in US_INDICES:
        pct, day = _last_change_pct(hist(symbol))
        us_day = us_day or day
        us_parts.append(f"{label} {_fmt_pct(pct)}")
    us_day_text = f"({us_day.month}/{us_day.day})" if us_day else ""
    lines.append(f"**지난밤 미국**{us_day_text} " + " · ".join(us_parts))

    memory_at = len(lines)  # 메모리 계약가가 들어갈 자리

    # 시장 전체 리뷰를 켠 경우에만 (MARKET_REVIEW_ENABLED)
    lines.extend(build_market_section(market_report))
    ideas_at = len(lines)  # 아이디어 판정이 들어갈 자리

    # 3) 내 종목
    peers = _load_peers()
    for result in results:
        code = str(getattr(result, "code", "") or "").upper()
        name = getattr(result, "name", "") or code
        advice = (getattr(result, "operation_advice", "") or "").strip() or NA
        emoji = ADVICE_EMOJI.get(advice, "⚪")
        sentence = _conclusion_sentence(result)
        trend = (getattr(result, "trend_prediction", "") or "").strip()
        tail = sentence or trend
        lines.append("")
        lines.append(f"{emoji} **{name}** {advice}" + (f" · {tail}" if tail else ""))

        h = hist(code) if code else None
        ma20 = high20 = None
        if h is not None and len(h) >= PRICE_WINDOW:
            ma20 = float(h["Close"].iloc[-PRICE_WINDOW:].mean())
            high20 = float(h["High"].iloc[-PRICE_WINDOW:].max())
        lines.append(f"　볼 가격: 20일 평균 {_fmt_won(ma20)} · 20일 최고 {_fmt_won(high20)}")

        lines.append(_peer_line(peers.get(code, ()), lambda symbol: _last_change_pct(hist(symbol))[0]))

        news = _safe(lambda: news_fetcher(code), f"{code} 뉴스") if code else None
        picked = _pick_news(code, news or [])
        if picked:
            title, url = picked
            title = _link_text(title if len(title) <= 70 else title[:69] + "…")
            lines.append(f"　📰 [{title}](<{url}>)")
        else:
            lines.append(f"　📰 근거 뉴스 {NA}")

    # 아이디어 판정은 정해진 날에만 나온다. 막히더라도 종목 칸에 영향이 없게 맨 나중에 만들어 끼운다
    if include_ideas:
        lines[ideas_at:ideas_at] = _safe(idea_section_builder, "아이디어 판정") or []
    if include_memory:  # 앞쪽 자리라서 아이디어 칸보다 나중에 끼워야 자리가 밀리지 않는다
        lines[memory_at:memory_at] = _safe(memory_section_builder, "메모리 계약가") or []

    if include_kim:
        lines.extend(kim_section_builder())

    lines.append("")
    lines.append(
        f"-# 규칙: 지수가 {SHORT_MA}일 평균 가격 위면 단기✓, {SWING_MA}일 평균 가격 위면 스윙✓, 아래면 ✗ · 자세한 분석은 보고서 파일"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 김용범호 · 자본시장 대전환 (news_alert 봇의 수집·요약 기능을 그대로 씀)
# ---------------------------------------------------------------------------

KIM_MAX_TOPICS = 3
KIM_LOOKBACK_HOURS = 36


def _digest_lines(headline: str, d: Dict[str, Any]) -> List[str]:
    lines = ["", f"▶ **{headline}**"]
    if d.get("summary"):
        lines.append(f"　{d['summary']}")
    for point in (d.get("points") or [])[:3]:
        lines.append(f"　• {point}")
    if d.get("impact"):
        lines.append(f"　📈 {d['impact']}")
    for a in (d.get("articles") or [])[:2]:
        url = a.get("url") or ""
        if url.startswith("http") and "news.google.com" not in url:
            title = _link_text(a["title"] if len(a["title"]) <= 60 else a["title"][:59] + "…")
            lines.append(f"　📰 [{a['source']}] [{title}](<{url}>)")
    return lines


def _saved_digests(nb, track_key: str, lookback_hours: int) -> Optional[List[Dict[str, Any]]]:
    """뉴스 봇이 이미 만들어 둔 요약을 가져온다.

    뉴스 봇이 12시간 안에 돈 기록이 없으면 None (그 요약은 믿을 수 없으니 직접 만든다).
    12시간인 까닭: 밤 쉬는 시간(23~6시) 동안은 뉴스 봇이 돌지 않기 때문.
    """
    import time as _time

    if not nb.DB_PATH.exists():
        return None
    store = nb.Store(nb.DB_PATH)
    last = store.get_meta("last_track_ts")
    if not last or _time.time() - float(last) > 12 * 3600:
        return None
    return store.recent_digests(track_key, lookback_hours)


def build_track_section(
    track_key: str = "kim",
    max_topics: int = KIM_MAX_TOPICS,
    lookback_hours: int = KIM_LOOKBACK_HOURS,
) -> List[str]:
    """특별 추적 주제(김용범호, 미리캐피탈 등) 칸.

    1) 30분마다 도는 뉴스 봇이 최근 만들어 둔 요약이 있으면 그것을 쓴다 (AI 호출 0번).
    2) 뉴스 봇 기록이 없으면(예: 뉴스 봇을 안 돌리는 곳) 기사를 모아 AI 한 번 호출로 묶기+요약한다.
    본문을 못 읽은 주제는 요약 없이 제목과 링크만 적는다(추측 요약 금지).
    """
    from datetime import timedelta, timezone

    try:
        from news_alert import bot as nb

        track = next(t for t in nb.active_tracks() + nb.TRACKS if t.key == track_key)
    except Exception as exc:  # 뉴스 봇 모듈을 못 불러오면 칸 자체를 '확인 못 함'으로
        logger.warning("[아침 브리핑] 추적 주제 %s 불러오기 실패: %s", track_key, exc)
        return ["", f"**{track_key}**", f"　{NA}"]

    lines = ["", f"**{track.label}**"]
    try:
        saved = _saved_digests(nb, track.key, lookback_hours)
        if saved is not None:
            logger.info("[아침 브리핑] %s: 뉴스 봇이 만든 요약 %d건 재사용 (AI 호출 없음)", track.label, len(saved))
            if not saved:
                lines.append(f"　최근 {lookback_hours}시간 새 소식 없음")
            for d in saved[:max_topics]:
                lines += _digest_lines(d["headline"], d)
            return lines

        cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
        items = nb.dedupe(nb.collect(list(track.feeds)))
        items = [
            it for it in items
            if track.keywords.search(it.title + " " + it.summary)
            and (it.published is None or it.published >= cutoff)
        ][: nb.MAX_TRACK_ITEMS]
        if not items:
            lines.append(f"　최근 {lookback_hours}시간 새 소식 없음")
            return lines
        for i, it in enumerate(items, 1):
            it.id = i
        model = os.getenv("MORNING_BRIEF_KIM_MODEL") or (
            f"gemini/{os.getenv('GEMINI_MODEL')}" if os.getenv("GEMINI_MODEL") else None
        )
        clusters = nb.analyze_track(track, items, [], model=model)
        for c in clusters[:max_topics]:
            lines += _digest_lines(c["headline"], c)
        if not clusters:
            lines.append("　관련 소식 없음 (무관한 기사만 검색됨)")
    except Exception as exc:  # 수집·요약 실패해도 브리핑 전체는 보냄
        logger.warning("[아침 브리핑] %s 소식 만들기 실패: %s", track.label, exc)
        lines.append(f"　{NA} (뉴스 수집·요약 실패)")
    return lines


NEWS_MAX_ITEMS = 10


def build_news_section() -> List[str]:
    """밤사이 관심종목 소식·주요기사 칸: 뉴스 봇이 골라 두고 아직 안 보낸 기사를 담는다. AI 호출 없음."""
    try:
        from news_alert import bot as nb

        if not nb.DB_PATH.exists():
            return []
        store = nb.Store(nb.DB_PATH)
        watch, rows = (
            sorted(store.outbox(track), key=lambda d: -d.get("importance", 0))[:NEWS_MAX_ITEMS]
            for track in ("watch", "general")
        )
    except Exception as exc:
        logger.warning("[아침 브리핑] 주요기사 불러오기 실패: %s", exc)
        return []
    lines: List[str] = []
    if watch:
        lines += ["", "**🗂 밤사이 관심종목 소식**"]
        lines += [f"　• {d['stock']} [{d['source']}] [{_link_text(d['title'])}](<{d['url']}>)" for d in watch]
    if rows:
        lines += ["", "**📰 밤사이 주요기사**"]
        for d in rows:
            mark = f"{nb.IMPORTANT_MARK} " if d.get("industry") else ""
            lines.append(f"　• {mark}[{d['source']}] [{_link_text(d['title'])}](<{d['url']}>)")
            if nb.why_line(d):
                lines.append(f"　　→ {_link_text(nb.why_line(d))}")
    return lines


def mark_news_delivered(sent_text: str) -> None:
    """브리핑에 실제로 담겨 나간 소식을 보낼 소식함에서 지운다(낮 알림이 또 보내지 않게)."""
    try:
        from news_alert import bot as nb

        if not nb.DB_PATH.exists():
            return
        store = nb.Store(nb.DB_PATH)
        store.clear_outbox([
            d["id"] for d in store.outbox()
            if (d.get("url") or d["headline"]) in sent_text
        ])
        store.set_meta("last_brief_ts", str(datetime.now().timestamp()))  # 낮 모음은 지금부터 몇 시간 뒤에
    except Exception as exc:  # 지우기에 실패해도 브리핑 발송 결과에는 영향 없음
        logger.warning("[아침 브리핑] 보낸 소식 기록 실패: %s", exc)


def build_kim_section(max_topics: int = KIM_MAX_TOPICS, lookback_hours: int = KIM_LOOKBACK_HOURS) -> List[str]:
    """주요관심사(NEWS_INTERESTS) 칸들 + 밤사이 관심종목 소식·주요기사 칸."""
    try:
        from news_alert import bot as nb

        keys = [t.key for t in nb.active_tracks()]
    except Exception as exc:  # 뉴스 봇을 못 불러와도 브리핑 전체는 보냄
        logger.warning("[아침 브리핑] 주요관심사 불러오기 실패: %s", exc)
        keys = ["kim", "miri", "brookfield", "palliser"]
    if os.getenv("MORNING_BRIEF_MIRI", "true").strip().lower() in {"0", "false", "no", "off"}:
        keys = [k for k in keys if k != "miri"]
    lines: List[str] = []
    for key in keys:
        lines += build_track_section(key, max_topics, lookback_hours)
    return lines + build_news_section()


def kim_section_enabled() -> bool:
    return os.getenv("MORNING_BRIEF_KIM", "true").strip().lower() not in {"0", "false", "no", "off"}


_DISCORD_LINK_RE = re.compile(r"\[([^\]]+)\]\(<([^>]+)>\)")


def to_telegram_text(brief: str) -> str:
    """디스코드용 브리핑을 텔레그램용으로 바꾼다.

    링크를 글자 뒤에 숨기면 텔레그램이 'Open this link?' 확인창을 띄우므로
    제목 다음 줄에 실제 주소를 그대로 적는다. 디스코드 전용 '-# ' 작은 글씨 표시는 뺀다.
    """
    out = []
    for line in brief.splitlines():
        if line.startswith("-# "):
            line = line[3:]
        m = _DISCORD_LINK_RE.search(line)
        if m:
            indent = re.match(r"^[\s　]*", line).group(0)
            out.append(_DISCORD_LINK_RE.sub(lambda x: x.group(1), line))
            out.append(f"{indent}{m.group(2)}")
            continue
        out.append(line)
    # 주소에 '_'가 들어 있으면 텔레그램 서식(Markdown) 해석이 실패해 일반 텍스트로 다시 보내지는데,
    # 그때 '**굵게**' 별표가 그대로 보이므로 텔레그램용에서는 굵게 표시를 뺀다.
    return "\n".join(out).replace("**", "")


def telegram_enabled() -> bool:
    return os.getenv("TELEGRAM_MORNING_BRIEF", "true").strip().lower() not in {"0", "false", "no", "off"}


def is_enabled() -> bool:
    return os.getenv("DISCORD_MORNING_BRIEF", "true").strip().lower() not in {"0", "false", "no", "off"}
