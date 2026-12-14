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
    feeds = {"general": [], "kim": [], "miri": []}
    monkeypatch.setattr(nb, "collect", lambda fs: list(
        feeds["general"] if fs is nb.GENERAL_FEEDS else
        feeds["kim"] if fs == list(nb.KIM_TRACK.feeds) else feeds["miri"]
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
    assert sent == [] and calls["select"] == 0


def test_few_general_items_are_held_then_processed(offline, monkeypatch):
    feeds, calls, sent = offline
    nb.run_once(dry_run=False)  # 초기화
    feeds["general"] = [_item("환율 급등"), _item("금리 동결")]  # 3건 미만
    nb.run_once(dry_run=False)
    assert calls["select"] == 0  # AI 안 부르고 모아 둠
    feeds["general"].append(_item("반도체 수출 사상 최대"))
    nb.run_once(dry_run=False)
    assert calls["select"] == 1 and len(sent) == 1


def test_tracks_are_separate_one_ai_call_each_and_saved_for_brief(offline):
    feeds, calls, sent = offline
    nb.run_once(dry_run=False)  # 초기화
    feeds["kim"] = [_item("자본시장대전환위, 새 과제 발표")]
    feeds["miri"] = [_item("미리캐피탈, 유수홀딩스 인수")]
    nb.run_once(dry_run=False)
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
