# -*- coding: utf-8 -*-
"""Offline tests for the Discord morning brief (src/morning_brief.py)."""

from datetime import datetime
from types import SimpleNamespace

import pandas as pd

from src.morning_brief import NA, build_morning_brief


def _hist(closes, highs=None):
    index = pd.date_range("2026-01-01", periods=len(closes), freq="B")
    return pd.DataFrame({"Close": closes, "High": highs or closes}, index=index)


def _result(code, name, advice="관망", sentence="", trend="횡보"):
    return SimpleNamespace(
        code=code,
        name=name,
        operation_advice=advice,
        trend_prediction=trend,
        dashboard={"core_conclusion": {"one_sentence": sentence}},
        analysis_summary="",
    )


def test_brief_uses_fetched_values_and_marks_missing_ones():
    rising = _hist([float(i) for i in range(1, 131)])  # last close above every average
    data = {
        "^KS11": rising,
        "^KQ11": _hist([float(i) for i in range(130, 0, -1)]),  # falling: below averages
        "^IXIC": _hist([100.0] * 50 + [101.0]),  # too short for the 120-day average
        "^GSPC": _hist([100.0, 102.0]),
        "MU": _hist([200.0, 190.0]),
        "005930.KS": _hist([100.0] * 19 + [120.0], highs=[110.0] * 19 + [130.0]),
    }

    def fetch_history(symbol):
        if symbol not in data:
            raise RuntimeError("no data")
        return data[symbol]

    def fetch_news(code):
        if code == "005930.KS":
            return [
                {"content": {"title": "Market wrap", "canonicalUrl": {"url": "https://example.com/a"}}},
                {"content": {"title": "Samsung chip news", "canonicalUrl": {"url": "https://example.com/b"}}},
            ]
        return []

    text = build_morning_brief(
        [
            _result("005930.KS", "삼성전자", "비중축소", "MA20 회복 전까지 비중을 줄이세요."),
            _result("005380.KS", "현대차", "관망", "270,000원 아래면 정리하세요."),
        ],
        now=datetime(2026, 12, 13, 7, 0),
        history_fetcher=fetch_history,
        news_fetcher=fetch_news,
    )

    assert "코스피 단기✓ 스윙✓" in text
    assert "코스닥 단기✗ 스윙✗" in text
    assert f"나스닥 단기✓ 스윙{NA}" in text
    assert "S&P500 +2.00%" in text
    assert f"필라델피아 반도체 {NA}" in text
    # 20-day average of 19x100 + 120 = 101; 20-day high = 130
    assert "20일 평균 101원 · 20일 최고 130원" in text
    assert "마이크론 -5.00%" in text
    # Keyword-matching headline is preferred, link wrapped to avoid embeds
    assert "[Samsung chip news](<https://example.com/b>)" in text
    # Unverifiable number in the AI sentence → falls back to the trend word
    assert "⚪ **현대차** 관망 · 횡보" in text
    assert f"짝꿍: GM {NA}" in text
    assert f"근거 뉴스 {NA}" in text
    assert "35일 평균 가격 위면 단기✓" in text.splitlines()[-1]


def test_telegram_text_shows_plain_url_and_drops_small_text_marker():
    from src.morning_brief import _link_text, to_telegram_text

    brief = "\n".join([
        "🏛 **김용범호 · 자본시장 대전환**",
        f"　📰 [매일경제] [{_link_text('“韓증시 좋은 시절” [매플 특강]')}](<https://example.com/a_b>)",
        "-# 규칙: 단기✓",
    ])
    text = to_telegram_text(brief)
    lines = text.splitlines()
    # 숨긴 링크 대신 제목 다음 줄에 주소를 그대로 (텔레그램 'Open this link?' 확인창 방지)
    assert lines[1] == "　📰 [매일경제] “韓증시 좋은 시절” (매플 특강)"
    assert lines[2] == "　https://example.com/a_b"
    assert lines[3] == "규칙: 단기✓"
    assert lines[0] == "🏛 김용범호 · 자본시장 대전환"  # 별표(**) 없음


