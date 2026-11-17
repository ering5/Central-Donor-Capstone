"""Reading .csv, .xlsx and .xls files into plain rows of cells."""

import csv
import io
import os
from datetime import date, datetime

from .constants import HEADER_SCAN_ROWS, MAX_FILE_BYTES, MAX_ROWS
from .errors import ImportFileError


def is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def cell_text(value):
    """Cell value as tidy text (whitespace collapsed)."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        if value.time() == datetime.min.time():
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return " ".join(str(value).split())


def _read_csv(path):
    with open(path, "rb") as handle:
        raw = handle.read()

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel on Windows saves "CSV" in the ANSI code page by default.
        text = raw.decode("cp1252", errors="replace")

    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    csv.field_size_limit(10_000_000)
    reader = csv.reader(io.StringIO(text, newline=""), dialect)
    rows = []
    for number, row in enumerate(reader, start=1):
        rows.append((number, row))
        if len(rows) > MAX_ROWS + HEADER_SCAN_ROWS:
            raise ImportFileError(
                f"This file has more than {MAX_ROWS:,} rows. "
                "Please split it into smaller files."
            )

    return [("", rows)]


def _read_xlsx(path):
    import openpyxl

    workbook = openpyxl.load_workbook(
        path, read_only=True, data_only=True
    )

    tables = []
    try:
        for sheet in workbook.worksheets:
            if sheet.sheet_state != "visible":
                continue
            rows = []
            for number, row in enumerate(
                sheet.iter_rows(values_only=True), start=1
            ):
                rows.append((number, list(row)))
                if len(rows) > MAX_ROWS + HEADER_SCAN_ROWS:
                    raise ImportFileError(
                        f"Sheet '{sheet.title}' has more than "
                        f"{MAX_ROWS:,} rows. Please split it into "
                        "smaller files."
                    )
            tables.append((sheet.title, rows))
    finally:
        workbook.close()

    return tables


def _read_xls(path):
    try:
        import xlrd
    except ImportError:
        raise ImportFileError(
            "Older .xls files need an extra component that is not "
            "installed. Open the file in Excel, choose File > Save As, "
            "pick 'Excel Workbook (.xlsx)', and import that file instead."
        ) from None

    book = xlrd.open_workbook(path)
    tables = []

    for sheet in book.sheets():
        if sheet.visibility != 0:
            continue
        if sheet.nrows > MAX_ROWS + HEADER_SCAN_ROWS:
            raise ImportFileError(
                f"Sheet '{sheet.name}' has more than {MAX_ROWS:,} rows. "
                "Please split it into smaller files."
            )
        rows = []
        for r in range(sheet.nrows):
            cells = []
            for c in range(sheet.ncols):
                kind = sheet.cell_type(r, c)
                value = sheet.cell_value(r, c)
                if kind == xlrd.XL_CELL_DATE:
                    value = xlrd.xldate.xldate_as_datetime(
                        float(value), book.datemode
                    )
                elif kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    value = None
                cells.append(value)
            rows.append((r + 1, cells))
        tables.append((sheet.name, rows))

    book.release_resources()
    return tables


def read_tables(path):
    """Return [(sheet name, [(row number, [cells])])] for the file."""

    extension = os.path.splitext(path)[1].lower()

    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise ImportFileError(
            "The file could not be opened. Check that it still exists "
            "and is not open in another program."
        ) from exc

    if size > MAX_FILE_BYTES:
        raise ImportFileError(
            "This file is larger than 25 MB, which is too large to import."
        )

    try:
        if extension == ".csv":
            return _read_csv(path)
        if extension == ".xlsx":
            return _read_xlsx(path)
        if extension == ".xls":
            return _read_xls(path)
    except ImportFileError:
        raise
    except Exception as exc:
        raise ImportFileError(
            "The file could not be read. It may be damaged, password "
            "protected, or not really an Excel or CSV file."
        ) from exc

    raise ImportFileError("Please choose an Excel (.xlsx, .xls) or CSV file.")
