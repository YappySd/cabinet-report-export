"""Куда пишем строки: CSV-файл или Google Таблица. Дубли отсекаются по ключу строки."""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

SERVICE_COLUMNS = ["exported_at", "campaign"]
KEY_COLUMN = "row_key"


def row_key(campaign: str, row: dict[str, str], key_columns: list[str]) -> str:
    """Ключ строки: кампания + ключевые колонки (или вся строка, если они не заданы)."""
    cols = key_columns or sorted(row)
    payload = "\x1f".join([campaign, *(f"{c}={row.get(c, '')}" for c in cols)])
    return hashlib.sha1(payload.encode()).hexdigest()[:16]


@dataclass
class AppendResult:
    added: int
    skipped: int


class Table(Protocol):
    def header(self) -> list[str]: ...
    def set_header(self, columns: list[str]) -> None: ...
    def column_values(self, name: str) -> list[str]: ...
    def append_rows(self, rows: list[list[str]]) -> None: ...


class Sink:
    """Общая логика для любой таблицы: шапка, ключи, отсев дублей."""

    def __init__(self, table: Table, key_columns: list[str]):
        self.table = table
        self.key_columns = key_columns
        self._keys: set[str] | None = None

    def _ensure_header(self, report_columns: list[str]) -> list[str]:
        header = self.table.header()
        if not header:
            header = SERVICE_COLUMNS + report_columns + [KEY_COLUMN]
            self.table.set_header(header)
            return header
        missing = [c for c in report_columns if c not in header]
        if missing:
            # Кабинет добавил колонки — дописываем их в конец шапки, старые строки не трогаем.
            header = header + missing
            self.table.set_header(header)
        return header

    def existing_keys(self) -> set[str]:
        if self._keys is None:
            self._keys = set(self.table.column_values(KEY_COLUMN))
        return self._keys

    def append(self, campaign: str, rows: list[dict[str, str]], exported_at: str) -> AppendResult:
        if not rows:
            return AppendResult(0, 0)
        report_columns = list(dict.fromkeys(col for row in rows for col in row))
        header = self._ensure_header(report_columns)
        keys = self.existing_keys()
        new_rows, skipped = [], 0
        for row in rows:
            key = row_key(campaign, row, self.key_columns)
            if key in keys:
                skipped += 1
                continue
            keys.add(key)
            values = {**row, "exported_at": exported_at, "campaign": campaign, KEY_COLUMN: key}
            new_rows.append([str(values.get(col, "")) for col in header])
        if new_rows:
            self.table.append_rows(new_rows)
        return AppendResult(len(new_rows), skipped)


# --- CSV -----------------------------------------------------------------------

class CsvTable:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _read(self) -> list[list[str]]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.reader(f))

    def header(self) -> list[str]:
        data = self._read()
        return data[0] if data else []

    def set_header(self, columns: list[str]) -> None:
        data = self._read()
        body = data[1:] if data else []
        old = data[0] if data else []
        remapped = [[dict(zip(old, r)).get(c, "") for c in columns] for r in body]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([columns, *remapped])

    def column_values(self, name: str) -> list[str]:
        data = self._read()
        if not data or name not in data[0]:
            return []
        idx = data[0].index(name)
        return [r[idx] for r in data[1:] if len(r) > idx]

    def append_rows(self, rows: list[list[str]]) -> None:
        with self.path.open("a", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)


# --- Google Sheets ---------------------------------------------------------------

class SheetsTable:
    """Обёртка над листом gspread. Лист создаётся, если его нет."""

    def __init__(self, worksheet):
        self.ws = worksheet

    @classmethod
    def open(cls, credentials_file: Path, sheet_id: str, worksheet: str) -> "SheetsTable":
        import gspread  # импорт здесь, чтобы CSV-режим работал без Google-зависимостей

        client = gspread.service_account(filename=str(credentials_file))
        book = client.open_by_key(sheet_id)
        try:
            ws = book.worksheet(worksheet)
        except gspread.WorksheetNotFound:
            ws = book.add_worksheet(title=worksheet, rows=1000, cols=26)
        return cls(ws)

    def header(self) -> list[str]:
        return [c for c in self.ws.row_values(1) if c]

    def set_header(self, columns: list[str]) -> None:
        old = self.header()
        if old and old != columns[: len(old)]:
            raise ValueError("Колонки в таблице переставлены вручную — поправьте шапку листа")
        self.ws.update(range_name="A1", values=[columns])

    def column_values(self, name: str) -> list[str]:
        header = self.header()
        if name not in header:
            return []
        return self.ws.col_values(header.index(name) + 1)[1:]

    def append_rows(self, rows: list[list[str]]) -> None:
        self.ws.append_rows(rows, value_input_option="USER_ENTERED")


def make_sink(settings) -> Sink:
    if settings.output_mode == "sheets":
        if not (settings.google_credentials and settings.google_sheet_id):
            raise ValueError("Для режима sheets заполните GOOGLE_SERVICE_ACCOUNT_FILE и GOOGLE_SHEET_ID в .env")
        table = SheetsTable.open(settings.google_credentials, settings.google_sheet_id, settings.google_worksheet)
    else:
        table = CsvTable(settings.csv_path)
    return Sink(table, settings.key_columns)
