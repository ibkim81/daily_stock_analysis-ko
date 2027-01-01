# -*- coding: utf-8 -*-
"""
아이디어 추적: 밖에서 본 시장 아이디어가 아직 맞는지 같은 규칙으로 확인한다.

- 토요일 아침 주간 점검: 전체를 따로 한 통 보낸다 (`python -m src.idea_tracker`, .github/workflows/idea-weekly.yml).
- 평일 아침 브리핑: 맞음·틀림이 정해진 날에만 한 줄 넣는다 (build_brief_lines).

맞음/틀림 기준은 등록할 때 정해 두고 나중에 옮기지 않는다. AI 는 쓰지 않는다.
받지 못한 값은 "확인 못 함"으로 적고, 하나가 실패해도 나머지는 그대로 보여 준다.

새 아이디어 더하기: (판정, 판정 뒤에 붙일 말, 설명 줄들)을 돌려주는 check 함수를 쓰고 IDEAS 에 한 줄 더한다.
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

logger = logging.getLogger(__name__)

NA = "확인 못 함"
KST = timezone(timedelta(hours=9))
YEAR = 252  # 1년 거래일 수
WEEK = pd.Timedelta(days=7)
PE_SECONDS = 90  # 예상 PER 은 보통 15초 걸린다. Yahoo 가 느린 날 브리핑이 늦어지지 않게 여기서 끊는다

WATCHING, HOLDING, OVER, RIGHT, WRONG = "지켜보는 중", "유지", "끝남", "맞음", "틀림"
MARKS = {WATCHING: "🟡", HOLDING: "🟢", OVER: "⚪", RIGHT: "✅", WRONG: "❌"}

# 2026-12-22 에 등록한 세 아이디어의 기준. 첫 글이 12/18 종가(S&P500 7,301)를 인용해 셋 다 그날부터 잰다.
START = pd.Timestamp("2026-12-18")
SPX_HIGH = 7818.93  # 2026-10-06 종가(전고점). 넘으면 '조정은 소음'·'반등'이 맞은 것
SPX_LOW = 6893.46  # 2026-12-15 종가(이번 조정의 저점). 밑돌면 틀린 것
SPX_RULE = f"전고점 {SPX_HIGH:,.0f} 넘으면 맞음, 저점 {SPX_LOW:,.0f} 깨지면 틀림"

# 2027-01-01 에 등록한 '미중 갈등 재개 → 희토류주' 기준. 등록 전 마지막 종가(12/30)부터 잰다.
RARE_START = pd.Timestamp("2026-12-30")
RARE_END = pd.Timestamp("2027-07-10")  # 미중 무역휴전 만료일. 이때까지 안 정해지면 끝남
RARE_TITLE = "미중 갈등 재개, 희토류주에 기회"
RARE_GAP = 15.0  # 여섯 종목 평균 수익률 빼기 코스피 수익률(%p)
RARE_EARTH = {
    "010130.KS": "고려아연", "229640.KS": "LS에코에너지", "127120.KQ": "제이에스링크",
    "047400.KS": "유니온머티리얼", "000910.KS": "유니온", "047050.KS": "포스코인터내셔널",
}
TRADE_WAR_SECTORS = (("반도체", ("005930.KS", "000660.KS")), ("자동차", ("005380.KS", "000270.KS")))


# ---------------------------------------------------------------------------
# 값 받아 오기 (테스트에서는 이 클래스를 가짜로 바꿔 끼움)
# ---------------------------------------------------------------------------

class Sources:
    """시세·금리·예상 PER 을 받아 오는 곳. 같은 시세는 한 번만 받는다."""

    def __init__(self, now: Optional[datetime] = None) -> None:
        self.now = now or datetime.now(KST)
        self._cache: Dict[str, pd.Series] = {}

    def close(self, symbol: str) -> pd.Series:
        """배당을 다시 넣은 것으로 친 종가 5년치. (배당을 빼면 대출 ETF 는 신고가가 나올 수 없음)"""
        if symbol not in self._cache:
            from src.morning_brief import _yf_history

            hist = _yf_history(symbol, "5y")
            if hist is None or hist.empty:
                raise ValueError(f"{symbol} 시세 없음")
            now = self.now.astimezone(hist.index.tz)
            if hist.index[-1].date() == now.date() and now.hour < 16:
                hist = hist.iloc[:-1]  # 미국 장중에 돌리면 오늘 값은 아직 종가가 아님
            series = hist["Adj Close" if "Adj Close" in hist.columns else "Close"].dropna()
            series.index = pd.DatetimeIndex([pd.Timestamp(t.date()) for t in series.index])
            self._cache[symbol] = series
        return self._cache[symbol]

    def high_yield_spread(self) -> pd.Series:
        """미국 하이일드 회사채와 국채의 금리 차이(%p, ICE BofA). 하루이틀 늦게 올라온다."""
        r = requests.get(
            "https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": "BAMLH0A0HYM2"}, timeout=40
        )
        r.raise_for_status()
        table = pd.read_csv(io.StringIO(r.text), index_col=0, parse_dates=True)
        return pd.to_numeric(table.iloc[:, 0], errors="coerce").dropna()

    def korea_spread(self) -> Tuple[float, float]:
        """국내 회사채(3년 AA-)와 국고채(3년)의 금리 차이: (최근 값, 석 달 전 대비 변화) %p."""
        today = self.now.astimezone(KST).date()
        recent = _ecos_spread(today)
        before = _ecos_spread(today - timedelta(days=91))
        return float(recent.iloc[-1]), float(recent.mean() - before.mean())

    def forward_pe(self) -> Tuple[float, float]:
        """S&P500 성장·가치 지수의 앞으로 12개월 예상 PER: (성장, 가치)."""
        today = self.now.astimezone(KST).date()
        weights = {etf: _etf_weights(etf) for etf in ("spyg", "spyv")}
        symbols = sorted(set(weights["spyg"].index) | set(weights["spyv"].index))
        until = time.monotonic() + PE_SECONDS

        def fetch(symbol: str) -> Optional[float]:
            return _earnings_yield(symbol, today) if time.monotonic() < until else None

        with ThreadPoolExecutor(max_workers=6) as pool:
            yields = dict(zip(symbols, pool.map(fetch, symbols)))
        return tuple(_index_pe(weights[etf], yields) for etf in ("spyg", "spyv"))


def _ecos_spread(end: date) -> pd.Series:
    """한국은행 ECOS. 공개 시험용 키(sample)는 한 번에 10줄까지라 2주(평일 10일)씩 받는다."""
    def rate(item: str) -> pd.Series:
        span = f"{end - timedelta(days=13):%Y%m%d}/{end:%Y%m%d}"
        r = requests.get(
            f"https://ecos.bok.or.kr/api/StatisticSearch/sample/json/kr/1/10/817Y002/D/{span}/{item}", timeout=20
        )
        r.raise_for_status()
        rows = r.json()["StatisticSearch"]["row"]
        return pd.Series({row["TIME"]: float(row["DATA_VALUE"]) for row in rows}).sort_index()

    spread = (rate("010300000") - rate("010200000")).dropna()  # 회사채 3년 AA- 빼기 국고채 3년
    if spread.empty:
        raise ValueError("국내 금리 자료 없음")
    return spread


def _etf_weights(etf: str) -> pd.Series:
    """SPYG(S&P500 성장)·SPYV(S&P500 가치) ETF 의 종목별 비중. 운용사가 매일 공개하는 파일."""
    r = requests.get(
        "https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/"
        f"holdings-daily-us-en-{etf}.xlsx",
        headers={"User-Agent": "Mozilla/5.0"}, timeout=30,
    )
    r.raise_for_status()
    raw = pd.read_excel(io.BytesIO(r.content), header=None)
    top = next(i for i, row in raw.iterrows() if "Ticker" in row.values)
    table = raw.iloc[top + 1:].set_axis(raw.iloc[top], axis=1)
    symbols = table["Ticker"].astype(str).str.strip().str.replace(".", "-", regex=False)
    weights = pd.to_numeric(table["Weight"], errors="coerce")
    keep = symbols.str.fullmatch(r"[A-Z]+(?:-[A-Z])?") & weights.gt(0)  # 현금·선물 줄은 뺌
    return weights[keep].groupby(symbols[keep]).sum()


def _earnings_yield(symbol: str, today: date) -> Optional[float]:
    """앞으로 12개월 예상 EPS ÷ 주가. 못 받으면 None."""
    from yfinance.data import YfData

    try:
        data = YfData().get(
            f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}",
            params={"modules": "earningsTrend,price"}, timeout=10,
        ).json()["quoteSummary"]["result"][0]
        years = {t["period"]: t for t in data["earningsTrend"]["trend"]}
        this_year, next_year = (years[p]["earningsEstimate"]["avg"]["raw"] for p in ("0y", "+1y"))
        eps = _next_12_months_eps(this_year, next_year, date.fromisoformat(years["0y"]["endDate"]), today)
        return eps / data["price"]["regularMarketPrice"]["raw"]
    except Exception as exc:  # 종목 하나를 못 받은 것은 비중 계산에서 빼면 됨
        logger.debug("[아이디어 추적] %s 예상 EPS 받기 실패: %s", symbol, exc)
        return None


def _next_12_months_eps(this_year: float, next_year: float, year_end: date, today: date) -> float:
    """올해·내년 회계연도 예상 EPS 를 앞으로 12개월치로 섞는다.

    회계연도가 끝났는데 Yahoo 가 아직 다음 해로 넘기지 않았으면(year_end 가 지남) 내년 값만 쓴다.
    그래서 해가 바뀌거나 실적이 나온 날에도 값이 튀지 않는다.
    """
    left = min(max((year_end - today).days / 365, 0.0), 1.0)
    return left * this_year + (1 - left) * next_year


def _index_pe(weights: pd.Series, yields: Dict[str, Optional[float]]) -> float:
    known = pd.Series({s: yields.get(s) for s in weights.index}, dtype=float).dropna()
    covered = weights.reindex(known.index)
    if covered.sum() < 0.9 * weights.sum():
        raise ValueError(f"예상 EPS 를 받은 비중이 {covered.sum():.0f}% 뿐")
    return float(covered.sum() / (covered * known).sum())


# ---------------------------------------------------------------------------
# 계산
# ---------------------------------------------------------------------------

def _from_high(series: pd.Series) -> float:
    """최근 1년 고점 대비 %."""
    last_year = series.iloc[-YEAR:]
    return float(last_year.iloc[-1] / last_year.max() - 1) * 100


def _from_low(series: pd.Series) -> float:
    """최근 1년 저점과의 차이."""
    last_year = series.iloc[-YEAR:]
    return float(last_year.iloc[-1] - last_year.min())


def _since_start(series: pd.Series) -> float:
    return float(series.iloc[-1] / series.loc[:START].iloc[-1] - 1) * 100


def _week_ago(series: pd.Series) -> pd.Series:
    """한 주 전 그날까지의 값만 남긴다 (휴장일이면 그 앞 거래일까지)."""
    return series.loc[: series.index[-1] - WEEK]


def _week_change(series: pd.Series) -> float:
    return float(series.iloc[-1] / _week_ago(series).iloc[-1] - 1) * 100


def cta_estimate(close: pd.Series) -> pd.Series:
    """가격만으로 어림한 추세추종 펀드(CTA) 포지션.

    은행의 실제 자료는 유료라서, 20·60·120·250일 추세의 세기를 평균해 만든다.
    2023-12~2026-12 'US CTA Positioning' 차트를 읽은 값과 상관 0.96, 평균 오차 6 이 되도록 눈금을 맞췄다.
    """
    log = np.log(close)
    daily = log.diff().rolling(60).std()
    trend = sum(np.tanh((log - log.shift(d)) / (daily * np.sqrt(d))) for d in (20, 60, 120, 250)) / 4
    return (trend.ewm(span=10).mean() * 80.7 - 1.0).dropna()


def _spx_verdict(close: pd.Series) -> Tuple[str, str]:
    """전고점 회복과 저점 이탈 중 먼저 일어난 쪽으로 판정한다. 한 번 정해지면 바뀌지 않는다."""
    for day, value in close.loc[close.index > START].items():
        if value > SPX_HIGH:
            return RIGHT, f" ({day.month}/{day.day} 전고점 회복)"
        if value < SPX_LOW:
            return WRONG, f" ({day.month}/{day.day} 저점 이탈)"
    return WATCHING, ""


def _basket_return(src: Sources, symbols: Tuple[str, ...]) -> pd.Series:
    """RARE_START 종가에 같은 금액씩 담았을 때의 수익률(%). 하나라도 못 받으면 오류."""
    table = pd.concat([src.close(s) for s in symbols], axis=1, join="inner").loc[RARE_START:]
    if table.empty or table.index[0] != RARE_START:
        raise ValueError("기준일 종가 없음")
    return (table / table.iloc[0] - 1).mean(axis=1) * 100


def _over_kospi(src: Sources, symbols: Tuple[str, ...]) -> pd.Series:
    """코스피보다 얼마나 더 올랐는지(%p)."""
    return (_basket_return(src, symbols) - _basket_return(src, ("^KS11",))).dropna()


def _rare_verdict(gap: pd.Series) -> Tuple[str, str]:
    """코스피를 15%p 앞서거나 뒤진 것 중 먼저 일어난 쪽으로 판정한다. 한 번 정해지면 바뀌지 않는다."""
    for day, value in gap.loc[:RARE_END].items():
        if value >= RARE_GAP:
            return RIGHT, f" ({day.month}/{day.day} 코스피를 {RARE_GAP:.0f}%p 앞섬)"
        if value <= -RARE_GAP:
            return WRONG, f" ({day.month}/{day.day} 코스피에 {RARE_GAP:.0f}%p 뒤짐)"
    return (OVER, " (휴전 만료일까지 안 정해짐)") if gap.index[-1] >= RARE_END else (WATCHING, "")


def _try(fetch: Callable[[], Any], what: str) -> Any:
    try:
        return fetch()
    except Exception as exc:
        logger.warning("[아이디어 추적] %s 받기 실패: %s", what, exc)
        return None


# ---------------------------------------------------------------------------
# 아이디어별 확인: (판정, 판정 뒤에 붙일 말, 설명 줄들)
# ---------------------------------------------------------------------------

CheckResult = Tuple[str, str, List[str]]


def check_credit(src: Sources) -> CheckResult:
    """'대출 ETF 와 회사채/국채 비율이 신고가이니 주식 조정은 소음'.

    글의 회사채/국채 차트는 회사채에만 이자를 넣은 모양이라 늘 오른다. 여기서는 양쪽에 다 넣고,
    위험을 바로 보여 주는 하이일드 금리차를 더했다. 대출 ETF 는 매달 배당락으로 0.5%쯤 내리는데
    Yahoo 가 배당을 늦게 올리는 날이 있어 고점에서 1% 안이면 조용한 것으로 본다.
    """
    spx = src.close("^GSPC")
    gauges = (  # (이름, 단위, 값, 1년 중 가장 좋던 때와의 거리)
        ("대출 ETF(BKLN)", "%", _try(lambda: src.close("BKLN"), "BKLN"), _from_high),
        ("회사채/국채", "%", _try(lambda: (src.close("LQD") / src.close("IEF")).dropna(), "LQD/IEF"), _from_high),
        ("하이일드 금리차", "%p", _try(src.high_yield_spread, "하이일드 금리차"), _from_low),
    )

    def gaps(cut: Callable[[pd.Series], pd.Series]) -> List[Optional[float]]:
        return [None if s is None else _try(lambda s=s, gap=gap: round(gap(cut(s)), 2), name)
                for name, _, s, gap in gauges]

    def calm(values: List[Optional[float]]) -> str:
        known = [abs(v) <= 1 for v in values if v is not None]
        return f"{sum(known)}/{len(known)}"

    now = gaps(lambda s: s)
    parts = [f"{name} {NA}" if v is None else f"{name} {v:+.2f}{unit} {'✓' if abs(v) <= 1 else '✗'}"
             for (name, unit, _, _), v in zip(gauges, now)]
    verdict, when = _spx_verdict(spx)
    lines = [
        f"S&P500 {spx.iloc[-1]:,.0f} (한 주 {_week_change(spx):+.1f}%) · {SPX_RULE}",
        f"조용한 신용 지표 {calm(now)} · 한 주 전 {calm(gaps(_week_ago))} (1년 중 가장 좋던 때에서 1 안쪽이면 ✓)",
        " · ".join(parts),
    ]
    korea = _try(src.korea_spread, "국내 회사채 금리차")
    if korea is None:
        lines.append(f"코스피: 국내 회사채 금리차 {NA}")
    else:
        now, change = korea
        word = "좁혀지는 중(좋은 쪽)" if change <= -0.03 else "벌어지는 중(나쁜 쪽)" if change >= 0.03 else "제자리"
        lines.append(f"코스피: 국내 회사채 금리차 {now:.2f}%p, 석 달 새 {change:+.2f}%p {word}")
    return verdict, when, lines


def check_style(src: Sources) -> CheckResult:
    """'S&P500 성장주의 12개월 예상 PER 이 가치주보다 낮다(2008년 뒤 처음)'."""
    pe = _try(src.forward_pe, "성장·가치 예상 PER")
    growth, value = (_try(lambda s=s: _since_start(src.close(s)), s) for s in ("SPYG", "SPYV"))
    moved = " · ".join(f"{name} {NA if v is None else f'{v:+.1f}%'}" for name, v in (("성장", growth), ("가치", value)))
    if pe is None:
        return NA, "", [f"예상 PER {NA}", f"글 뒤 수익률: {moved}"]
    return (HOLDING if pe[0] < pe[1] else OVER), "", [
        f"예상 PER 성장 {pe[0]:.1f} · 가치 {pe[1]:.1f} (차이 {pe[0] - pe[1]:+.1f})", f"글 뒤 수익률: {moved}"
    ]


def check_cta(src: Sources) -> CheckResult:
    """'CTA 가 바닥권(-30)까지 팔았으니 되돌림이 온다'."""
    spx = src.close("^GSPC")
    position = cta_estimate(spx)
    verdict, when = _spx_verdict(spx)
    return verdict, when, [
        f"추정 포지션 {position.iloc[-1]:+.0f} (한 주 전 {_week_ago(position).iloc[-1]:+.0f} · 글 -30"
        f" · 3년 평균 {position.iloc[-3 * YEAR:].mean():+.0f})",
        f"글 뒤 S&P500 {_since_start(spx):+.1f}% · {SPX_RULE}",
    ]


def check_rare_earth(src: Sources) -> CheckResult:
    """'2027년 초 반도체·희토류·자동차로 미중 갈등이 다시 시작되고, 희토류주에 기회가 있다'.

    과거 미중 갈등 사건 11번을 보면 유니온·유니온머티리얼은 첫날 뛴 뒤 20거래일 동안 되밀린 때가 더 많았다.
    그래서 하루 급등이 아니라 코스피보다 꾸준히 나은지로 판정한다.
    """
    gap = _over_kospi(src, tuple(RARE_EARTH))
    verdict, when = _rare_verdict(gap)
    before = _week_ago(gap)
    week = f" (한 주 전 {before.iloc[-1]:+.1f}%p)" if len(before) else ""

    def value(fetch: Callable[[], pd.Series], name: str, unit: str) -> str:
        series = _try(fetch, name)
        return f"{name} {NA}" if series is None or series.empty else f"{name} {series.iloc[-1]:+.1f}{unit}"

    return verdict, when, [
        f"희토류 6종목 평균이 코스피보다 {gap.iloc[-1]:+.1f}%p{week}",
        f"12/30 종가부터 {RARE_GAP:.0f}%p 먼저 앞서면 맞음, 먼저 뒤지면 틀림 · 휴전 만료 7/10까지",
        " · ".join(value(lambda s=s: _basket_return(src, (s,)), name, "%") for s, name in RARE_EARTH.items()),
        " · ".join(value(lambda s=symbols: _over_kospi(src, s), name, "%p") for name, symbols in TRADE_WAR_SECTORS)
        + " (코스피 대비)",
        " · ".join(value(lambda s=s: _basket_return(src, (s,)), name, "%")
                   for s, name in (("^KS11", "코스피"), ("^KQ11", "코스닥"))),
    ]


@dataclass(frozen=True)
class Idea:
    title: str
    check: Callable[[Sources], CheckResult]
    spx_rule: bool = False  # S&P500 이 전고점·저점 중 어디를 먼저 넘는지로 맞음·틀림을 정함


IDEAS: Tuple[Idea, ...] = (
    Idea("신용시장이 조용하니 조정은 소음", check_credit, spx_rule=True),
    Idea("성장주가 가치주보다 싸다", check_style),
    Idea("CTA가 팔 만큼 팔았으니 반등", check_cta, spx_rule=True),
    Idea(RARE_TITLE, check_rare_earth),
)


def build_weekly_report(src: Optional[Sources] = None) -> List[str]:
    """토요일 아침 주간 점검. 오류를 밖으로 던지지 않는다."""
    src = src or Sources()

    def dates() -> str:
        spx = src.close("^GSPC")
        last, before = spx.index[-1], _week_ago(spx).index[-1]
        return f" (미국 {last.month}/{last.day} 종가 · 한 주 전 {before.month}/{before.day} 대비)"

    lines = ["**🧭 아이디어 주간 점검**" + (_try(dates, "S&P500") or "")]
    for idea in IDEAS:
        verdict, when, details = _try(lambda: idea.check(src), idea.title) or (NA, "", [])
        lines.append(f"{MARKS.get(verdict, '⚪')} **{idea.title}** · {verdict}{when}")
        lines += [f"　{detail}" for detail in details]
    return lines + ["", "규칙: 맞음·틀림 기준은 등록할 때 정한 값 그대로 · 정해진 날에는 평일 아침 브리핑에도 한 줄"]


def build_brief_lines(src: Optional[Sources] = None) -> List[str]:
    """평일 아침 브리핑용. 지난 거래일에 맞음·틀림이 정해진 아이디어만 적고, 없으면 아무것도 넣지 않는다.

    종가만 받으므로 가볍다. 신용 지표·CTA 같은 지표는 기준선 근처에서 날마다
    오락가락하므로 주간 점검에서만 본다.
    """
    src = src or Sources()
    decided: List[str] = []
    spx_titles = [idea.title for idea in IDEAS if idea.spx_rule]
    for fetch, judge, titles in (
        (lambda: src.close("^GSPC"), _spx_verdict, spx_titles),
        (lambda: _over_kospi(src, tuple(RARE_EARTH)), _rare_verdict, [RARE_TITLE]),
    ):
        series = _try(fetch, titles[0] if titles else "판정")
        if series is None or len(series) < 2:
            continue
        verdict, when = judge(series)
        if verdict in (RIGHT, WRONG) and judge(series.iloc[:-1])[0] == WATCHING:
            decided += [f"{MARKS[verdict]} **{title}** · {verdict}{when}" for title in titles]
    return ["", "**🧭 아이디어 판정**", *decided, "　자세한 내용은 토요일 아이디어 주간 점검"] if decided else []


def ideas_enabled() -> bool:
    """아침 브리핑의 '아이디어 판정' 줄을 넣을지 (MORNING_BRIEF_IDEAS)."""
    return os.getenv("MORNING_BRIEF_IDEAS", "true").strip().lower() not in {"0", "false", "no", "off"}


def main(argv: Optional[List[str]] = None, src: Optional[Sources] = None) -> int:
    """주간 점검을 만들어 텔레그램으로 보낸다. 아침 브리핑과 같은 TELEGRAM_* 설정을 쓴다."""
    parser = argparse.ArgumentParser(description="아이디어 주간 점검을 텔레그램으로 보낸다")
    parser.add_argument("--no-send", action="store_true", help="보내지 않고 화면에만 보여 준다")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        sys.stdout.reconfigure(errors="replace")  # 윈도우 창에서 이모지를 못 찍어도 멈추지 않게
    except (AttributeError, ValueError):
        pass

    from src.morning_brief import to_telegram_text

    text = to_telegram_text("\n".join(build_weekly_report(src)))
    print(text, flush=True)
    if args.no_send:
        return 0

    from src.config import get_config
    from src.notification_sender.telegram_sender import TelegramSender

    if TelegramSender(get_config()).send_to_telegram(text):
        return 0
    logger.error("[아이디어 추적] 텔레그램 발송 실패")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
