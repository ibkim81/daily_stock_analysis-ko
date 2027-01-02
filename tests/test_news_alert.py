# -*- coding: utf-8 -*-
"""Offline tests for news_alert/bot.py (AI·인터넷 없이)."""

from datetime import datetime, timedelta, timezone

import sys

import pytest

import news_alert.bot as nb


def test_quiet_hours_wraps_midnight():
    kst = timezone(timedelta(hours=9))
    at = lambda h: datetime(2026, 12, 15, h, 10, tzinfo=kst)  # noqa: E731
    assert nb.in_quiet_hours(at(23), "23-6")
    assert nb.in_quiet_hours(at(2), "23-6")
    assert not nb.in_quiet_hours(at(6), "23-6")
    assert not nb.in_quiet_hours(at(15), "23-6")
    assert not nb.in_quiet_hours(at(2), "")  # 빈 값이면 쉬지 않음


def test_news_bot_never_falls_back_to_morning_models(monkeypatch):
    monkeypatch.setenv("NEWS_ALERT_MODEL", "gemini/lite-a")
    monkeypatch.setenv("NEWS_ALERT_FALLBACK_MODELS", "gemini/lite-b")
    monkeypatch.setenv("LITELLM_FALLBACK_MODELS", "gemini/morning-fallback")
    assert nb._model_chain(None) == ["gemini/lite-a", "gemini/lite-b"]
    chain = nb._model_chain("gemini/morning")
    assert chain[0] == "gemini/morning" and "gemini/morning-fallback" in chain


def _item(title, hours_ago=1, source="뉴스"):
    return nb.Item(source, title, f"https://example.com/{abs(hash(title))}",
                   datetime.now(timezone.utc) - timedelta(hours=hours_ago), summary="")


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """수집·AI·발송을 가짜로 바꾼 환경."""
    monkeypatch.setattr(nb, "DB_PATH", tmp_path / "news.db")
    monkeypatch.setattr(nb, "QUIET_HOURS", "")
    monkeypatch.setenv("NEWS_ALERT_KCIF", "false")  # 국제금융센터 홈페이지에 접속하지 않게
    monkeypatch.setattr(nb, "BRIEF_HOURS", 0)  # 묶음을 기다리지 않고 바로 (간격은 따로 시험)
    feeds = {"general": [], "kim": [], "miri": [], "brookfield": [], "watch": []}
    monkeypatch.setattr(nb, "fetch_quotes", lambda store: [
        {"code": "383220.KS", "name": "F&F", "price": 60900.0, "pct": -7.16, "currency": "KRW", "when": "12/15 종가"},
        {"code": "029460.KS", "name": "케이씨", "price": None},
    ])
    monkeypatch.setattr(nb, "collect", lambda fs: list(
        feeds["general"] if fs is nb.GENERAL_FEEDS else
        feeds["kim"] if fs == list(nb.KIM_TRACK.feeds) else
        feeds["miri"] if fs == list(nb.MIRI_TRACK.feeds) else
        feeds["brookfield"] if fs == list(nb.BROOKFIELD_TRACK.feeds) else feeds["watch"]
    ))
    calls = {"select": 0, "analyze": []}

    def fake_select(items, sent):
        calls["select"] += 1
        return [{"id": items[0].id, "importance": 10 if "긴급" in items[0].title else 7, "ko_title": items[0].title}]

    def fake_analyze(track, items, sent, model=None):
        calls["analyze"].append((track.key, [it.title for it in items]))
        art = {"source": "언론", "title": items[0].title, "url": "https://example.com/a", "text": "본문", "full": True}
        return [{"headline": f"{track.key} 묶음", "summary": "요약", "points": ["p"], "impact": "i",
                 "next": "", "articles": [art]}]

    def fake_watch(items, quotes, sent):
        return [{"id": it.id, "importance": 9 if "긴급" in it.title else 7, "stock": "F&F", "title": it.title}
                for it in items]

    monkeypatch.setattr(nb, "select_watch", fake_watch)
    monkeypatch.setattr(nb, "select_general", fake_select)
    monkeypatch.setattr(nb, "analyze_track", fake_analyze)
    sent = []
    monkeypatch.setattr(nb.Telegram, "__init__", lambda self, dry_run: setattr(self, "dry_run", dry_run))
    monkeypatch.setattr(nb.Telegram, "send", lambda self, text, preview_url=None: sent.append(text) or True)
    monkeypatch.setattr(nb.time, "sleep", lambda s: None)
    return feeds, calls, sent


def test_first_run_only_records(offline):
    feeds, calls, sent = offline
    feeds["general"] = [_item("코스피 급등")]
    nb.run_once(dry_run=False)
    assert len(sent) == 1 and "연결 완료" in sent[0]  # 기사는 안 보내고 연결 확인만
    assert calls["select"] == 0


