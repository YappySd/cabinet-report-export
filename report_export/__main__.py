"""Командная строка.

  python -m report_export login        — один раз войти в кабинет руками
  python -m report_export run          — выгрузить отчёты сейчас
  python -m report_export schedule     — работать постоянно, запуск раз в неделю
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler

from .config import load_settings


def setup_logging(logs_dir) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in (logging.StreamHandler(sys.stdout),
                    RotatingFileHandler(logs_dir / "report_export.log", maxBytes=2_000_000,
                                        backupCount=3, encoding="utf-8")):
        handler.setFormatter(fmt)
        root.addHandler(handler)


def next_run(now: datetime, weekday: int, hhmm: str) -> datetime:
    hour, minute = (int(x) for x in hhmm.split(":"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    candidate += timedelta(days=(weekday - now.weekday()) % 7)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="report_export", description="Выгрузка отчётов из кабинета в таблицу")
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--env", default=".env")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="открыть браузер и войти в кабинет вручную")

    run_p = sub.add_parser("run", help="выгрузить отчёты сейчас")
    run_p.add_argument("--campaign", action="append", help="только эта кампания (можно несколько раз)")
    run_p.add_argument("--from", dest="date_from", type=date.fromisoformat, help="ГГГГ-ММ-ДД")
    run_p.add_argument("--to", dest="date_to", type=date.fromisoformat, help="ГГГГ-ММ-ДД")
    run_p.add_argument("--headed", action="store_true", help="показать окно браузера")

    sub.add_parser("schedule", help="запускаться по расписанию из config.toml")

    args = parser.parse_args(argv)
    settings = load_settings(args.config, args.env)
    setup_logging(settings.logs_dir)
    log = logging.getLogger("report_export")

    if args.command == "login":
        from .browser import interactive_login
        return 0 if interactive_login(settings) else 1

    from .pipeline import run

    if args.command == "run":
        period = None
        if args.date_from or args.date_to:
            default_from, default_to = settings.period()
            period = (args.date_from or default_from, args.date_to or default_to)
        summary = run(settings, args.campaign, period, headless=False if args.headed else None)
        return 0 if summary.ok else 2

    # schedule
    while True:
        when = next_run(datetime.now(), settings.schedule_weekday, settings.schedule_time)
        log.info("Следующий запуск: %s", when.strftime("%a %d.%m %H:%M"))
        while datetime.now() < when:
            time.sleep(min(300, max(1, (when - datetime.now()).total_seconds())))
        try:
            run(settings)
        except Exception:  # noqa: BLE001 — планировщик не должен падать
            log.exception("Прогон завершился ошибкой, ждём следующего")


if __name__ == "__main__":
    raise SystemExit(main())
