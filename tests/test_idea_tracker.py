# -*- coding: utf-8 -*-
"""Offline tests for src/idea_tracker.py (인터넷 없이)."""

import io
from datetime import date, datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src import idea_tracker as it


def _series(values, end="2026-12-18"):
    return pd.Series([float(v) for v in values], index=pd.bdate_range(end=end, periods=len(values)))


def _after_start(values, before=300):
    """12/18 에 7,301 로 끝나는 오르내림 뒤에 values 를 따라가는 S&P500."""
    walk = np.cumsum(np.random.default_rng(1).normal(0, 0.01, before))
    days = pd.bdate_range("2026-12-21", periods=len(values))
    return pd.concat([_series(7301.33 * np.exp(walk - walk[-1])), pd.Series([float(v) for v in values], index=days)])


class FakeSources(it.Sources):
    """기본값: 신용은 조용하고 성장주가 더 싸다. 이름을 넘기면 그 값만 바꾼다(예외도 가능)."""

    def __init__(self, **changes):
        super().__init__()
        flat = _series([100.0] * 300)
        self.values = {
            "^GSPC": _after_start([7336.5]), "BKLN": flat, "LQD": flat, "IEF": flat, "SPYG": flat, "SPYV": flat,
            "hy": _series([2.6] * 200 + [3.0]), "kr": (0.68, 0.02), "pe": (16.0, 18.4), **_korea([100, 101]), **changes,
        }

    def _get(self, key):
        value = self.values[key]
        if isinstance(value, Exception):
            raise value
        return value

    def close(self, symbol):
        return self._get(symbol)

    def high_yield_spread(self):
        return self._get("hy")

    def korea_spread(self):
        return self._get("kr")

    def forward_pe(self):
        return self._get("pe")


def _korea(rare, kospi=None):
    """12/30 부터 희토류 여섯 종목이 모두 rare 를, 코스피가 kospi 를 따라가는 시세."""
    def series(values):
        days = pd.bdate_range("2026-12-30", periods=len(values))
        return pd.concat([_series([100.0] * 5, end="2026-12-29"), pd.Series([float(v) for v in values], index=days)])

    flat = series(kospi or [100.0] * len(rare))
    others = {s: flat for _, symbols in it.TRADE_WAR_SECTORS for s in symbols}
    return {**{s: series(rare) for s in it.RARE_EARTH}, **others, "^KS11": flat, "^KQ11": flat}


def _text(**changes):
    return "\n".join(it.build_weekly_report(FakeSources(**changes)))


def test_section_shows_each_idea_with_its_evidence():
    text = _text()
    assert text.startswith("**🧭 아이디어 주간 점검** (미국 12/21 종가 · 한 주 전 12/14 대비)")
    spx = FakeSources().values["^GSPC"]
    week = (spx.iloc[-1] / spx.loc[:"2026-12-14"].iloc[-1] - 1) * 100
    assert f"S&P500 7,336 (한 주 {week:+.1f}%)" in text and "(한 주 전 " in text
    assert "🟡 **신용시장이 조용하니 조정은 소음** · 지켜보는 중" in text
    assert text.count("전고점 7,819 넘으면 맞음, 저점 6,893 깨지면 틀림") == 2  # 이 기준으로 판정하는 두 아이디어
    assert "조용한 신용 지표 3/3 · 한 주 전 3/3" in text and "석 달 새 +0.02%p 제자리" in text
    assert "🟢 **성장주가 가치주보다 싸다** · 유지" in text and "성장 16.0 · 가치 18.4 (차이 -2.4)" in text
    assert "글 뒤 S&P500 +0.5%" in text
    assert "⚪ **성장주가 가치주보다 싸다** · 끝남" in _text(pe=(18.5, 18.4))


def test_first_level_crossed_decides_and_stays_decided():
    # 12/23 전고점 회복 뒤 다시 저점 아래로 가도 '맞음'이 유지된다
    assert it._spx_verdict(_after_start([7400, 7500, 7900, 6500])) == (it.RIGHT, " (12/23 전고점 회복)")
    assert it._spx_verdict(_after_start([7000, 6800, 7900])) == (it.WRONG, " (12/22 저점 이탈)")
    assert it._spx_verdict(_after_start([7336, 7818, 6894])) == (it.WATCHING, "")
    # 등록 전에 있었던 신고가·저점은 판정에 쓰지 않는다
    before = pd.Series([7900.0, 6800.0, 7336.0], index=pd.DatetimeIndex(["2026-12-16", "2026-12-17", "2026-12-21"]))
    assert it._spx_verdict(before) == (it.WATCHING, "")
    assert _text(**{"^GSPC": _after_start([6800])}).count("❌") == 2