def test_few_general_items_are_held_then_processed(offline, monkeypatch):
    feeds, calls, sent = offline
    monkeypatch.setattr(nb, "MIN_NEW_GENERAL", 3)
    nb.run_once(dry_run=False)  # 초기화
    feeds["general"] = [_item("환율 급등"), _item("금리 동결")]  # 3건 미만
    nb.run_once(dry_run=False)
    assert calls["select"] == 0  # AI 안 부르고 모아 둠
    feeds["general"].append(_item("반도체 수출 사상 최대"))
    sent.clear()
    nb.run_once(dry_run=False)
    assert calls["select"] == 1 and len(sent) == 1


def test_tracks_are_separate_one_ai_call_each_and_saved_for_brief(offline):
    feeds, calls, sent = offline
    nb.run_once(dry_run=False)  # 초기화
    feeds["kim"] = [_item("자본시장대전환위, 새 과제 발표")]
    feeds["miri"] = [_item("미리캐피탈, 유수홀딩스 인수")]
    feeds["general"] = [_item(f"금리 기사 {i}") for i in range(3)]
    sent.clear()
    nb.run_once(dry_run=False)
    assert len(sent) == 2  # 김용범호·미리캐피탈은 속보 한 통, 주요기사는 모음 한 통
    assert "속보" in sent[0] and "주요기사" in sent[1] and "속보" not in sent[1]
    assert [k for k, _ in calls["analyze"]] == ["kim", "miri"]  # 주제마다 AI 1번
    assert any("김용범호" in t for t in sent) and any("미리캐피탈 동향" in t for t in sent)
    store = nb.Store(nb.DB_PATH)
    assert store.recent_digests("kim", 24)[0]["headline"] == "kim 묶음"
    assert store.recent_digests("miri", 24)[0]["summary"] == "요약"


def test_morning_brief_reuses_saved_digests_without_ai(offline, monkeypatch):
    from src import morning_brief

    feeds, calls, sent = offline
    nb.run_once(dry_run=False)
    feeds["miri"] = [_item("미리캐피탈, 지분 5% 신고")]
    nb.run_once(dry_run=False)
    before = len(calls["analyze"])
    lines = morning_brief.build_track_section("miri")
    assert len(calls["analyze"]) == before  # 아침 브리핑은 AI를 다시 부르지 않음
    text = "\n".join(lines)
    assert "미리캐피탈 동향" in text and "miri 묶음" in text and "요약" in text


def test_brookfield_is_breaking_and_shown_in_morning_brief(offline):
    from src import morning_brief

    feeds, calls, sent = offline
    nb.run_once(dry_run=False)  # 초기화
    feeds["brookfield"] = [_item("브룩필드, 국내 대기업 사업부 인수 계약"), _item("속초시, 청렴도 2등급")]
    sent.clear()
    nb.run_once(dry_run=False)
    assert calls["analyze"] == [("brookfield", ["브룩필드, 국내 대기업 사업부 인수 계약"])]
    assert len(sent) == 1 and "속보" in sent[0] and "브룩필드 동향" in sent[0]
    text = "\n".join(morning_brief.build_kim_section())
    assert "브룩필드 동향" in text and "brookfield 묶음" in text
    assert len(calls["analyze"]) == 1  # 아침 브리핑은 AI를 다시 부르지 않음


def test_failed_send_is_kept_and_retried_without_ai(offline, monkeypatch):
    feeds, calls, sent = offline
    nb.run_once(dry_run=False)
    feeds["kim"] = [_item("자본시장대전환위, 일정 공개")]
    ok_send = nb.Telegram.send
    monkeypatch.setattr(nb.Telegram, "send", lambda self, text, preview_url=None: False)
    assert nb.run_once(dry_run=False) is False
    sent.clear()
    monkeypatch.setattr(nb.Telegram, "send", ok_send)
    assert nb.run_once(dry_run=False) is True
    assert len(sent) == 1 and "kim 묶음" in sent[0] and len(calls["analyze"]) == 1
    nb.run_once(dry_run=False)
    assert len(sent) == 1  # 보낸 뒤에는 다시 보내지 않음


def test_dry_run_does_not_touch_records(offline):
    feeds, calls, sent = offline
    nb.run_once(dry_run=False)
    feeds["kim"] = [_item("자본시장대전환위, 회의")]
    nb.run_once(dry_run=True)
    store = nb.Store(nb.DB_PATH)
    assert store.outbox() == [] and not store.is_seen(feeds["kim"][0].key)


def test_collect_only_news_goes_out_in_morning_brief_once(offline):
    from src import morning_brief

    feeds, calls, sent = offline
    nb.run_once(dry_run=False)
    sent.clear()
    feeds["general"] = [_item("한은, 기준금리 동결")]
    feeds["kim"] = [_item("자본시장대전환위, 새 과제")]
    nb.run_once(dry_run=False, collect_only=True)
    assert sent == []
    brief = morning_brief.to_telegram_text("\n".join(morning_brief.build_kim_section()))
    assert "밤사이 주요기사" in brief and "한은, 기준금리 동결" in brief and "kim 묶음" in brief
    morning_brief.mark_news_delivered(brief)
    assert nb.Store(nb.DB_PATH).outbox() == []


