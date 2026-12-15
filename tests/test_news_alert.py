# -*- coding: utf-8 -*-
"""Offline tests for news_alert/bot.py (AI·인터넷 없이)."""

from datetime import datetime, timedelta, timezone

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
    feeds = {"general": [], "kim": [], "miri": [], "watch": []}
    monkeypatch.setattr(nb, "fetch_quotes", lambda store: [
        {"code": "383220.KS", "name": "F&F", "price": 60900.0, "pct": -7.16, "currency": "KRW", "when": "12/15 종가"},
        {"code": "029460.KS", "name": "케이씨", "price": None},
    ])
    monkeypatch.setattr(nb, "collect", lambda fs: list(
        feeds["general"] if fs is nb.GENERAL_FEEDS else
        feeds["kim"] if fs == list(nb.KIM_TRACK.feeds) else
        feeds["miri"] if fs == list(nb.MIRI_TRACK.feeds) else feeds["watch"]
    ))
    calls = {"select": 0, "analyze": []}

    def fake_select(items, sent):
        calls["select"] += 1
        return [{"id": items[0].id, "importance": 9, "ko_title": items[0].title}]

    def fake_analyze(track, items, sent, model=None):
        calls["analyze"].append((track.key, [it.title for it in items]))
        art = {"source": "언론", "title": items[0].title, "url": "https://example.com/a", "text": "본문", "full": True}
        return [{"headline": f"{track.key} 묶음", "summary": "요약", "points": ["p"], "impact": "i",
                 "next": "", "articles": [art]}]

    def fake_watch(items, quotes, sent):
        return [{"id": it.id, "importance": 9, "stock": "F&F", "title": it.title} for it in items]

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
    assert len(sent) == 1  # 주요기사까지 모두 한 통으로
    assert "주요기사" in sent[0]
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


def test_one_workflow_runs_exactly_one_job_per_schedule():
    import yaml

    wf_dir = nb.ROOT / ".github" / "workflows"
    assert not (wf_dir / "news-alert.yml").exists()
    wf = yaml.safe_load((wf_dir / "00-daily-analysis.yml").read_text(encoding="utf-8"))
    crons = [c["cron"] for c in wf[True]["schedule"]]
    morning = "0 23 * * 0-4"
    assert crons.count(morning) == 1
    assert f"github.event.schedule == '{morning}'" in wf["jobs"]["analyze"]["if"]
    assert f"github.event.schedule != '{morning}'" in wf["jobs"]["news"]["if"]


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
