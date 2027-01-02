# -*- coding: utf-8 -*-
"""Offline tests for news_alert/kcif.py (인터넷·AI·텔레그램 없이)."""

import re
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
import yaml

from news_alert import bot, kcif
from news_alert.bot import Store

ENTRY = """<li><h5 class="tit_bar">
  {kind}</h5><a href="/annual/reportView?rpt_no={no}&mn=001002&pg=1"><p>제목</p></a>
  <span>작성자</span> <span>{day}</span></li>"""
OLD = ENTRY.format(kind="국제금융속보", no=100, day="2026.12.31")
OTHER = ENTRY.format(kind="정기보고서", no=222, day="2027.01.01")
TODAY = ENTRY.format(kind="국제금융속보", no=111, day="2027.01.01")
VIEW = """<h5>국제금융속보</h5><div class="cont_area ">
<b>■ 주요 뉴스</b>: 구리 관세 15% 부과<br />
 &nbsp; ○ 캐나다산 승용차 관세 인상(25%&rarr;35%)<br /> &nbsp; ㅇ S&amp;P 전망 1,200건<br /><br />
■ 국제금융시장: 미국 주가 하락[-0.9%]<br /> &nbsp; ○ 주가: 미국 하락<br /> &nbsp; &nbsp; 유럽 약보합<br />
 ※ 뉴욕 원달러 환율 1327.4원</div><div>목록 ■ 다른 글</div>"""
LINES = {"N1": "구리에 15% 관세를 매겼습니다.", "N2": "승용차 관세를 25%에서 35%로 올렸습니다.", "V1": "없는 칸입니다."}


def fake_ai(lines=LINES, wrong=None, as_list=False):
    """다시 쓰기에는 lines 를, 대조에는 wrong({모델: 틀렸다고 할 번호들})을 뺀 나머지가 맞다고 답하는 AI."""
    def ask(prompt, model=None):
        ask.calls.append(model)
        if '"checks"' not in prompt:
            return {"lines": lines}
        ids = re.findall(r"^\[(\w+)\]$", prompt, re.M)
        checks = [{"id": i, "diff": "", "ok": i not in (wrong or {}).get(model, ())} for i in ids]
        return checks if as_list else {"checks": checks}
    ask.calls = []
    return ask


def at(hour, minute=0, day=1):  # 2027-01-01 은 금요일
    return datetime(2027, 1, day, hour, minute, tzinfo=kcif.KST).astimezone(timezone.utc)


@pytest.fixture
def site(monkeypatch, tmp_path):
    """가짜 홈페이지. site.entries 가 목록이고 site.visits 에 접속한 주소가 쌓인다."""
    class Site:
        store = Store(tmp_path / "n.db")
        entries, view, error = OTHER + OLD, VIEW, None

        def __init__(self):
            self.visits, self.sent = [], []

        def get(self, url):
            self.visits.append(url)
            if self.error:
                raise self.error
            return self.view if "reportView" in url else self.entries

        def run(self, now, ai=None, delivered=True):
            send = lambda t: self.sent.append(t) or delivered  # noqa: E731
            return kcif.run(self.store, send, ai or fake_ai(), now, ("a", "b"))

        def run_on_github(self, *times, posted_after=None, delivered=True):
            """한 번 실행으로 끝까지. times 는 볼 때마다의 시각이고, posted_after 번 기다리면 오늘 글이 올라온다."""
            waits = []

            def wait(seconds):
                waits.append(seconds)
                if len(waits) == posted_after:
                    self.entries = TODAY + OLD

            send = lambda t: self.sent.append(t) or delivered  # noqa: E731
            ok = kcif.keep_looking(self.store, send, fake_ai(), ("a", "b"), iter(times).__next__, wait)
            return ok, len(waits)

    state = Site()
    monkeypatch.setattr(kcif, "_get", state.get)
    monkeypatch.delenv("NEWS_ALERT_KCIF", raising=False)
    return state


def test_parse_sections():
    s = kcif.parse_sections(VIEW.split('">', 1)[1].split("</div>")[0])
    assert list(s) == ["주요뉴스", "국제금융시장"]
    assert s["주요뉴스"].title == "구리 관세 15% 부과"
    assert s["주요뉴스"].items == ["캐나다산 승용차 관세 인상(25%→35%)", "S&P 전망 1,200건"]
    assert s["국제금융시장"].items == ["주가: 미국 하락 / 유럽 약보합", "※ 뉴욕 원달러 환율 1327.4원"]