def test_compose_splits_only_between_items_and_keeps_every_id():
    rows = [{"id": i, "track": "general", "source": "매경", "title": f"<제목 & {i}> " + "가" * 300,
             "orig_title": "", "url": f"https://example.com/{i}"} for i in range(30)]
    out = nb.compose(rows, datetime(2026, 12, 15, 9, 0, tzinfo=nb.KST))
    assert len(out) > 1 and all(len(t) <= 4096 and t.count("<b>") == t.count("</b>") for t, _ in out)
    assert [i for _, ids in out for i in ids] == list(range(30))


def test_msn_links_are_shortened_and_others_kept():
    short = "https://www.msn.com/ko-kr/news/other/ar-AA2jKydL"
    long = "https://www.msn.com/ko-kr/money/%EC%9D%BC%EB%B0%98/%EC%82%BC%EC%84%B1-hbm/ar-AA2jKydL"
    assert nb.short_url(long) == nb.short_url(long + "?ocid=x") == nb.short_url(short) == short
    for other in ("https://www.mk.co.kr/news/stock/12236324", "https://www.msn.com/ko-kr/money", ""):
        assert nb.short_url(other) == other
    row = {"id": 1, "track": "watch", "stock": "삼성전자", "source": "언론", "title": "제목", "url": long}
    text = nb.compose([row], datetime(2026, 12, 17, 9, 0, tzinfo=nb.KST))[0][0]
    assert short in text and "%EC" not in text


def test_github_runs_only_the_morning_brief():
    import yaml

    wf_dir = nb.ROOT / ".github" / "workflows"
    assert not (wf_dir / "news-alert.yml").exists()
    wf = yaml.safe_load((wf_dir / "00-daily-analysis.yml").read_text(encoding="utf-8"))
    assert list(wf[True]) == ["workflow_dispatch"]  # GitHub 예약은 쓰지 않음
    assert list(wf["jobs"]) == ["analyze", "notify-failure"]

    steps = {step["name"]: step for step in wf["jobs"]["analyze"]["steps"]}
    for name in ("밤사이 뉴스 모으기", "주식 분석 실행"):
        for key in ("STOCK_LIST", "NEWS_INTERESTS", "GEMINI_API_KEY"):
            assert steps[name]["env"][key] == f"${{{{ secrets.{key} }}}}"
    assert steps["빠진 것 확인"]["if"] == "always() && steps.news.outcome == 'failure'"
    assert wf["jobs"]["notify-failure"]["if"] == "always() && needs.analyze.result != 'success'"


def test_interests_choose_tracks_and_unknown_names_become_new_ones(monkeypatch):
    monkeypatch.delenv("NEWS_INTERESTS", raising=False)
    assert nb.active_tracks() == nb.TRACKS
    monkeypatch.setenv("NEWS_INTERESTS", "브룩필드, 2차전지  보조금\n브룩필드;자본시장 대전환,")
    brookfield, battery, kim = nb.active_tracks()
    assert brookfield is nb.BROOKFIELD_TRACK and kim is nb.KIM_TRACK
    assert battery.label == "🔖 2차전지 보조금"
    assert battery.keywords.search("정부, 보조금 늘려 2차전지 지원") and not battery.keywords.search("2차전지 수출")


def test_custom_interest_reaches_the_morning_brief_and_others_are_dropped(offline, monkeypatch):
    from src import morning_brief

    feeds, calls, sent = offline
    monkeypatch.setenv("NEWS_INTERESTS", "자대위")  # 약자로 적어도 같은 주제
    assert nb.active_tracks() == (nb.KIM_TRACK,)
    monkeypatch.setenv("NEWS_INTERESTS", "원전 수출")
    feeds["watch"] = [_item("체코 원전 수출 계약")]  # 시험용 collect 는 모르는 피드를 watch 로 돌려준다
    feeds["miri"] = [_item("미리캐피탈, 지분 5% 신고")]
    nb.run_once(dry_run=False, collect_only=True)
    assert [titles for _, titles in calls["analyze"]] == [["체코 원전 수출 계약"]]
    text = "\n".join(morning_brief.build_kim_section())
    assert "🔖 원전 수출" in text and "미리캐피탈" not in text and "브룩필드" not in text


def test_collect_only_exits_with_failure_when_ai_selection_failed(offline, monkeypatch):
    feeds, calls, sent = offline
    feeds["general"] = [_item("금리 결정")]
    monkeypatch.setattr(sys, "argv", ["news_alert", "--collect-only"])
    nb.main()  # 정상이면 그냥 끝남

    def broken(items, sent):
        raise RuntimeError("한도 초과")

    monkeypatch.setattr(nb, "select_general", broken)
    feeds["general"] = [_item("환율 급등")]
    with pytest.raises(SystemExit) as stop:
        nb.main()
    assert stop.value.code == 1


def test_partial_failures_are_reported():
    import main
    from types import SimpleNamespace as NS

    common = dict(stock_codes=["A", "B"], expect_stocks=True, expect_market=True, expect_telegram=True)
    assert main._collect_partial_problems(
        results=[1, 2], pipeline=NS(telegram_report_sent=True), market_report="리뷰", **common) == []
    assert main._collect_partial_problems(
        results=[1], pipeline=NS(telegram_report_sent=False), market_report="", **common
    ) == ["종목 1개 분석 실패", "시장 전체 리뷰 실패", "텔레그램 발송 실패"]


