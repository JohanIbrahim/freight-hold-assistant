"""Local normalization and text report readers."""

import csv
import io
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

JOB = re.compile(r"\b[A-Z]{2}[\s/-]*\d{6}\b", re.I)
CONTAINER = re.compile(r"\b[A-Z]{4}(?:[\s-]*\d){7}\b", re.I)
DATE_IN_TEXT = re.compile(r"\b(?:\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}|\d{1,2}[ -][A-Za-z]{3,9}[ -]\d{4})\b")


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xfe\xff", b"\xff\xfe")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def header(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


def identifier(value: object) -> str:
    return re.sub(r"[\s./-]+", "", unicodedata.normalize("NFKC", str(value or "")).strip().upper())


def party_name(value: object) -> str:
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", str(value or "")).casefold())
    # Ignore punctuation, spacing and standard company suffixes only.
    compact = "".join(words)
    return re.sub(r"(?:sendirianberhad|sdnbhd|s/b|sdnberhad)$", "", compact)


def parse_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    months = {"jan": 1, "feb": 2, "mar": 3, "mac": 3, "apr": 4, "may": 5,
              "mei": 5, "jun": 6, "jul": 7, "aug": 8, "ogo": 8, "sep": 9,
              "okt": 10, "oct": 10, "nov": 11, "dis": 12, "dec": 12}
    alpha = re.fullmatch(r"(\d{1,2})[ -]([A-Za-z]{3,9})[ -](\d{4})", text)
    if alpha:
        day, month, year = alpha.groups()
        try:
            return date(int(year), months[month[:3].lower()], int(day))
        except (KeyError, ValueError):
            return None
    numeric = re.fullmatch(r"(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})(?:[ T]\d{2}:\d{2}(?::\d{2})?)?", text)
    if numeric:
        first, month, last = numeric.groups()
        year, day = (first, last) if len(first) == 4 else (last, first)
        if len(year) == 2:
            year = f"20{year}"
        if len(year) == 4:
            try:
                return date(int(year), int(month), int(day))
            except ValueError:
                pass
    return None


def decimal(value: object, *, decimal_comma: bool = False) -> Decimal | None:
    text = re.sub(r"[\s\u00a0]", "", str(value if value is not None else ""))
    if text.endswith("-"):
        text = "-" + text[:-1]
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    if "," in text and "." in text:
        decimal_comma = text.rindex(",") > text.rindex(".")
    if decimal_comma:
        text = text.replace(".", "").replace(",", ".") if "," in text else text
    elif re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?", text):
        text = text.replace(",", "")
    else:
        text = text.replace(",", ".")
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def delimited(path: Path, separator: str, first_column: str):
    """Yield original record-start line numbers, skipping print headers and totals."""
    reader = csv.reader(io.StringIO(decode_text(path.read_bytes()), newline=""), delimiter=separator)
    columns = None
    while True:
        line = reader.line_num + 1
        row = next(reader, None)
        if row is None:
            break
        if not row or not row[0].strip():
            continue
        first = header(row[0])
        if first == first_column:
            columns = [header(cell) for cell in row]
            continue
        if columns and len(row) == len(columns) and not re.match(r"(?:sub_?total|grand_total|total|page|report)(?:_|$)", first):
            yield line, dict(zip(columns, (value.strip() for value in row)))


def legacy_jobs(path: Path):
    for index, line in enumerate(decode_text(path.read_bytes()).splitlines(), 1):
        if len(line) >= 88 and JOB.fullmatch(line[:8]) and line[11] in "IE":
            yield index, {"job": line[:8], "direction": line[11], "customer": line[13:35].strip(),
                          "bl": line[35:55].strip(), "vessel": line[56:74].strip(),
                          "planned": line[74:84].strip(), "status": line[85:88]}