def test_find_report_takes_only_todays_flash():
    assert kcif.find_report(OTHER + OLD, date(2027, 1, 1)) == ""
    assert "rpt_no=111&" in kcif.find_report(OTHER + TODAY + OLD, date(2027, 1, 1))


def test_sends_once_then_stops_visiting(site):
    assert site.run(at(8, 10))  # 아직 안 올라옴: 목록만 봄
    assert len(site.visits) == 1 and site.sent == []
    site.entries = TODAY + OLD
    assert site.run(at(8, 25))
    site.run(at(8, 40)), site.run(at(15))
    assert len(site.visits) == 3 and len(site.sent) == 1
    text = site.sent[0]
    assert LINES["N1"] in text and "1327.4원" in text and "미국 주가 하락[-0.9%]" in text
    assert "없는 칸" not in text and "rpt_no=111" in text and "1/1(금)" in text


def test_visits_only_in_posting_hours(site):
    site.run(at(7, 55)), site.run(at(8, 30, day=3))  # 이른 시각, 일요일
    assert site.visits == []
    site.run(at(9, 25)), site.run(at(9, 40)), site.run(at(20))  # 시간대가 지나면 마지막 한 번만
    assert len(site.visits) == 1 and site.sent == []


def test_late_start_still_delivers_today(site):
    site.entries = TODAY
    site.run(at(13))
    assert len(site.sent) == 1


def test_invented_number_falls_back_to_original(site):
    site.entries = TODAY
    site.run(at(9), fake_ai(lines={**LINES, "N1": "구리에 50% 관세를 매겼습니다."}))
    assert "50%" not in site.sent[0] and "• 구리 관세 15% 부과" in site.sent[0] and LINES["N2"] in site.sent[0]


@pytest.mark.parametrize("model", ["a", "b"])
def test_line_rejected_by_either_model_falls_back_to_original(site, model):
    site.entries = TODAY
    ai = fake_ai(lines={**LINES, "N1": "중국산 구리에 15% 관세를 매겼습니다."}, wrong={model: ["N1"]})
    site.run(at(9), ai)
    assert "중국산" not in site.sent[0] and "• 구리 관세 15% 부과" in site.sent[0]
    assert LINES["N2"] in site.sent[0]
    assert ai.calls == [None, "a", "b"]


def test_bare_list_answer_is_understood(site):
    site.entries = TODAY
    site.run(at(9), fake_ai(as_list=True))
    assert LINES["N1"] in site.sent[0]


@pytest.mark.parametrize("answer", [RuntimeError("503"), [], {"lines": None}, {"lines": {"N9": "없는 줄"}}])
def test_useless_ai_answer_sends_original(site, answer):
    def ai(prompt, model=None):
        if isinstance(answer, Exception):
            raise answer
        return answer
    site.entries = TODAY
    assert site.run(at(9), ai)
    assert "• 구리 관세 15% 부과" in site.sent[0] and "S&amp;P 전망 1,200건" in site.sent[0]


def test_long_text_fits_one_message():
    long = "가" * 900
    sections = {n: kcif.Section(long, [long] * 20) for n in (kcif.NEWS, kcif.VIEWS, kcif.MARKET)}
    letter = kcif.Letter(date(2027, 1, 1), sections, "https://example.com")
    assert len(kcif.compose(letter, {"N1": long})) < 4096


def test_failed_delivery_is_retried(site):
    site.entries = TODAY
    assert not site.run(at(9, 10), delivered=False)
    assert site.run(at(9, 25)) and len(site.sent) == 2


def test_blocked_site_retries_then_notifies_once(site):
    site.error = RuntimeError("403")
    assert not site.run(at(8, 10)) and site.sent == []
    assert not site.run(at(9, 25))
    site.run(at(9, 40))
    assert len(site.visits) == 2 and len(site.sent) == 1 and "가져오지 못했어요" in site.sent[0]


def test_changed_body_notifies_once(site):
    site.entries, site.view = TODAY, "<p>새 디자인</p>"
    assert not site.run(at(8, 10))
    site.run(at(8, 25))
    assert len(site.sent) == 1 and "형식이 바뀌어" in site.sent[0]