def test_morning_collect_takes_overnight_news_but_longer_for_tracked_topics(offline):
    feeds, calls, sent = offline
    feeds["general"] = [_item("밤사이 금리 결정", hours_ago=5), _item("어제 낮 기사", hours_ago=15)]
    feeds["watch"] = [_item("F&F 어제 낮 소식", hours_ago=15)]
    feeds["kim"] = [_item("자본시장대전환위, 어제 낮 발표", hours_ago=30)]
    nb.run_once(dry_run=False, collect_only=True)
    store = nb.Store(nb.DB_PATH)
    assert [d["title"] for d in store.outbox("general")] == ["밤사이 금리 결정"]
    assert store.outbox("watch") == [] and len(store.outbox("kim")) == 1 and sent == []


def test_watchlist_prices_and_news_are_in_the_same_message(offline):
    from src import morning_brief

    feeds, calls, sent = offline
    nb.run_once(dry_run=False)
    sent.clear()
    nb.run_once(dry_run=False)
    assert sent == []  # 새 소식이 없으면 시세만으로는 보내지 않음
    feeds["watch"] = [_item("F&F, 테일러메이드 인수 결단"), _item("종목과 무관한 기사")]
    nb.run_once(dry_run=False)
    assert len(sent) == 1
    assert "F&amp;F  60,900원 (-7.16%)" in sent[0] and "케이씨  시세 확인 못 함" in sent[0]
    assert "테일러메이드" in sent[0] and "무관한" not in sent[0]

    feeds["watch"] = [_item("F&F, 4분기 실적 발표")]
    nb.run_once(dry_run=False, collect_only=True)
    brief = morning_brief.to_telegram_text("\n".join(morning_brief.build_news_section()))
    assert "밤사이 관심종목 소식" in brief and "4분기 실적" in brief
    morning_brief.mark_news_delivered(brief)
    assert nb.Store(nb.DB_PATH).outbox() == []


def test_quotes_fall_back_to_yahoo_and_never_invent(monkeypatch, tmp_path):
    monkeypatch.setenv("STOCK_LIST", "005930.KS, AAPL")
    store = nb.Store(tmp_path / "q.db")
    store.set_meta("name:005930.KS", "삼성전자")

    def boom(*a, **k):
        raise RuntimeError("차단")

    monkeypatch.setattr(nb, "_quotes_naver", boom)
    monkeypatch.setattr(nb, "_quote_yahoo", lambda c: {
        "name": "Samsung", "price": 172000.0, "pct": -1.99, "currency": "KRW", "when": "12/15 15:30",
    } if c == "005930.KS" else boom())
    q = nb.fetch_quotes(store)
    assert q[0]["name"] == "삼성전자" and q[0]["price"] == 172000.0
    assert q[1] == {"code": "AAPL", "name": "AAPL", "price": None}


def test_breaking_goes_now_and_the_rest_waits_for_the_bundle(offline, monkeypatch):
    feeds, calls, sent = offline
    monkeypatch.setattr(nb, "BRIEF_HOURS", 3)
    nb.run_once(dry_run=False)
    store = nb.Store(nb.DB_PATH)
    store.set_meta("last_brief_ts", str(datetime.now(timezone.utc).timestamp()))
    sent.clear()
    feeds["general"] = [_item("수출 통계 발표")]
    feeds["watch"] = [_item("긴급 F&F 인수 확정")]
    nb.run_once(dry_run=False)
    assert len(sent) == 1 and "[속보]" in sent[0] and "인수 확정" in sent[0] and "수출 통계" not in sent[0]
    assert "F&amp;F  60,900원" in sent[0] and "케이씨" not in sent[0]  # 시세는 속보에 나온 종목만
    nb.run_once(dry_run=False)
    assert len(sent) == 1  # 아직 3시간이 안 됨
    store.set_meta("last_brief_ts", str(datetime.now(timezone.utc).timestamp() - 3 * 3600 - 1))
    nb.run_once(dry_run=False)
    assert len(sent) == 2 and "[뉴스 모음]" in sent[1] and "수출 통계" in sent[1] and "케이씨" in sent[1]


def test_big_price_moves_alert_once_per_step_and_only_in_session(offline, monkeypatch):
    feeds, calls, sent = offline
    quote = {"code": "383220.KS", "name": "F&F", "price": 60900.0, "pct": -4.9, "currency": "KRW",
             "when": "12/15 10:00", "open": True}
    monkeypatch.setattr(nb, "fetch_quotes", lambda store: [dict(quote)])
    nb.run_once(dry_run=False)
    sent.clear()
    for pct, is_open, total in ((-4.9, True, 0), (-5.1, True, 1), (-7.0, True, 1), (-10.2, True, 2),
                                (-6.0, True, 2), (5.5, True, 3), (16.0, False, 3)):
        quote.update(pct=pct, open=is_open)
        nb.run_once(dry_run=False)
        assert len(sent) == total, pct
    assert all("속보" in t and "F&amp;F" in t for t in sent)