def test_kim_section_is_off_when_fetchers_are_replaced():
    # 데이터 함수를 바꿔 끼운 테스트에서는 인터넷이 필요한 김용범호 칸을 부르지 않는다
    from src.morning_brief import build_morning_brief

    called = []
    text = build_morning_brief(
        [],
        history_fetcher=lambda s: None,
        news_fetcher=lambda s: [],
        kim_section_builder=lambda: called.append(1) or ["KIM"],
    )
    assert called == [] and "KIM" not in text
    text = build_morning_brief(
        [], history_fetcher=lambda s: None, news_fetcher=lambda s: [],
        include_kim=True, kim_section_builder=lambda: ["KIM"],
    )
    assert "KIM" in text


MARKET_REVIEW = """# 🎯 시황 리뷰

### 1. 시장 요약 📌

2026년 12월 16일 한국 증시는 혼조로 마감했습니다. 주요 뉴스는 부재했습니다.

### 2. 지수 동향 📈

| 지수 | 종가 |

### 4. 향후 전망 🔮

당분간 혼조가 예상됩니다.

### 5. 주요 리스크 요인 ⚠️

- **환율**: 변동성 확대
- **모멘텀 부재**: 주도 뉴스 없음

### 6. 대응 전략 및 플랜 🎯

- **스탠스**: 중립
"""


def test_market_section_is_short_and_drops_unsearched_news_claims():
    from src.morning_brief import build_market_section

    text = "\n".join(build_market_section(MARKET_REVIEW))
    assert "시장 전체" in text and "한국 증시는 혼조로 마감" in text
    assert "전망: 당분간 혼조" in text and "대응: 스탠스: 중립" in text and "위험: 환율: 변동성 확대" in text
    assert "부재" not in text and "2026년" not in text and "| 지수" not in text
    assert build_market_section(None) == [] and build_market_section("제목 없는 글") == []


def test_long_review_is_not_sent_again_only_when_telegram_is_the_only_channel():
    from types import SimpleNamespace as NS

    import main

    def pipe(sent, *channels):
        return NS(market_review_sent_in_brief=sent,
                  notifier=NS(get_available_channels=lambda: [NS(value=c) for c in channels]))

    assert main._market_review_already_in_brief(pipe(True, "telegram"))
    assert not main._market_review_already_in_brief(pipe(False, "telegram"))
    assert not main._market_review_already_in_brief(pipe(True, "telegram", "email"))


def test_several_peers_show_each_change_and_average(monkeypatch):
    from src import morning_brief as mb

    monkeypatch.setenv("MORNING_BRIEF_PEERS", "066570.KS=VRT|버티브|냉각 업체;066570.KS=NVT|엔벤트;066570.KS=JCI|존슨")
    peers = mb._load_peers()
    assert [p.symbol for p in peers["066570.KS"]] == ["VRT", "NVT", "JCI"]  # 기본값을 바꿈
    assert len(peers["005930.KS"]) == 3  # 적지 않은 종목은 기본값
    line = mb._peer_line(peers["066570.KS"], {"VRT": 2.0, "NVT": -1.0, "JCI": None}.get)
    assert "평균 +0.50%" in line and "버티브 +2.00% · 엔벤트 -1.00%" in line
    assert f"존슨 {mb.NA}" in line and "(냉각 업체)" in line
    assert "평균" not in mb._peer_line(peers["066570.KS"][:1], lambda s: 1.0)
    assert mb.NA in mb._peer_line((), lambda s: 1.0)