def test_dividend_day_is_calm_but_real_drop_is_not():
    # 배당락(약 0.6%)은 조용함, 1% 넘는 하락은 아님
    assert "대출 ETF(BKLN) -0.60% ✓" in _text(BKLN=_series([100.0] * 300 + [99.4]))
    text = _text(BKLN=_series([100.0] * 300 + [98.5]), hy=_series([2.6] * 200 + [3.65]))
    assert "대출 ETF(BKLN) -1.50% ✗" in text and "하이일드 금리차 +1.05%p ✗" in text
    assert "조용한 신용 지표 1/3" in text


def test_failed_sources_are_marked_and_do_not_hide_the_rest():
    down = RuntimeError("막힘")
    text = _text(hy=down, pe=down, kr=down, SPYV=down)
    assert "조용한 신용 지표 2/2" in text and f"하이일드 금리차 {it.NA}" in text
    assert f"코스피: 국내 회사채 금리차 {it.NA}" in text
    assert f"성장주가 가치주보다 싸다** · {it.NA}" in text and f"예상 PER {it.NA}" in text
    assert f"성장 +0.0% · 가치 {it.NA}" in text
    assert "추정 포지션" in text
    text = _text(**{"^GSPC": down})  # S&P500 까지 막혀도 오류를 던지지 않는다
    assert text.count(it.NA) == 2 and "예상 PER 성장 16.0" in text


def test_prices_include_dividends(monkeypatch):
    from src import morning_brief

    index = pd.DatetimeIndex(["2026-12-17", "2026-12-18"], tz="America/New_York")
    seen = []

    def history(symbol, period):
        seen.append((symbol, period))
        return pd.DataFrame({"Close": [21.0, 20.5], "Adj Close": [20.4, 20.5]}, index=index)

    monkeypatch.setattr(morning_brief, "_yf_history", history)
    src = it.Sources(now=datetime(2026, 12, 18, 21, 30, tzinfo=timezone.utc))  # 뉴욕 16:30, 장 마감 뒤
    assert src.close("BKLN").tolist() == [20.4, 20.5] and src.close("BKLN").index[-1] == it.START
    assert seen == [("BKLN", "5y")]  # 같은 시세는 한 번만
    during = it.Sources(now=datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc))  # 뉴욕 13:00, 장중
    assert during.close("BKLN").tolist() == [20.4]


def test_12_month_eps_does_not_jump_when_the_year_rolls():
    day = date(2027, 1, 20)
    before = it._next_12_months_eps(10, 12, date(2026, 12, 31), day)  # Yahoo 가 아직 2026년을 '올해'로 줌
    after = it._next_12_months_eps(12, 14, date(2027, 12, 31), day)  # 실적 발표 뒤 2027년으로 넘어감
    assert before == 12 and abs(after - before) < 0.15
    assert it._next_12_months_eps(10, 12, date(2027, 6, 30), date(2026, 12, 30)) == pytest.approx(11, abs=0.01)


def test_index_pe_is_weighted_by_earnings_and_needs_most_of_the_weight():
    weights = pd.Series({"A": 50.0, "B": 50.0})
    assert it._index_pe(weights, {"A": 1 / 10, "B": 1 / 30}) == pytest.approx(15)
    with pytest.raises(ValueError):
        it._index_pe(weights, {"A": 1 / 10, "B": None})


def test_slow_yahoo_is_cut_off(monkeypatch):
    calls = []
    monkeypatch.setattr(it, "_etf_weights", lambda etf: pd.Series({"A": 60.0, "B": 40.0}))
    monkeypatch.setattr(it, "_earnings_yield", lambda symbol, today: calls.append(symbol) or 0.05)
    assert it.Sources().forward_pe() == pytest.approx((20, 20)) and sorted(calls) == ["A", "B"]
    monkeypatch.setattr(it, "PE_SECONDS", -1)
    with pytest.raises(ValueError):
        it.Sources().forward_pe()
    assert len(calls) == 2  # 시간이 지나면 더 부르지 않는다