def test_bundle_keeps_only_the_most_important_general_news(offline, monkeypatch):
    feeds, calls, sent = offline
    monkeypatch.setattr(nb, "MAX_BRIEF_GENERAL", 2)
    nb.run_once(dry_run=False)
    sent.clear()
    store = nb.Store(nb.DB_PATH)
    for n, score in enumerate((7, 8, 7, 8)):
        store.add_outbox("general", {"source": "매경", "title": f"기사{n}", "orig_title": "", "importance": score,
                                     "url": f"https://example.com/{n}"})
    nb.run_once(dry_run=False)
    assert "기사1" in sent[0] and "기사3" in sent[0] and "기사0" not in sent[0]
    assert store.outbox() == []


def test_holding_company_short_name_and_kim_company_news_go_to_watchlist(offline, monkeypatch):
    feeds, calls, sent = offline
    assert nb.title_names("메리츠금융지주") == ("메리츠금융지주", "메리츠금융")
    assert nb.title_names("삼성전자") == ("삼성전자",) and nb.title_names("LG지주") == ("LG지주",)
    monkeypatch.setattr(nb, "fetch_quotes", lambda store: [
        {"code": "138040.KS", "name": "메리츠금융지주", "price": 119300.0, "pct": -3.48, "currency": "KRW", "when": ""}])
    seen = []
    monkeypatch.setattr(nb, "select_watch", lambda items, q, done: seen.extend(i.title for i in items) or [])
    nb.run_once(dry_run=False)
    feeds["kim"] = [_item("메리츠금융 김용범 부회장, 주주환원 확대"), _item("김용범 위원장, 메리츠금융 떠나 자대위 전념")]
    nb.run_once(dry_run=False)
    assert seen == ["메리츠금융 김용범 부회장, 주주환원 확대"]
    assert calls["analyze"] == [("kim", ["김용범 위원장, 메리츠금융 떠나 자대위 전념"])]


def test_key_topic_and_late_indexed_news_reach_watchlist(offline, monkeypatch):
    feeds, calls, sent = offline
    monkeypatch.setattr(nb, "fetch_quotes", lambda store: [
        {"code": "005930.KS", "name": "삼성전자", "price": 1.0, "pct": 0.0, "currency": "KRW", "when": ""}])
    seen = []
    monkeypatch.setattr(nb, "select_watch", lambda items, q, done: seen.extend(i.title for i in items) or [])
    nb.run_once(dry_run=False)
    late = _item("삼성, HBM4E 양산 석달 앞당긴다")  # 종목 이름이 그대로 없고, 검색에 5시간 늦게 올라온 기사
    late.published = nb.datetime.now(nb.timezone.utc) - nb.timedelta(hours=5)
    real = nb.collect
    monkeypatch.setattr(nb, "collect", lambda f: [late, _item("삼성 야구단 승리")] if f and "HBM" in nb.urllib.parse.unquote(f[0][1]) else real(f))
    nb.run_once(dry_run=False)
    assert "삼성, HBM4E 양산 석달 앞당긴다" in seen and "삼성 야구단 승리" not in seen


def test_samsung_short_names_count_as_samsung_electronics_but_affiliates_do_not():
    alias = nb.STOCK_ALIASES["005930.KS"]
    for title in ("삼성, 美 반도체 투자 3.6배로 확대…텍사스에 추가 2나노 공장 건설",
                  "TSMC, 텍사스 삼성공장 옆에 30조원 투자",
                  "Samsung to Spend Up to $133 Billion to Expand US Chipmaking Operations"):
        assert alias.search(title), title
    for title in ("삼성생명, 3분기 실적 발표", "삼성 SDI, 美 공장 증설", "실적 좋은 삼성화재", "삼성 야구단 승리",
                  "삼성 계열사들, 격려금 지급", "Samsung Life Raises Dividend", "Samsung SDI Plans US Plant"):
        assert not alias.search(title), title


def test_samsung_investment_news_without_full_name_goes_to_watchlist(offline, monkeypatch):
    feeds, calls, sent = offline
    monkeypatch.setattr(nb, "fetch_quotes", lambda store: [
        {"code": "005930.KS", "name": "삼성전자", "price": 1.0, "pct": 0.0, "currency": "KRW", "when": ""}])
    seen = []
    monkeypatch.setattr(nb, "select_watch", lambda items, q, done: seen.extend(i.title for i in items) or [])
    nb.run_once(dry_run=False)
    feeds["general"] = [_item("삼성, 美 반도체 투자 3.6배로 확대"), _item("삼성생명, 3분기 실적 발표")]
    nb.run_once(dry_run=False)
    assert seen == ["삼성, 美 반도체 투자 3.6배로 확대"]


def test_general_candidates_are_shared_evenly_between_sources():
    items = [_item(f"한경 {i}", hours_ago=i, source="한국경제") for i in range(1, 9)]
    items += [_item(f"BBG {i}", hours_ago=i, source="Bloomberg") for i in (3, 1, 2)]
    out = nb.balance_sources(items, 6)
    assert {it.title for it in out} == {"한경 1", "한경 2", "한경 3", "BBG 1", "BBG 2", "BBG 3"}
    assert len(nb.balance_sources(items, 250)) == len(items)  # 자리가 남으면 모두 담음


