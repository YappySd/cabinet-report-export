"""Тесты без браузера: демо-кабинет + распаковка + запись без дублей."""
from __future__ import annotations

import http.cookiejar
import re
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path

import pytest

from demo_cabinet.server import CAMPAIGNS, make_server
from report_export.__main__ import next_run
from report_export.pipeline import process
from report_export.sinks import KEY_COLUMN, CsvTable, Sink, SheetsTable
from report_export.unpack import read_report

PERIOD = (date(2026, 12, 7), date(2026, 12, 13))


@pytest.fixture()
def cabinet():
    server = make_server(port=0, generate_delay=0.3)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


class HttpDownloader:
    """Тот же сценарий, что делает Playwright, но через HTTP — чтобы проверить кабинет и конвейер."""

    def __init__(self, base: str, tmp: Path):
        self.base, self.tmp = base, tmp
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self._post("/login", login="demo", password="demo")

    def _post(self, path, **form):
        return self.opener.open(self.base + path, urllib.parse.urlencode(form).encode())

    def __call__(self, campaign: str, d1: date, d2: date) -> Path:
        cid = next(k for k, v in CAMPAIGNS.items() if v == campaign)
        job_url = self._post("/reports/generate", campaign=cid,
                             date_from=d1.isoformat(), date_to=d2.isoformat()).geturl()
        for _ in range(50):
            page = self.opener.open(job_url).read().decode()
            m = re.search(r'data-testid="download-link" href="([^"]+)"', page)
            if m:
                break
            time.sleep(0.1)
        else:
            raise TimeoutError("отчёт не сформировался")
        target = self.tmp / f"{cid}.zip"
        target.write_bytes(self.opener.open(self.base + m.group(1)).read())
        return target


def test_login_required(cabinet):
    resp = urllib.request.urlopen(cabinet + "/reports")
    assert resp.geturl().endswith("/login")


def test_download_is_zip_with_csv(cabinet, tmp_path):
    path = HttpDownloader(cabinet, tmp_path)("Ретаргетинг", *PERIOD)
    assert zipfile.is_zipfile(path)
    rows = read_report(path)
    assert len(rows) == 7
    assert rows[0]["date"] == "2026-12-07" and rows[0]["campaign_id"] == "C-1004"


def test_pipeline_csv_no_duplicates(cabinet, tmp_path):
    out = tmp_path / "reports.csv"
    download = HttpDownloader(cabinet, tmp_path)
    campaigns = list(CAMPAIGNS.values())

    first = process(campaigns, PERIOD, download, Sink(CsvTable(out), ["date", "campaign_id"]), "2026-12-14 09:00")
    assert first.ok and sum(first.added.values()) == 28

    # Повторный прогон с пересекающимся периодом: старые дни — дубли, новый день добавится
    second = process(campaigns, (date(2026, 12, 8), date(2026, 12, 14)), download,
                     Sink(CsvTable(out), ["date", "campaign_id"]), "2026-12-15 09:00")
    assert sum(second.added.values()) == 4
    assert sum(second.skipped.values()) == 24

    table = CsvTable(out)
    keys = table.column_values(KEY_COLUMN)
    assert len(keys) == 32 == len(set(keys))
    assert table.header()[:2] == ["exported_at", "campaign"]


def test_failed_campaign_does_not_stop_others(tmp_path):
    def flaky(campaign, d1, d2):
        if campaign == "B":
            raise RuntimeError("кабинет не ответил")
        p = tmp_path / f"{campaign}.csv"
        p.write_text("date,value\n2026-12-01,1\n", encoding="utf-8")
        return p

    summary = process(["A", "B", "C"], PERIOD, flaky, Sink(CsvTable(tmp_path / "o.csv"), []))
    assert summary.added == {"A": 1, "C": 1}
    assert "B" in summary.failed and not summary.ok


def test_unpack_cp1251_semicolon(tmp_path):
    p = tmp_path / "r.csv"
    p.write_bytes("Дата;Кампания;Клики\n01.12.2026;Тест;5\n\n".encode("cp1251"))
    assert read_report(p) == [{"Дата": "01.12.2026", "Кампания": "Тест", "Клики": "5"}]


class FakeWorksheet:
    """Минимальная замена листа gspread."""

    def __init__(self):
        self.cells: list[list[str]] = []

    def row_values(self, n):
        return list(self.cells[n - 1]) if len(self.cells) >= n else []

    def update(self, range_name, values):
        assert range_name == "A1"
        if self.cells:
            self.cells[0] = list(values[0])
        else:
            self.cells.append(list(values[0]))

    def col_values(self, n):
        return [r[n - 1] if len(r) >= n else "" for r in self.cells]

    def append_rows(self, rows, value_input_option=None):
        self.cells.extend(list(r) for r in rows)


def test_sheets_sink_dedup_and_new_columns():
    ws = FakeWorksheet()
    sink = Sink(SheetsTable(ws), ["date"])
    sink.append("Кампания", [{"date": "2026-12-01", "clicks": "5"}], "t1")
    res = Sink(SheetsTable(ws), ["date"]).append(
        "Кампания", [{"date": "2026-12-01", "clicks": "5"}, {"date": "2026-12-02", "clicks": "7", "orders": "1"}], "t2")
    assert (res.added, res.skipped) == (1, 1)
    assert ws.cells[0] == ["exported_at", "campaign", "date", "clicks", KEY_COLUMN, "orders"]
    assert ws.cells[2][-1] == "1"


def test_next_run_weekly():
    monday_9 = next_run(datetime(2026, 12, 13, 12, 0), 0, "09:00")  # воскресенье → понедельник
    assert monday_9 == datetime(2026, 12, 14, 9, 0)
    assert next_run(datetime(2026, 12, 14, 9, 30), 0, "09:00") == datetime(2026, 12, 21, 9, 0)
