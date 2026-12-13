"""Один прогон: все кампании → скачать → распаковать → дописать в таблицу."""
from __future__ import annotations

import json
import logging
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from .config import Settings
from .sinks import Sink, make_sink
from .unpack import read_report

log = logging.getLogger(__name__)

Downloader = Callable[[str, date, date], Path]


@dataclass
class RunSummary:
    period: tuple[date, date]
    added: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.failed

    def text(self) -> str:
        d1, d2 = self.period
        lines = [f"Выгрузка отчётов за {d1:%d.%m}–{d2:%d.%m}"]
        for name in sorted({*self.added, *self.failed}):
            if name in self.failed:
                lines.append(f"❌ {name}: {self.failed[name]}")
            else:
                lines.append(f"✅ {name}: добавлено {self.added[name]}, дублей пропущено {self.skipped[name]}")
        return "\n".join(lines)


def process(campaigns: list[str], period: tuple[date, date], download: Downloader, sink: Sink,
            exported_at: str | None = None) -> RunSummary:
    """Ядро без браузера — его же гоняют тесты с демо-кабинетом."""
    exported_at = exported_at or datetime.now().strftime("%Y-%m-%d %H:%M")
    summary = RunSummary(period=period)
    for campaign in campaigns:
        try:
            path = download(campaign, *period)
            rows = read_report(path)
            result = sink.append(campaign, rows, exported_at)
        except Exception as exc:  # noqa: BLE001 — одна кампания не должна валить остальные
            log.exception("Кампания «%s» не выгружена", campaign)
            summary.failed[campaign] = str(exc)[:200]
            if exc.__class__.__name__ == "NotLoggedIn":
                break
            continue
        summary.added[campaign] = result.added
        summary.skipped[campaign] = result.skipped
        log.info("«%s»: добавлено %s, дублей %s", campaign, result.added, result.skipped)
    return summary


def notify_telegram(settings: Settings, text: str) -> None:
    if not (settings.telegram_token and settings.telegram_chat_id):
        return
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
        data=json.dumps({"chat_id": settings.telegram_chat_id, "text": text}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=15).close()
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось отправить уведомление в Telegram: %s", exc)


def run(settings: Settings, campaigns: list[str] | None = None,
        period: tuple[date, date] | None = None, headless: bool | None = None) -> RunSummary:
    from .browser import _page, download_with_retries, open_context

    campaigns = campaigns or settings.campaigns
    period = period or settings.period()
    sink = make_sink(settings)
    log.info("Старт: %s кампаний, период %s — %s, вывод: %s", len(campaigns), *period, settings.output_mode)
    with open_context(settings, headless=headless) as ctx:
        page = _page(ctx)
        summary = process(
            campaigns, period,
            lambda c, d1, d2: download_with_retries(page, settings, c, d1, d2),
            sink,
        )
    log.info(summary.text())
    notify_telegram(settings, summary.text())
    return summary
