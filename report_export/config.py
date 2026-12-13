"""Настройки: секреты и пути — в .env, кампании и селекторы — в config.toml."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


@dataclass
class Selectors:
    logged_in_marker: str
    campaign_select: str
    date_from: str
    date_to: str
    generate_button: str
    download_link: str


@dataclass
class Settings:
    base_url: str
    login_path: str
    reports_path: str
    selectors: Selectors
    campaigns: list[str]
    period_days: int
    key_columns: list[str]
    output_mode: str
    csv_path: Path
    schedule_weekday: int
    schedule_time: str
    profile_dir: Path
    downloads_dir: Path
    logs_dir: Path
    headless: bool
    report_timeout_s: int
    retries: int
    google_credentials: Path | None = None
    google_sheet_id: str | None = None
    google_worksheet: str = "Отчёты"
    telegram_token: str | None = None
    telegram_chat_id: str | None = None
    extra: dict = field(default_factory=dict)

    def url(self, path: str) -> str:
        return self.base_url.rstrip("/") + path

    def period(self, today: date | None = None) -> tuple[date, date]:
        """Последние N полных дней: с (сегодня − N) по вчера."""
        today = today or date.today()
        return today - timedelta(days=self.period_days), today - timedelta(days=1)


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "да"}


def load_settings(config_path: str | Path = "config.toml", env_path: str | Path = ".env") -> Settings:
    load_dotenv(env_path)
    with open(config_path, "rb") as f:
        cfg = tomllib.load(f)

    cab, sel, rep, out, sch = (cfg.get(k, {}) for k in ("cabinet", "selectors", "report", "output", "schedule"))
    weekday = str(sch.get("weekday", "mon")).lower()[:3]
    if weekday not in WEEKDAYS:
        raise ValueError(f"schedule.weekday: ожидается mon..sun, получено {sch.get('weekday')!r}")

    mode = os.getenv("OUTPUT_MODE") or out.get("mode", "csv")
    if mode not in {"csv", "sheets"}:
        raise ValueError("output.mode должен быть 'csv' или 'sheets'")

    creds = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE")
    return Settings(
        base_url=os.getenv("CABINET_URL") or cab.get("base_url", "http://127.0.0.1:8765"),
        login_path=cab.get("login_path", "/login"),
        reports_path=cab.get("reports_path", "/reports"),
        selectors=Selectors(**sel),
        campaigns=list(rep.get("campaigns", [])),
        period_days=int(rep.get("period_days", 7)),
        key_columns=list(rep.get("key_columns", [])),
        output_mode=mode,
        csv_path=Path(out.get("csv_path", "output/reports.csv")),
        schedule_weekday=WEEKDAYS[weekday],
        schedule_time=str(sch.get("time", "09:00")),
        profile_dir=Path(os.getenv("BROWSER_PROFILE_DIR", ".browser-profile")),
        downloads_dir=Path(os.getenv("DOWNLOADS_DIR", "downloads")),
        logs_dir=Path(os.getenv("LOGS_DIR", "logs")),
        headless=_bool(os.getenv("HEADLESS"), True),
        report_timeout_s=int(rep.get("timeout_seconds", 120)),
        retries=int(rep.get("retries", 2)),
        google_credentials=Path(creds) if creds else None,
        google_sheet_id=os.getenv("GOOGLE_SHEET_ID") or None,
        google_worksheet=os.getenv("GOOGLE_WORKSHEET") or out.get("worksheet", "Отчёты"),
        telegram_token=os.getenv("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID") or None,
    )
