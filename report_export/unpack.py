"""Распаковка скачанного отчёта: ZIP / GZ / CSV, разные кодировки и разделители."""
from __future__ import annotations

import csv
import gzip
import io
import zipfile
from pathlib import Path

ENCODINGS = ("utf-8-sig", "cp1251", "latin-1")


def _decode(raw: bytes) -> str:
    for enc in ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("Не удалось определить кодировку отчёта")


def _parse_csv(text: str) -> list[dict[str, str]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    rows = []
    for row in reader:
        clean = {(k or "").strip(): (v or "").strip() for k, v in row.items() if k is not None}
        if any(clean.values()):  # пропускаем пустые строки и «итого» без данных
            rows.append(clean)
    return rows


def read_report(path: str | Path) -> list[dict[str, str]]:
    """Возвращает строки отчёта как список словарей «колонка → значение»."""
    path = Path(path)
    raw = path.read_bytes()
    if zipfile.is_zipfile(path):
        rows: list[dict[str, str]] = []
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist()
                     if n.lower().endswith((".csv", ".tsv", ".txt")) and not n.startswith("__MACOSX")]
            if not names:
                raise ValueError(f"В архиве {path.name} нет CSV-файла")
            for name in names:
                rows.extend(_parse_csv(_decode(zf.read(name))))
        return rows
    if raw[:2] == b"\x1f\x8b":
        return _parse_csv(_decode(gzip.decompress(raw)))
    return _parse_csv(_decode(raw))