def test_holdings_file_keeps_only_stocks(monkeypatch):
    rows = [
        ["Fund Name:", "ETF", None], ["Holdings:", "As of 18-Dec-2026", None], [None] * 3, ["Name", "Ticker", "Weight"],
        ["APPLE", "AAPL", 8.8], ["BERKSHIRE", "BRK.B", 3.2], ["US DOLLAR", "-", 0.1], ["S+P500 FUT", "ESH7", 0.1],
        [None] * 3, ["Past performance ...", None, None],
    ]
    book = io.BytesIO()
    pd.DataFrame(rows).to_excel(book, header=False, index=False)
    response = SimpleNamespace(content=book.getvalue(), raise_for_status=lambda: None)
    monkeypatch.setattr(it.requests, "get", lambda *a, **k: response)
    assert it._etf_weights("spyv").to_dict() == {"AAPL": 8.8, "BRK-B": 3.2}


def test_korea_spread_compares_with_three_months_ago(monkeypatch):
    urls = []

    def fake_get(url, timeout):
        urls.append(url)
        rate = 3.5 if url.endswith("010200000") else 4.1 if len(urls) <= 2 else 4.3  # 국고채 / 최근 회사채 / 석 달 전 회사채
        body = {"StatisticSearch": {"row": [{"TIME": "20261218", "DATA_VALUE": str(rate)}]}}
        return SimpleNamespace(json=lambda: body, raise_for_status=lambda: None)

    monkeypatch.setattr(it.requests, "get", fake_get)
    now, change = it.Sources().korea_spread()
    assert now == pytest.approx(0.6) and change == pytest.approx(-0.2) and len(urls) == 4
    assert "좁혀지는 중(좋은 쪽)" in _text(kr=(now, change)) and "벌어지는 중(나쁜 쪽)" in _text(kr=(0.9, 0.2))


def test_cta_estimate_follows_the_trend():
    noise = np.random.default_rng(0).normal(0, 0.008, 700)
    up = pd.Series(100 * np.exp(np.cumsum(noise + 0.001)))
    down = pd.Series(100 * np.exp(np.cumsum(noise - 0.003)))
    assert it.cta_estimate(up).iloc[-1] > 20 and it.cta_estimate(down).iloc[-1] < -30


def test_brief_puts_ideas_between_market_and_stocks():
    from src.morning_brief import build_morning_brief

    stock = SimpleNamespace(code="005930.KS", name="삼성전자", operation_advice="관망", trend_prediction="",
                            dashboard={}, analysis_summary="")
    fakes = dict(history_fetcher=lambda s: None, news_fetcher=lambda c: [],
                 market_report="### 시장 요약\n혼조로 마감했습니다.\n")
    text = build_morning_brief([stock], include_ideas=True, idea_section_builder=lambda: ["", "🧭 IDEAS"], **fakes)
    assert text.index("시장 전체") < text.index("🧭 IDEAS") < text.index("삼성전자")
    assert "🧭" not in build_morning_brief([stock], **fakes)  # 데이터 함수를 바꿔 끼우면 인터넷을 부르지 않음

    def broken():
        raise RuntimeError("막힘")

    assert "삼성전자" in build_morning_brief([stock], include_ideas=True, idea_section_builder=broken, **fakes)


def test_switch_reaches_the_workflow(monkeypatch):
    from pathlib import Path

    workflow = Path(it.__file__).resolve().parent.parent / ".github" / "workflows" / "00-daily-analysis.yml"
    assert "MORNING_BRIEF_IDEAS: ${{ vars.MORNING_BRIEF_IDEAS || 'true' }}" in workflow.read_text(encoding="utf-8")
    monkeypatch.setenv("MORNING_BRIEF_IDEAS", "false")
    assert not it.ideas_enabled()
    monkeypatch.delenv("MORNING_BRIEF_IDEAS")
    assert it.ideas_enabled()


def test_weekly_report_compares_with_a_week_ago():
    text = _text(BKLN=_series([100.0] * 300 + [98.5]))  # 한 주 전에는 고점, 지금은 1.5% 아래
    assert "조용한 신용 지표 2/3 · 한 주 전 3/3" in text and "대출 ETF(BKLN) -1.50% ✗" in text
    assert text.splitlines()[-1].startswith("규칙: 맞음·틀림 기준은 등록할 때 정한 값 그대로")


def test_brief_gets_a_line_only_on_the_day_an_idea_is_decided():
    assert it.build_brief_lines(FakeSources()) == []  # 아직 지켜보는 중
    lines = it.build_brief_lines(FakeSources(**{"^GSPC": _after_start([7400, 7900])}))
    assert lines == [
        "", "**🧭 아이디어 판정**",
        "✅ **신용시장이 조용하니 조정은 소음** · 맞음 (12/22 전고점 회복)",
        "✅ **CTA가 팔 만큼 팔았으니 반등** · 맞음 (12/22 전고점 회복)",
        "　자세한 내용은 토요일 아이디어 주간 점검",
    ]
    assert it.build_brief_lines(FakeSources(**{"^GSPC": _after_start([7900, 7950])})) == []  # 다음 날부터는 없음
    assert "❌ **CTA가 팔 만큼 팔았으니 반등** · 틀림 (12/21 저점 이탈)" in it.build_brief_lines(
        FakeSources(**{"^GSPC": _after_start([6800])}))
    assert it.build_brief_lines(FakeSources(**{"^GSPC": RuntimeError("막힘")})) == []


