# -*- coding: utf-8 -*-
"""Offline tests for src/memory_prices.py (인터넷 없이)."""
from datetime import date, datetime
from pathlib import Path

import pytest

from src import memory_prices as mp

D31 = date(2026, 12, 31)
# 2026-12-31~2027-01-01 기사들의 문장 꼴
A = ("31일 시장조사업체에 따르면 12월 PC용 D램 범용제품(DDR4 8Gb 1Gx8)의 평균 고정거래가격은 28달러로 지난달과 같았다. "
     "DDR5 16기가비트(Gb) 칩의 평균 고정거래가격은 지난달 51달러에서 이달 46달러로 9.8% 내렸다. "
     "다만 DDR5 16기가바이트(GB) 모듈의 평균 고정거래가격은 280달러로 전달과 같았다. "
     "낸드 범용제품(128Gb 16Gx8 MLC)의 이달 평균 고정거래가격은 24.25달러로 전달(28.17달러)보다 13.9% 떨어졌다.")
B = ("DDR5 16Gb 칩의 12월 평균 고정거래가격은 46달러(약 6만1180원)로, 전월 51달러(약 6만7830원)보다 9.8% 내렸다.\n"
     "128Gb 16Gx8 MLC의 12월 평균 고정거래가격은 24.25달러로, 11월 28.17달러보다 13.9% 낮아졌다.\n"
     "PC용 DDR4 8Gb(1Gx8) D램의 2026년 12월 평균 고정거래가격은 28달러(약 3만7240원)로 전달과 같았다.")
ALL = {"ddr5_16gb": (46.0, 51.0), "ddr4_8gb": (28.0, 28.0), "nand_128gb": (24.25, 28.17)}


@pytest.fixture
def no_seed(monkeypatch):
    monkeypatch.setattr(mp, "SEED", {})


def test_reads_real_sentence_shapes():
    assert mp.parse_article(A, "2026-12", D31) == ALL
    assert mp.parse_article(B, "2026-12", date(2027, 1, 1)) == ALL


@pytest.mark.parametrize("text, published", [
    ("12월이다. DDR5(16Gb)의 평균 현물가격은 53달러로 고정거래가격보다 높다.", D31),
    ("12월 DDR5 16GB 모듈의 평균 고정거래가격은 280달러로 전월과 같았다.", D31),
    ("12월이 지났다. 11월 DDR5 16Gb의 평균 고정거래가격은 51달러로 2% 올랐다.", D31),
    ("12월 전망. 지난달 DDR5 16Gb의 평균 고정거래가격은 51달러로 올랐다.", D31),
    ("12월 DDR5 16Gb의 평균 고정거래가격은 46달러로 전월(51달러) 대비 30% 내렸다.", D31),  # 숫자가 서로 안 맞음
    ("12월 DDR5 16Gb와 DDR4 8Gb의 평균 고정거래가격은 46달러로 내렸다.", D31),
])
def test_skips_unclear_sentences(text, published):
    assert mp.parse_article(text, "2026-12", published) == {}


def test_last_month_means_target_month_in_next_month_articles():
    text = "12월 수치가 나왔다. 지난달 DDR5 16Gb의 평균 고정거래가격은 46달러로 집계됐다."
    assert mp.parse_article(text, "2026-12", date(2027, 1, 4)) == {"ddr5_16gb": (46.0, None)}


def test_needs_two_sources_and_keeps_detailed_value():
    assert mp.agree([("가", 46.0)]) is None
    assert mp.agree([("가", 46.0), ("가", 46.0)]) is None  # 같은 언론사
    assert mp.agree([("가", 28.2), ("나", 28.17)]) == 28.17
    assert mp.agree([("가", 46.0), ("나", 46.0), ("다", 51.0), ("라", 51.0)]) is None


def test_target_month():
    assert mp.target_month(date(2027, 1, 2)) == "2026-12"
    assert mp.target_month(date(2027, 1, 29)) == "2027-01"
    assert mp.target_month(date(2027, 1, 20)) is None


def test_records_month_and_previous(no_seed, tmp_path):
    arts = [mp.Article("가", D31, A), mp.Article("나", date(2027, 1, 1), B)]
    calls = []

    def fetch(month):
        calls.append(month)
        return arts

    args = dict(now=datetime(2027, 1, 4, 6, 30, tzinfo=mp.KST), path=tmp_path / "x.db", fetch=fetch)
    line = ("**메모리 계약가** 12월, 전월 대비 · DDR5 16Gb $46 (-9.8%) · DDR4 8Gb $28 (변동 없음)"
            " · 낸드 128Gb $24.25 (-13.9%)")
    assert mp.build_brief_lines(**args) == [line]
    assert mp.build_brief_lines(**args) == [line]
    assert calls == ["2026-12"]  # 다 기록했으면 다시 찾지 않음


def test_new_month_and_failures_fall_back_to_record(tmp_path):
    def broken(month):
        raise RuntimeError("막힘")

    path = tmp_path / "x.db"
    feb = datetime(2027, 2, 1, 6, 30, tzinfo=mp.KST)
    assert "12월, 전월 대비" in mp.build_brief_lines(feb, path, broken)[0]
    text = "1월 DDR5 16Gb의 평균 고정거래가격은 50.6달러로 전월(46달러) 대비 10.0% 올랐다."
    arts = [mp.Article(s, date(2027, 1, 29), text) for s in ("가", "나")]
    line = mp.build_brief_lines(feb, path, lambda m: arts)[0]
    assert "1월, 전월 대비 · DDR5 16Gb $50.6 (+10.0%) · DDR4 8Gb(12월) $28" in line


def test_brief_places_line_and_survives_failure():
    from src.morning_brief import build_morning_brief

    fakes = dict(history_fetcher=lambda s: None, news_fetcher=lambda c: [],
                 market_report="### 시장 요약\n혼조로 마감했습니다.\n",
                 include_ideas=True, idea_section_builder=lambda: ["", "🧭 IDEAS"])
    text = build_morning_brief([], include_memory=True, memory_section_builder=lambda: ["MEMORY"], **fakes)
    assert text.index("지난밤 미국") < text.index("MEMORY") < text.index("시장 전체") < text.index("🧭 IDEAS")
    assert "메모리 계약가" not in build_morning_brief([], **fakes)

    def broken():
        raise RuntimeError("막힘")

    assert "지난밤 미국" in build_morning_brief([], include_memory=True, memory_section_builder=broken, **fakes)


def test_switch_reaches_the_workflow(monkeypatch):
    workflow = Path(mp.__file__).resolve().parent.parent / ".github" / "workflows" / "00-daily-analysis.yml"
    assert "MORNING_BRIEF_MEMORY: ${{ vars.MORNING_BRIEF_MEMORY || 'true' }}" in workflow.read_text(encoding="utf-8")
    monkeypatch.setenv("MORNING_BRIEF_MEMORY", "false")
    assert not mp.enabled()
    monkeypatch.delenv("MORNING_BRIEF_MEMORY")
    assert mp.enabled()