def _watch(title, importance=9):
    return ("watch", {"stock": "현대차", "source": "언론", "title": title, "url": "https://example.com/w",
                      "importance": importance})


def _general(title, importance=9):
    return ("general", {"source": "매경", "title": title, "orig_title": title, "url": "https://example.com/g",
                        "importance": importance})


def _judge(monkeypatch, new_fact="", same=True):
    """항상 가장 비슷한 이전 소식과 같은 사건이라고(또는 아니라고) 답하는 가짜 AI."""
    asked = []

    def fake(cases):
        asked.extend(cases)
        return {c["ref"]: {"same": c["similar"][0]["ref"] if same else None, "new_fact": new_fact} for c in cases}

    monkeypatch.setattr(nb, "judge_repeats", fake)
    return asked


def test_same_event_is_sent_once_even_from_another_section(monkeypatch, tmp_path):
    store = nb.Store(tmp_path / "r.db")
    asked = _judge(monkeypatch)
    nb.admit([_watch("현대차 새만금 AI 데이터센터 10조 투자")], store)
    assert asked == []  # 견줄 이전 소식이 없으면 AI를 부르지 않음
    nb.admit([_general("새만금 AI 데이터센터 내년 3월 착공")], store)
    assert [d["title"] for d in store.outbox()] == ["현대차 새만금 AI 데이터센터 10조 투자"]
    nb.admit([_general("국제 유가 4% 급등")], store)
    assert len(store.outbox()) == 2 and len(asked) == 1


def test_two_articles_on_one_event_in_the_same_run_keep_the_more_important(monkeypatch, tmp_path):
    store = nb.Store(tmp_path / "r.db")
    _judge(monkeypatch)
    nb.admit([_general("F&F 테일러메이드 인수 철회", 8), _watch("F&F 테일러메이드 인수 포기", 9)], store)
    assert [d["track"] for d in store.outbox()] == ["watch"]


def test_new_fact_after_breaking_goes_to_the_bundle_and_only_the_latest_is_kept(monkeypatch, tmp_path):
    store = nb.Store(tmp_path / "r.db")
    nb.admit([_watch("현대차 새만금 데이터센터 투자 검토")], store)
    first = store.outbox()[0]
    assert nb.is_breaking(first)
    store.clear_outbox([first["id"]])  # 속보로 보냄
    _judge(monkeypatch, new_fact="계약 체결")
    nb.admit([_watch("현대차 새만금 데이터센터 계약 체결")], store)
    nb.admit([_watch("현대차 새만금 데이터센터 계약 금액 확대")], store)
    rows = store.outbox()
    assert [d["title"] for d in rows] == ["현대차 새만금 데이터센터 계약 금액 확대"]
    assert not nb.is_breaking(rows[0]) and rows[0]["event"] == first["event"]


def test_first_breaking_report_of_a_known_minor_event_still_rings(monkeypatch, tmp_path):
    store = nb.Store(tmp_path / "r.db")
    nb.admit([_general("일본은행 금리 인상 전망", 8)], store)
    _judge(monkeypatch, new_fact="인상 단행")
    nb.admit([_general("일본은행 금리 인상 단행", 10)], store)
    rows = store.outbox()
    assert [d["title"] for d in rows] == ["일본은행 금리 인상 단행"] and nb.is_breaking(rows[0])


def test_tracked_topics_compare_only_with_themselves_and_stay_breaking(monkeypatch, tmp_path):
    store = nb.Store(tmp_path / "r.db")
    asked = _judge(monkeypatch)
    topic = lambda h: ("brookfield", {"headline": h, "summary": "요약", "articles": []})  # noqa: E731
    nb.admit([_watch("브룩필드 네이버 AI 팩토리 투자")], store)
    nb.admit([topic("브룩필드 네이버 AI 팩토리 투자")], store)
    assert asked == [] and len(store.outbox("brookfield")) == 1
    nb.admit([topic("브룩필드, 네이버 AI 팩토리 투자")], store)
    assert len(store.outbox("brookfield")) == 1 and len(store.recent_digests("brookfield", 24)) == 1
    _judge(monkeypatch, new_fact="계약 체결")
    nb.admit([topic("브룩필드 네이버 AI 팩토리 계약 체결")], store)
    assert len(store.outbox("brookfield")) == 2 and all(nb.is_breaking(d) for d in store.outbox("brookfield"))


def test_repeat_check_failure_keeps_news_but_drops_near_identical_titles(monkeypatch, tmp_path):
    store = nb.Store(tmp_path / "r.db")

    def broken(cases):
        raise RuntimeError("한도 초과")

    monkeypatch.setattr(nb, "judge_repeats", broken)
    nb.admit([_general("외국인 지난달 한국 주식 20조원 순매도")], store)
    nb.admit([_general("외국인, 지난달 한국 주식 20조원 순매도"), _general("한국 조선업 수주 증가")], store)
    assert len(store.outbox()) == 2


