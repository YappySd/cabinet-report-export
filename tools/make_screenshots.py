"""Снимает скриншоты для README на демо-кабинете.

Запуск из корня проекта (нужен `playwright install chromium`):
    python tools/make_screenshots.py
Картинки появятся в docs/screenshots/.
"""
from __future__ import annotations

import csv
import html
import sys
import tempfile
import threading
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from demo_cabinet.server import make_server  # noqa: E402
from report_export.pipeline import process  # noqa: E402
from report_export.sinks import CsvTable, Sink  # noqa: E402

OUT = ROOT / "docs" / "screenshots"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    server = make_server(port=0, generate_delay=2.5)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    tmp = Path(tempfile.mkdtemp())

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1100, "height": 720}, accept_downloads=True, locale="ru-RU")

        page.goto(base + "/login")
        page.screenshot(path=OUT / "01-login.png")
        # Только для демо-кабинета: в реальном проекте вход делается руками командой login
        page.fill("[data-testid=login]", "demo")
        page.fill("[data-testid=password]", "demo")
        page.click("[data-testid=login-submit]")
        page.wait_for_selector("[data-testid=account-name]")
        page.screenshot(path=OUT / "02-reports.png")

        page.select_option("[data-testid=campaign-select]", label="Зимняя распродажа")
        page.click("[data-testid=generate]")
        page.wait_for_selector("[data-testid=report-status]")
        page.screenshot(path=OUT / "03-generating.png")
        page.wait_for_selector("[data-testid=download-link]", timeout=30_000)
        page.screenshot(path=OUT / "04-ready.png")

        def download(campaign, d1, d2):
            page.goto(base + "/reports")
            page.select_option("[data-testid=campaign-select]", label=campaign)
            page.fill("[data-testid=date-from]", d1.isoformat())
            page.fill("[data-testid=date-to]", d2.isoformat())
            page.click("[data-testid=generate]")
            page.wait_for_selector("[data-testid=download-link]", timeout=30_000)
            with page.expect_download() as dl:
                page.click("[data-testid=download-link]")
            target = tmp / dl.value.suggested_filename
            dl.value.save_as(target)
            return target

        today = date.today()
        out_csv = tmp / "reports.csv"
        process(["Зимняя распродажа", "Ретаргетинг"], (today - timedelta(days=3), today - timedelta(days=1)),
                download, Sink(CsvTable(out_csv), ["date", "campaign_id"]))

        with out_csv.open(encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        table = "".join("<tr>" + "".join(f"<{'th' if i == 0 else 'td'}>{html.escape(c)}</{'th' if i == 0 else 'td'}>"
                                         for c in r) + "</tr>" for i, r in enumerate(rows))
        page.set_content(f"""<style>body{{font-family:Arial,sans-serif;margin:24px}}
            table{{border-collapse:collapse;font-size:13px}}td,th{{border:1px solid #dadce0;padding:5px 8px}}
            th{{background:#f1f3f4}}</style><h3>Результат: output/reports.csv</h3><table>{table}</table>""")
        page.screenshot(path=OUT / "05-result.png", full_page=True)
        browser.close()
    server.shutdown()
    print(f"Скриншоты сохранены в {OUT}")


if __name__ == "__main__":
    main()