def test_bracket_title_survives_telegram_markdown():
    """굵은 글씨 안에서는 \\[ 가 그대로 보이므로 대괄호는 굵은 글씨 밖에 있어야 한다."""
    import inspect

    from src import morning_brief as mb
    from src.notification_sender.telegram_sender import TelegramSender

    assert "🌅 [**아침 브리핑**]" in inspect.getsource(mb)
    sender = TelegramSender.__new__(TelegramSender)
    assert sender._convert_to_telegram_markdown("🌅 [**아침 브리핑**] 12/16(수)") == "🌅 \\[*아침 브리핑*] 12/16(수)"


def test_brief_date_is_korean_even_on_a_utc_machine(monkeypatch):
    from datetime import timezone

    from src import morning_brief

    class UtcClock(datetime):
        @classmethod
        def now(cls, tz=None):
            moment = datetime(2026, 12, 18, 23, 40, tzinfo=timezone.utc)  # 한국 시간 12/19(토) 08:40
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(morning_brief, "datetime", UtcClock)
    text = build_morning_brief([], history_fetcher=lambda s: None, news_fetcher=lambda c: [])
    assert "12/19(토)" in text


def _index_with_gap():
    index = pd.DatetimeIndex(["2026-12-16", "2026-12-17", "2026-12-18"], tz="Asia/Seoul")
    return pd.DataFrame({"Open": [1.0, 2.0, 3.0], "High": [1.0, 2.0, float("nan")], "Low": [1.0, 2.0, 3.0],
                         "Close": [5039.69, 5153.66, float("nan")], "Volume": [1.0, 1.0, 1.0]}, index=index)


def test_missing_kospi_close_is_filled_from_naver_for_the_same_day(monkeypatch):
    from unittest.mock import MagicMock

    from data_provider import kr_index_fill
    from data_provider.yfinance_fetcher import YfinanceFetcher

    monkeypatch.setattr(kr_index_fill, "_naver_days", lambda name: {
        "2026-12-18": {"Open": 9.0, "High": 5236.44, "Low": 9.0, "Close": 5150.48}})
    last = kr_index_fill.fill_missing_kr_index_rows(_index_with_gap(), "^KS11").iloc[-1]
    assert last["Close"] == 5150.48 and last["High"] == 5236.44 and last["Open"] == 3.0  # 있던 값은 그대로
    yf = MagicMock()
    yf.Ticker.return_value.history.return_value = _index_with_gap()
    item = YfinanceFetcher()._fetch_yf_ticker_data(yf, "^KS11", "KOSPI", "KS11")
    assert item["current"] == 5150.48 and item["prev_close"] == 5153.66


def test_gap_is_dropped_when_naver_also_fails(monkeypatch):
    from data_provider import kr_index_fill

    def down(name):
        raise RuntimeError("차단")

    monkeypatch.setattr(kr_index_fill, "_naver_days", down)
    assert kr_index_fill.fill_missing_kr_index_rows(_index_with_gap(), "^KS11")["Close"].tolist() == [5039.69, 5153.66]
    assert len(kr_index_fill.fill_missing_kr_index_rows(_index_with_gap(), "^GSPC")) == 3  # 다른 지수는 건드리지 않음


def test_day_yahoo_has_not_posted_yet_is_added_from_naver(monkeypatch):
    from unittest.mock import MagicMock

    from data_provider import kr_index_fill
    from data_provider.yfinance_fetcher import YfinanceFetcher

    monkeypatch.setattr(kr_index_fill, "_naver_days", lambda name: {
        "2026-12-21": {"Open": 5160.0, "High": 5304.89, "Low": 5150.48, "Close": 5290.34},
        "2026-12-18": {"Open": 9.0, "High": 5236.44, "Low": 9.0, "Close": 5150.48}})
    yf = MagicMock()
    yf.Ticker.return_value.history.return_value = _index_with_gap()  # Yahoo 는 12/18 까지만 있음
    item = YfinanceFetcher()._fetch_yf_ticker_data(yf, "^KS11", "KOSPI", "KS11")
    assert item["current"] == 5290.34 and item["prev_close"] == 5150.48
    assert round(item["change_pct"], 2) == 2.72
