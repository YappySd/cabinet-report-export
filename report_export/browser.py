"""Работа с кабинетом через Playwright.

Скрипт не хранит и не вводит пароль. Один раз вы входите в кабинет руками
(`python -m report_export login`), Playwright сохраняет профиль браузера
в BROWSER_PROFILE_DIR, и дальше выгрузка идёт в этой же авторизованной сессии.
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, TimeoutError as PwTimeout, sync_playwright

from .config import Settings

log = logging.getLogger(__name__)


class NotLoggedIn(RuntimeError):
    pass


@contextmanager
def open_context(settings: Settings, headless: bool | None = None):
    settings.profile_dir.mkdir(parents=True, exist_ok=True)
    settings.downloads_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx: BrowserContext = pw.chromium.launch_persistent_context(
            user_data_dir=str(settings.profile_dir),
            headless=settings.headless if headless is None else headless,
            accept_downloads=True,
            downloads_path=str(settings.downloads_dir),
            locale="ru-RU",
            viewport={"width": 1280, "height": 860},
        )
        ctx.set_default_timeout(30_000)
        try:
            yield ctx
        finally:
            ctx.close()


def _page(ctx: BrowserContext) -> Page:
    return ctx.pages[0] if ctx.pages else ctx.new_page()


def is_logged_in(page: Page, settings: Settings) -> bool:
    page.goto(settings.url(settings.reports_path), wait_until="domcontentloaded")
    try:
        page.locator(settings.selectors.logged_in_marker).first.wait_for(timeout=8_000)
        return True
    except PwTimeout:
        return False


def interactive_login(settings: Settings, wait_minutes: int = 5) -> bool:
    """Открывает видимый браузер и ждёт, пока пользователь сам войдёт в кабинет."""
    with open_context(settings, headless=False) as ctx:
        page = _page(ctx)
        if is_logged_in(page, settings):
            log.info("Уже авторизованы, профиль в порядке")
            return True
        page.goto(settings.url(settings.login_path))
        log.info("Войдите в кабинет в открывшемся окне (ждём до %s мин)…", wait_minutes)
        try:
            page.locator(settings.selectors.logged_in_marker).first.wait_for(timeout=wait_minutes * 60_000)
        except PwTimeout:
            log.error("Вход не выполнен за отведённое время")
            return False
        log.info("Готово: сессия сохранена в %s", settings.profile_dir)
        return True


def _select_campaign(page: Page, selector: str, campaign: str) -> None:
    """Выбирает кампанию по видимому названию, а если не вышло — по value."""
    select = page.locator(selector)
    try:
        select.select_option(label=campaign)
    except Exception:
        select.select_option(value=campaign)


def download_report(page: Page, settings: Settings, campaign: str, date_from: date, date_to: date) -> Path:
    """Заказывает отчёт по кампании, ждёт готовности и скачивает файл."""
    s = settings.selectors
    page.goto(settings.url(settings.reports_path), wait_until="domcontentloaded")
    if page.locator(s.logged_in_marker).count() == 0:
        raise NotLoggedIn("Сессия истекла — выполните `python -m report_export login`")

    _select_campaign(page, s.campaign_select, campaign)
    page.fill(s.date_from, date_from.isoformat())
    page.fill(s.date_to, date_to.isoformat())
    page.click(s.generate_button)

    # Отчёт формируется асинхронно: ждём кнопку скачивания (страница сама обновляется).
    page.locator(s.download_link).first.wait_for(timeout=settings.report_timeout_s * 1000)
    with page.expect_download(timeout=60_000) as dl_info:
        page.locator(s.download_link).first.click()
    download = dl_info.value

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe = "".join(ch if ch.isalnum() else "_" for ch in campaign)[:40]
    target = settings.downloads_dir / f"{stamp}_{safe}_{download.suggested_filename}"
    download.save_as(target)
    log.info("Скачан отчёт «%s»: %s", campaign, target.name)
    return target


def download_with_retries(page: Page, settings: Settings, campaign: str,
                          date_from: date, date_to: date) -> Path:
    last_error: Exception | None = None
    for attempt in range(1, settings.retries + 2):
        try:
            return download_report(page, settings, campaign, date_from, date_to)
        except NotLoggedIn:
            raise
        except Exception as exc:  # noqa: BLE001 — логируем и пробуем ещё раз
            last_error = exc
            settings.logs_dir.mkdir(parents=True, exist_ok=True)
            shot = settings.logs_dir / f"error_{datetime.now():%Y%m%d-%H%M%S}_{attempt}.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:  # noqa: BLE001
                shot = None
            log.warning("«%s», попытка %s не удалась: %s%s", campaign, attempt, exc,
                        f" (скриншот: {shot})" if shot else "")
            time.sleep(min(30, 5 * attempt))
    raise RuntimeError(f"Не удалось выгрузить «{campaign}»") from last_error