def test_old_record_file_is_upgraded_and_dropped_news_is_forgotten(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sent (id INTEGER PRIMARY KEY AUTOINCREMENT, track TEXT, title TEXT, ts REAL)")
    db.execute("INSERT INTO sent (track, title, ts) VALUES ('watch', '예전 소식', ?)", (nb.time.time(),))
    db.commit()
    db.close()
    nb.Store(path)
    store = nb.Store(path)  # 두 번 열어도 문제없음
    old = store.recent_events(48)[0]
    assert old["event"] == old["id"] and old["breaking"] == 0
    store.add_sent("general", "버린 소식")
    store.forget_sent("general", ["버린 소식"])
    assert store.recent_sent(("general", "watch"), 48) == ["예전 소식"]


def test_identical_titles_are_dropped_without_ai(monkeypatch, tmp_path):
    store = nb.Store(tmp_path / "r.db")
    asked = _judge(monkeypatch, same=False)
    nb.admit([_watch("삼성전자 D램 1위 탈환"), _watch("삼성전자, D램 1위 탈환")], store)
    assert asked == [] and len(store.outbox()) == 1


def test_falling_stocks_are_marked_green():
    quote = {"name": "F&F", "price": 57500.0, "currency": "KRW", "when": "12/18 종가"}
    marks = [nb.fmt_quotes([{**quote, "pct": pct}]).split()[0] for pct in (1.0, -0.52, 0.0)]
    assert marks == ["🔺", "🟢▼", "▫️"]


def test_palliser_is_tracked_under_both_spellings(monkeypatch):
    for name in ("팰리서캐피탈", "팰리서캐피털", "Palliser Capital"):
        monkeypatch.setenv("NEWS_INTERESTS", name)
        assert nb.active_tracks() == (nb.PALLISER_TRACK,)
    monkeypatch.delenv("NEWS_INTERESTS")
    assert nb.PALLISER_TRACK in nb.active_tracks()
    assert not nb.PALLISER_TRACK.keywords.search("현대차 팰리세이드 판매 1위")


def test_partial_problems_reach_the_failure_notice(monkeypatch, tmp_path, capsys):
    import main
    import yaml

    out = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    main._report_partial_problems_to_github(["종목 2개 분석 실패"])
    assert not out.exists()  # PC 에서는 아무것도 안 함
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    main._report_partial_problems_to_github(["종목 2개 분석 실패", "텔레그램 발송 실패"])
    assert out.read_text(encoding="utf-8") == "partial=종목 2개 분석 실패, 텔레그램 발송 실패\n"
    assert "::error::종목 2개 분석 실패" in capsys.readouterr().out

    jobs = yaml.safe_load((nb.ROOT / ".github/workflows/00-daily-analysis.yml").read_text(encoding="utf-8"))["jobs"]
    assert any(s.get("id") == "analysis" for s in jobs["analyze"]["steps"])
    assert "steps.analysis.outputs.partial" in jobs["analyze"]["outputs"]["partial"]
    assert "needs.analyze.outputs.partial" in jobs["notify-failure"]["steps"][0]["env"]["PARTIAL"]


def test_general_pick_shows_sector_and_reason(offline, monkeypatch):
    from src import morning_brief

    feeds, calls, sent = offline
    nb.run_once(dry_run=False)  # 초기화
    monkeypatch.setattr(nb, "select_general", lambda items, already: [{
        "id": items[0].id, "importance": 8, "ko_title": items[0].title,
        "sector": "손해보험", "industry": True, "reason": "손해율 개선 기대, 인상률 미확정",
    }])
    feeds["general"] = [_item("내년 실손보험료 8~9% 인상 전망")]
    nb.run_once(dry_run=False, collect_only=True)
    line = "→ 손해보험: 손해율 개선 기대, 인상률 미확정"
    brief = morning_brief.to_telegram_text("\n".join(morning_brief.build_news_section()))
    assert line in brief and "❗중요" in brief
    monkeypatch.setattr(nb, "BRIEF_HOURS", 3)  # 모음 시각이 아니어도 바로 간다
    nb.Store(nb.DB_PATH).set_meta("last_brief_ts", str(datetime.now(timezone.utc).timestamp()))
    sent.clear()
    nb.run_once(dry_run=False)
    assert len(sent) == 1 and line in sent[0] and "[산업 뉴스]" in sent[0] and "[속보]" not in sent[0]
    nb.run_once(dry_run=False)
    assert len(sent) == 1  # 한 번만


def test_industry_followup_waits_for_the_bundle():
    row = {"track": "general", "importance": 8, "industry": True}
    assert nb.is_breaking(row) and not nb.is_breaking({**row, "followup": True})
    assert not nb.is_breaking({**row, "industry": False})


def test_why_line_is_empty_without_reason():
    assert nb.why_line({"sector": "태양광"}) == "" and nb.why_line({}) == ""
    assert nb.why_line({"reason": "수요 증가"}) == "수요 증가"


def test_hbm_tag_is_shown_but_name_stays_plain_for_search():
    quote = {"code": "042700.KS", "name": "한미반도체", "price": 1000.0, "pct": 1.0, "currency": "KRW", "when": "12/18 종가"}
    assert "[HBM직접] 한미반도체" in nb.fmt_quotes([quote])
    assert "[HBM" not in nb.fmt_quotes([{**quote, "name": "삼성전자"}])
    article = {"stock": "케이씨텍", "source": "한국경제", "title": "제목", "url": "https://example.com/1"}
    assert "<b>[HBM간접] 케이씨텍</b>" in nb.fmt_watch(article)
    assert nb.title_names("한미반도체") == ("한미반도체",)


def test_psk_holdings_is_not_searched_as_psk():
    assert nb.title_names("피에스케이홀딩스") == ("피에스케이홀딩스",)
    assert nb.title_names("메리츠금융지주") == ("메리츠금융지주", "메리츠금융")


def test_hanwha_semitech_counts_as_hanwha_vision():
    queries, words = nb.STOCK_TOPICS["489790.KS"]
    assert queries == ("한화세미텍",)
    for title in ("한화세미텍, TC본더 수주", "한화 세미텍 신규 장비 공개"):
        assert words.search(title) and nb.STOCK_ALIASES["489790.KS"].search(title)
    assert not nb.STOCK_ALIASES["489790.KS"].search("한화시스템 실적 발표")


def test_us_policy_news_is_collected_and_scored_high(monkeypatch):
    """미국 의회의 입법 계획(예: 슈머의 '첫 100일' 연설)은 국제면에 실려 경제면만 봐서는 못 잡았다."""
    assert ("연합뉴스", "https://www.yna.co.kr/rss/international.xml") in nb.GENERAL_FEEDS
    prompts = []
    monkeypatch.setattr(nb, "llm_json", lambda prompt: prompts.append(prompt) or {"picks": []})
    item = nb.Item(source="연합뉴스", title="슈머 \"새 의회 첫 100일, 최저임금 인상·관세 인하 추진\"", link="https://www.yna.co.kr/a", published=None)
    item.id = 1
    nb.select_general([item], [])
    assert "미국 의회·행정부의 정책 방향도 높은 점수" in prompts[0] and "최저임금" in prompts[0]


def test_us_policies_are_linked_to_sectors(monkeypatch):
    """미국 정책은 회사 이름 없이 업종으로만 연결하고, 말만 나온 단계에서는 휴대폰을 바로 울리지 않게 한다."""
    prompts = []
    monkeypatch.setattr(nb, "llm_json", lambda prompt: prompts.append(prompt) or {"picks": []})
    item = _item("美 상원, 메디케이드 삭감 연기안 표결")
    item.id = 1
    nb.select_general([item], [])
    for line in ("수혜 병원·건강보험", "수혜 식료품 유통·할인점", "피해 미국 철강", "수혜 항공·크루즈·물류·전력", "수혜로 단정하지 않는다"):
        assert line in prompts[0]
    assert "발언·공약·법안 발의만으로는 industry를 true로 하지 않는다" in prompts[0]
    assert not any(name in prompts[0] for name in ("HCA", "센틴", "월마트", "뉴코", "델타", "엑슨모빌"))


def test_memory_price_news_is_searched_for_general_news(offline, monkeypatch):
    """D램·낸드 가격 기사는 따로 검색해 주요기사 후보에 넣고, 검색에 딸려 온 다른 기사는 뺀다."""
    feeds, calls, sent = offline
    base = nb.collect
    found = []
    monkeypatch.setattr(nb, "collect", lambda fs: list(found) if fs is nb.MEMORY_PRICE_FEEDS else base(fs))
    seen = []
    monkeypatch.setattr(nb, "select_general", lambda items, done: seen.extend(i.title for i in items) or [])
    nb.run_once(dry_run=False)
    prices = ["DDR5 16Gb 가격 9.8% 하락…낸드는 두 달 새 20.8%↓", "서버 D램값 45% 빠졌는데", "PC용 D램, 8개월 오름세 멈췄다"]
    found.extend(_item(t) for t in prices + ["작년 수출 1조 달러 돌파", "스마트폰 가격 비상"])
    nb.run_once(dry_run=False)
    assert sorted(seen) == sorted(prices)


def test_memory_price_changes_are_scored_high(monkeypatch):
    prompts = []
    monkeypatch.setattr(nb, "llm_json", lambda prompt: prompts.append(prompt) or {"picks": []})
    item = _item("PC용 D램 가격 9개월 만에 보합")
    item.id = 1
    nb.select_general([item], [])
    assert "D램·낸드의 고정거래가격(계약가)·현물가격 변동" in prompts[0]


def test_video_and_weather_items_are_dropped(monkeypatch):
    titles = ["[쇼츠] 공포의 관람차", "[영상] 통제 불능 관람차", "세계의 날씨(1월 1일)", "中, 중국차 美판매 금지법에 보복 예고"]
    monkeypatch.setattr(nb, "fetch_feed", lambda src, url: [
        nb.Item(source=src, title=t, link="https://www.yna.co.kr/a", published=None) for t in titles])
    assert [it.title for it in nb.collect([("연합뉴스", "x")])] == ["中, 중국차 美판매 금지법에 보복 예고"]
