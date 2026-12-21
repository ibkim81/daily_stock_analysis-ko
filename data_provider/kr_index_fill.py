# -*- coding: utf-8 -*-
"""Yahoo 가 비워 둔(NaN) 코스피·코스닥 최근 종가를 네이버 증권 값으로 채운다."""

import logging
from typing import Any, Dict, Optional

import pandas as pd
import requests

logger = logging.getLogger(__name__)

NAVER_INDEX = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ"}
_COLUMNS = {"Open": "openPrice", "High": "highPrice", "Low": "lowPrice", "Close": "closePrice"}


def _naver_days(name: str) -> Dict[str, Dict[str, float]]:
    """{날짜: {Open, High, Low, Close}} 최근 10거래일."""
    r = requests.get(
        f"https://m.stock.naver.com/api/index/{name}/price",
        params={"pageSize": 10, "page": 1}, headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
    )
    r.raise_for_status()
    return {
        d["localTradedAt"][:10]: {col: float(d[key].replace(",", "")) for col, key in _COLUMNS.items()}
        for d in r.json()
    }


def fill_missing_kr_index_rows(hist: Optional[Any], symbol: str) -> Optional[Any]:
    """종가가 빈 날은 같은 날짜의 네이버 값으로 채우고, Yahoo 에 아직 없는 최근 거래일은 네이버 값으로 덧붙인다.

    네이버도 안 되면 빈 날을 빼서 NaN 이 새 나가지 않게 한다.
    """
    if hist is None or symbol not in NAVER_INDEX or hist.empty:
        return hist
    hist = hist.copy()
    try:
        days = _naver_days(NAVER_INDEX[symbol])
    except Exception as exc:  # noqa: BLE001 - 보조 출처라 실패해도 계속
        logger.warning("네이버 %s 지수 받기 실패, 빈 날을 빼고 계속: %s", symbol, exc)
        days = {}
    for ts in hist.index[hist["Close"].isna()]:
        for col, value in days.get(ts.strftime("%Y-%m-%d"), {}).items():
            if col in hist.columns and hist[col].isna()[ts]:
                hist.loc[ts, col] = value
    # Yahoo 는 한국 지수의 하루 치를 통째로 늦게 올리는 날이 있음(줄 자체가 없음)
    last_day = hist.index[-1].strftime("%Y-%m-%d")
    for day in sorted(d for d in days if d > last_day):
        ts = pd.Timestamp(day, tz=hist.index.tz)
        for col, value in days[day].items():
            if col in hist.columns:
                hist.loc[ts, col] = value
        if "Volume" in hist.columns:
            hist.loc[ts, "Volume"] = 0  # 네이버 이 화면은 거래량을 주지 않음
    return hist.dropna(subset=["Close"])