def test_weekly_report_is_printed_and_sent(monkeypatch, capsys):
    from src import config
    from src.notification_sender.telegram_sender import TelegramSender

    sent = []
    monkeypatch.setattr(config, "get_config", lambda: config.Config(
        stock_list=[], telegram_bot_token="BOT", telegram_chat_id="CHAT"))
    monkeypatch.setattr(TelegramSender, "send_to_telegram", lambda self, text: sent.append(text) or True)
    assert it.main(["--no-send"], FakeSources()) == 0 and sent == []
    out = capsys.readouterr().out
    assert out.startswith("🧭 아이디어 주간 점검 (미국 12/21 종가") and "**" not in out
    assert it.main([], FakeSources()) == 0 and len(sent) == 1 and sent[0] == out.strip()
    monkeypatch.setattr(TelegramSender, "send_to_telegram", lambda self, text: False)
    assert it.main([], FakeSources()) == 1  # 발송이 실패하면 작업도 실패로 끝남


def test_weekly_workflow_runs_the_report_with_telegram_secrets():
    from pathlib import Path

    import yaml

    path = Path(it.__file__).resolve().parent.parent / ".github" / "workflows" / "idea-weekly.yml"
    flow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert set(flow["on"]) == {"workflow_dispatch"}  # 시각은 cron-job.org 가 맞춤 (GitHub 예약은 늦음)
    job = flow["jobs"]["report"]
    step = next(s for s in job["steps"] if "src.idea_tracker" in s.get("run", ""))
    assert step["run"].strip() == "python -m src.idea_tracker"
    assert {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"} <= set(step["env"]) and job["environment"] == "STOCK_LIST"


def test_rare_earth_is_judged_against_kospi_and_stays_decided():
    def verdict(*args):
        return it._rare_verdict(it._over_kospi(FakeSources(**_korea(*args)), tuple(it.RARE_EARTH)))

    assert verdict([100, 114, 90]) == (it.WATCHING, "")
    assert verdict([100, 116, 70]) == (it.RIGHT, " (12/31 코스피를 15%p 앞섬)")
    assert verdict([100, 84, 130]) == (it.WRONG, " (12/31 코스피에 15%p 뒤짐)")
    assert verdict([100, 120], [100, 110]) == (it.WATCHING, "")  # 코스피도 같이 오른 만큼은 뺀다
    assert verdict([100] * 150) == (it.OVER, " (휴전 만료일까지 안 정해짐)")
    assert verdict([100] * 149 + [130])[0] == it.OVER  # 만료일 뒤의 급등은 세지 않는다


def test_rare_earth_lines_and_missing_values():
    text = _text()
    assert "🟡 **미중 갈등 재개, 희토류주에 기회** · 지켜보는 중" in text
    assert "희토류 6종목 평균이 코스피보다 +1.0%p" in text and "유니온머티리얼 +1.0%" in text
    assert "반도체 +0.0%p · 자동차 +0.0%p (코스피 대비)" in text and "코스피 +0.0% · 코스닥 +0.0%" in text
    assert "희토류 6종목 평균이 코스피보다 +6.0%p (한 주 전 +0.0%p)" in _text(**_korea([100] * 5 + [106]))
    down = RuntimeError("막힘")
    assert f"자동차 {it.NA}" in _text(**{"005380.KS": down})
    assert f"희토류주에 기회** · {it.NA}" in _text(**{"010130.KS": down})  # 일부 종목만으로 판정하지 않는다


def test_brief_tells_rare_earth_verdict_only_on_that_day():
    line = "❌ **미중 갈등 재개, 희토류주에 기회** · 틀림 (12/31 코스피에 15%p 뒤짐)"
    assert line in it.build_brief_lines(FakeSources(**_korea([100, 80])))
    assert line in it.build_brief_lines(FakeSources(**_korea([100, 80]), **{"^GSPC": RuntimeError("막힘")}))
    assert it.build_brief_lines(FakeSources(**_korea([100, 80, 80]))) == []
