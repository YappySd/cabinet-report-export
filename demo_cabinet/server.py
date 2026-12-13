"""Демо-кабинет рекламодателя для показа скрипта без чужих аккаунтов.

Имитирует типичный кабинет (как отчёты Amazon Ads, Rozetka, Prom):
вход по логину и паролю, страница отчётов, асинхронная генерация отчёта
и скачивание ZIP-архива с CSV внутри.

Запуск:  python -m demo_cabinet  (по умолчанию http://127.0.0.1:8765)
Вход:    demo / demo
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import random
import secrets
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DEMO_LOGIN = "demo"
DEMO_PASSWORD = "demo"
ACCOUNT_NAME = "Demo Store UA"

CAMPAIGNS = {
    "C-1001": "Зимняя распродажа",
    "C-1002": "Бренд — поиск",
    "C-1003": "Аксессуары для смартфонов",
    "C-1004": "Ретаргетинг",
}

REPORT_COLUMNS = [
    "date",
    "campaign_id",
    "impressions",
    "clicks",
    "ctr",
    "spend",
    "orders",
    "sales",
    "acos",
]


@dataclass
class Job:
    id: str
    campaign_id: str
    date_from: date
    date_to: date
    created: float = field(default_factory=time.monotonic)

    def ready(self, delay: float) -> bool:
        return time.monotonic() - self.created >= delay


class State:
    def __init__(self, generate_delay: float) -> None:
        self.generate_delay = generate_delay
        self.sessions: set[str] = set()
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()


def build_report_rows(campaign_id: str, date_from: date, date_to: date) -> list[dict]:
    """Детерминированные данные: один и тот же день кампании всегда даёт те же цифры."""
    rows = []
    day = date_from
    while day <= date_to:
        seed = int(hashlib.sha1(f"{campaign_id}:{day}".encode()).hexdigest()[:8], 16)
        rnd = random.Random(seed)
        impressions = rnd.randint(800, 12000)
        clicks = max(1, int(impressions * rnd.uniform(0.004, 0.03)))
        spend = round(clicks * rnd.uniform(1.8, 6.5), 2)
        orders = rnd.randint(0, max(1, clicks // 12))
        sales = round(orders * rnd.uniform(250, 1400), 2)
        rows.append(
            {
                "date": day.isoformat(),
                "campaign_id": campaign_id,
                "impressions": impressions,
                "clicks": clicks,
                "ctr": f"{clicks / impressions:.4f}",
                "spend": f"{spend:.2f}",
                "orders": orders,
                "sales": f"{sales:.2f}",
                "acos": f"{(spend / sales) if sales else 0:.4f}",
            }
        )
        day += timedelta(days=1)
    return rows


def build_report_zip(job: Job) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=REPORT_COLUMNS)
    writer.writeheader()
    writer.writerows(build_report_rows(job.campaign_id, job.date_from, job.date_to))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        # UTF-8 с BOM, как часто отдают кабинеты под Excel
        zf.writestr(f"report_{job.campaign_id}_{job.date_from}_{job.date_to}.csv",
                    "﻿" + buf.getvalue())
    return out.getvalue()


PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{refresh}<title>{title} · Демо-кабинет</title>
<style>
 body{{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#f4f6fa;color:#1d2433}}
 header{{background:#14213d;color:#fff;padding:14px 28px;display:flex;justify-content:space-between;align-items:center}}
 header b{{font-size:18px}} main{{max-width:820px;margin:32px auto;padding:0 16px}}
 .card{{background:#fff;border-radius:12px;padding:24px;box-shadow:0 2px 10px rgba(20,33,61,.08);margin-bottom:20px}}
 label{{display:block;font-size:13px;color:#5b6478;margin:12px 0 4px}}
 input,select{{width:100%;padding:9px 10px;border:1px solid #cfd5e2;border-radius:8px;font-size:14px;box-sizing:border-box}}
 .row{{display:flex;gap:12px}} .row>div{{flex:1}}
 button,.btn{{margin-top:18px;background:#fca311;color:#14213d;border:0;border-radius:8px;padding:10px 18px;
   font-weight:600;font-size:14px;cursor:pointer;text-decoration:none;display:inline-block}}
 table{{width:100%;border-collapse:collapse;font-size:14px}} td,th{{padding:8px;border-bottom:1px solid #eef1f6;text-align:left}}
 .muted{{color:#5b6478}} .ok{{color:#1a7f37;font-weight:600}} .wait{{color:#b06d00;font-weight:600}}
 .err{{color:#b42318}}
</style></head><body>
<header><b>📊 Демо-кабинет рекламодателя</b>{account}</header>
<main>{body}</main></body></html>"""


