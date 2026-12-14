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