def test_can_be_turned_off(site, monkeypatch):
    monkeypatch.setenv("NEWS_ALERT_KCIF", "false")
    assert site.run(at(8, 30)) and site.visits == []


# ---------------------------------------------------------------- GitHub Actions 에서 한 번 실행
MORNING = [at(8, 31), at(8, 41), at(8, 51), at(9, 1), at(9, 11), at(9, 21)]


def test_github_run_waits_for_a_late_report(site):
    assert site.run_on_github(*MORNING, posted_after=2) == (True, 2)
    assert len(site.sent) == 1 and LINES["N1"] in site.sent[0]


def test_github_run_ends_quietly_when_nothing_is_posted(site):
    assert site.run_on_github(*MORNING) == (True, 5)
    assert site.sent == []


def test_github_run_reports_a_blocked_site_once(site):
    site.error = RuntimeError("403")
    assert site.run_on_github(*MORNING) == (False, 5)
    assert len(site.sent) == 1 and "가져오지 못했어요" in site.sent[0]


def test_github_run_gives_up_when_telegram_keeps_failing(site):
    site.entries = TODAY
    assert site.run_on_github(*MORNING, delivered=False) == (False, 5)


@pytest.mark.parametrize("when", [at(13), at(7, 55), at(8, 30, day=3)])  # 늦은 수동 실행, 이른 시각, 일요일
def test_github_run_outside_the_morning_does_not_wait(site, when):
    site.entries = TODAY
    assert site.run_on_github(when) == (True, 0)
    assert len(site.sent) == (1 if when == at(13) else 0)


@pytest.mark.parametrize("ok, code", [(True, 0), (False, 1)])
def test_main_passes_the_bot_parts_and_exits_with_the_result(monkeypatch, ok, code):
    seen = []
    monkeypatch.setattr(kcif, "keep_looking", lambda *args: seen.extend(args) or ok)
    monkeypatch.setattr("sys.argv", ["kcif"])
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    with pytest.raises(SystemExit) as done:
        kcif.main()
    store, send, llm_json, models = seen
    assert done.value.code == code and store.get_meta("kcif_done_day") is None
    assert send.__self__.dry_run is False and llm_json is bot.llm_json and len(set(models)) == 2


def test_workflow_has_what_the_run_needs():
    path = Path(kcif.__file__).resolve().parent.parent / ".github" / "workflows" / "kcif-daily.yml"
    flow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert set(flow["on"]) == {"workflow_dispatch"}  # 시각은 cron-job.org 가 맞춤 (GitHub 예약은 늦음)
    # 가장 이른 8시에 시작해도 마지막 확인까지 기다릴 수 있어야 함
    longest = (kcif.CHECK_UNTIL.hour * 60 + kcif.CHECK_UNTIL.minute) - kcif.CHECK_FROM.hour * 60 + kcif.LOOK_AGAIN // 60
    for job in flow["jobs"].values():
        step = job["steps"][-1]
        assert step["run"].strip() == "python -m news_alert.kcif" and job["environment"] == "STOCK_LIST"
        assert {"GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"} <= set(step["env"])
        assert int(job["timeout-minutes"]) > longest


def test_workflow_moves_to_another_server_only_when_it_cannot_connect():
    path = Path(kcif.__file__).resolve().parent.parent / ".github" / "workflows" / "kcif-daily.yml"
    jobs = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["jobs"]
    names = list(jobs)
    assert len(names) == 3 and "needs" not in jobs[names[0]]
    for before, after in zip(names, names[1:]):
        # 앞 서버가 '넘김'을 남겼을 때만 이어받는다. 보냈거나 실패했으면 실행되지 않아 두 번 오지 않는다
        assert jobs[before]["outputs"] == {"next": "${{ steps.connect.outputs.next }}"}
        assert (jobs[after]["needs"], jobs[after]["if"]) == (before, f"needs.{before}.outputs.next == 'yes'")
    for job in jobs.values():
        connect, *rest = job["steps"]
        assert connect["id"] == "connect" and f'"$GITHUB_JOB" != {names[-1]} ]' in connect["run"]
        assert {s["if"] for s in rest} == {"steps.connect.outputs.next != 'yes'"}