def render(title: str, body: str, logged_in: bool, refresh: int | None = None) -> bytes:
    account = (f'<span data-testid="account-name">{html.escape(ACCOUNT_NAME)} · '
               f'<a href="/logout" style="color:#fca311">выйти</a></span>') if logged_in else ""
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return PAGE.format(title=html.escape(title), body=body, account=account, refresh=meta).encode()


def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        server_version = "DemoCabinet/1.0"

        def log_message(self, fmt, *args):  # тише в консоли
            pass

        # --- helpers -------------------------------------------------------
        def _session(self) -> str | None:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            token = cookie.get("session")
            if token and token.value in state.sessions:
                return token.value
            return None

        def _send(self, body: bytes, status=HTTPStatus.OK, ctype="text/html; charset=utf-8",
                  headers: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, location: str, headers: dict | None = None):
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()

        def _form(self) -> dict[str, str]:
            length = int(self.headers.get("Content-Length", 0))
            data = parse_qs(self.rfile.read(length).decode())
            return {k: v[0] for k, v in data.items()}

        # --- routes --------------------------------------------------------
        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/reports"):
                return self.reports_page()
            if path == "/login":
                return self.login_page()
            if path == "/logout":
                return self._redirect("/login", {"Set-Cookie": "session=; Max-Age=0; Path=/"})
            if path.startswith("/reports/job/"):
                return self.job_page(path.rsplit("/", 1)[-1])
            if path.startswith("/reports/download/"):
                return self.download(path.rsplit("/", 1)[-1])
            self._send(b"Not found", HTTPStatus.NOT_FOUND, "text/plain")

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/login":
                return self.login_submit()
            if path == "/reports/generate":
                return self.generate()
            self._send(b"Not found", HTTPStatus.NOT_FOUND, "text/plain")

        def login_page(self, error: str = ""):
            err = f'<p class="err" data-testid="login-error">{error}</p>' if error else ""
            body = f"""<div class="card" style="max-width:380px;margin:40px auto">
<h2>Вход в кабинет</h2>{err}
<form method="post" action="/login">
<label>Логин</label><input name="login" data-testid="login" autocomplete="username">
<label>Пароль</label><input name="password" type="password" data-testid="password" autocomplete="current-password">
<button type="submit" data-testid="login-submit">Войти</button>
<p class="muted" style="font-size:13px">Демо-доступ: demo / demo</p>
</form></div>"""
            self._send(render("Вход", body, False))

        def login_submit(self):
            form = self._form()
            if form.get("login") == DEMO_LOGIN and form.get("password") == DEMO_PASSWORD:
                token = secrets.token_urlsafe(16)
                with state.lock:
                    state.sessions.add(token)
                return self._redirect("/reports", {
                    "Set-Cookie": f"session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"})
            self.login_page("Неверный логин или пароль")

        def reports_page(self):
            if not self._session():
                return self._redirect("/login")
            today = date.today()
            options = "".join(f'<option value="{cid}">{html.escape(name)}</option>'
                              for cid, name in CAMPAIGNS.items())
            with state.lock:
                jobs = sorted(state.jobs.values(), key=lambda j: j.created, reverse=True)[:8]
            rows = "".join(
                f"<tr><td>{html.escape(CAMPAIGNS[j.campaign_id])}</td><td>{j.date_from} — {j.date_to}</td>"
                f"<td>{'<span class=ok>Готов</span>' if j.ready(state.generate_delay) else '<span class=wait>В обработке</span>'}</td>"
                f"<td><a href='/reports/job/{j.id}'>открыть</a></td></tr>" for j in jobs
            ) or '<tr><td colspan="4" class="muted">Отчётов пока нет</td></tr>'
            body = f"""<div class="card"><h2>Отчёты по рекламным кампаниям</h2>
<form method="post" action="/reports/generate">
<label>Кампания</label><select name="campaign" data-testid="campaign-select">{options}</select>
<div class="row"><div><label>С</label><input type="date" name="date_from" data-testid="date-from"
 value="{today - timedelta(days=7)}"></div>
<div><label>По</label><input type="date" name="date_to" data-testid="date-to" value="{today - timedelta(days=1)}"></div></div>
<button type="submit" data-testid="generate">Сформировать отчёт</button>
</form></div>
<div class="card"><h3>Последние запросы</h3><table>
<tr><th>Кампания</th><th>Период</th><th>Статус</th><th></th></tr>{rows}</table></div>"""
            self._send(render("Отчёты", body, True))

        def generate(self):
            if not self._session():
                return self._redirect("/login")
            form = self._form()
            cid = form.get("campaign", "")
            try:
                d_from = date.fromisoformat(form.get("date_from", ""))
                d_to = date.fromisoformat(form.get("date_to", ""))
            except ValueError:
                return self._send(b"Bad dates", HTTPStatus.BAD_REQUEST, "text/plain")
            if cid not in CAMPAIGNS or d_from > d_to or (d_to - d_from).days > 92:
                return self._send(b"Bad request", HTTPStatus.BAD_REQUEST, "text/plain")
            job = Job(id=secrets.token_hex(6), campaign_id=cid, date_from=d_from, date_to=d_to)
            with state.lock:
                state.jobs[job.id] = job
            self._redirect(f"/reports/job/{job.id}")

        def job_page(self, job_id: str):
            if not self._session():
                return self._redirect("/login")
            job = state.jobs.get(job_id)
            if not job:
                return self._send(b"Not found", HTTPStatus.NOT_FOUND, "text/plain")
            name = html.escape(CAMPAIGNS[job.campaign_id])
            if job.ready(state.generate_delay):
                status = ('<p class="ok" data-testid="report-status">Отчёт готов</p>'
                          f'<a class="btn" data-testid="download-link" href="/reports/download/{job.id}">'
                          'Скачать ZIP</a>')
                refresh = None
            else:
                status = ('<p class="wait" data-testid="report-status">Отчёт формируется… '
                          'страница обновится сама</p>')
                refresh = 1
            body = (f'<div class="card"><h2>{name}</h2><p class="muted">Период: {job.date_from} — '
                    f'{job.date_to}</p>{status}<p><a href="/reports">← ко всем отчётам</a></p></div>')
            self._send(render("Отчёт", body, True, refresh))

        def download(self, job_id: str):
            if not self._session():
                return self._redirect("/login")
            job = state.jobs.get(job_id)
            if not job or not job.ready(state.generate_delay):
                return self._send(b"Not ready", HTTPStatus.NOT_FOUND, "text/plain")
            data = build_report_zip(job)
            self._send(data, ctype="application/zip", headers={
                "Content-Disposition": f'attachment; filename="report_{job.campaign_id}_{job.date_to}.zip"'})

    return Handler


def make_server(host: str = "127.0.0.1", port: int = 8765, generate_delay: float = 3.0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(State(generate_delay)))


def main() -> None:
    parser = argparse.ArgumentParser(description="Демо-кабинет для показа выгрузки отчётов")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--delay", type=float, default=3.0, help="секунд на «формирование» отчёта")
    args = parser.parse_args()
    server = make_server(args.host, args.port, args.delay)
    print(f"Демо-кабинет: http://{args.host}:{args.port}  (вход demo / demo)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
