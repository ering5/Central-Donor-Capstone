"""Import donation records from Excel or CSV files.

Expected columns (matched by heading, in any order):

    #   Date   Name   Address   Amount   Method

Only Date, Name, Amount and Method are required. Reading a file never
changes the database: parse_donation_file() builds a preview that the user
reviews, and import_rows() then saves the approved rows in one transaction
(all of them or none) with a single audit-log entry.
"""

import csv
import io
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from db.audit import clip, log_event
from db.auth import user_has_permission
from db.donations import (
    PAYMENT_METHODS,
    format_amount,
    initialize_donation_tables,
    parse_amount_to_cents,
)
from db.encryption import database_session

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ROWS = 20000
HEADER_SCAN_ROWS = 15
MIN_YEAR = 1990

REQUIRED_FIELDS = ("date", "name", "amount", "method")

# Normalised heading -> field it holds.
HEADING_ALIASES = {
    "#": "number", "no": "number", "number": "number",
    "receipt": "number", "receipt #": "number", "receipt no": "number",
    "receipt number": "number",
    "date": "date", "donation date": "date",
    "name": "name", "donor": "name", "donor name": "name",
    "address": "address", "donor address": "address",
    "mailing address": "address",
    "amount": "amount", "donation amount": "amount",
    "method": "method", "payment method": "method",
    "payment type": "method",
}

METHOD_ALIASES = {
    "cash": "Cash",
    "cheque": "Cheque", "check": "Cheque",
    "debit": "Debit", "debit card": "Debit",
    "online": "Online",
    "in-kind": "In-kind", "in kind": "In-kind", "inkind": "In-kind",
    "other": "Other",
}

_DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d",
    "%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%d-%B-%Y",
    "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y",
)
_NUMERIC_DATE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$")
_TIME_SUFFIX = re.compile(r"[ T]\d{1,2}:\d{2}(:\d{2})?(\.\d+)?$")


class ImportFileError(Exception):
    """The file could not be read or is not in the expected format."""


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class ImportRow:
    location: str
    source_number: str = ""
    donation_date: str = ""
    name: str = ""
    address: str = ""
    amount_cents: int = 0
    method: str = ""
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    duplicate_note: str = ""

    @property
    def status(self):
        if self.errors:
            return "error"
        if self.duplicate_note:
            return "duplicate"
        return "ready"

    @property
    def donor_key(self):
        return (self.name.lower(), self.address.lower())

    @property
    def signature(self):
        return (self.donor_key, self.donation_date, self.amount_cents,
                self.method)

    def issues(self):
        notes = list(self.errors)
        if self.duplicate_note:
            notes.append(self.duplicate_note)
        notes.extend(self.warnings)
        return "; ".join(notes)


@dataclass
class ImportPreview:
    path: str
    rows: list
    ignored_columns: list = field(default_factory=list)
    skipped_sheets: list = field(default_factory=list)

    @property
    def filename(self):
        return os.path.basename(self.path)

    def count(self, status):
        return sum(1 for row in self.rows if row.status == status)

    @property
    def ready(self):
        return self.count("ready")

    @property
    def duplicates(self):
        return self.count("duplicate")

    @property
    def errors(self):
        return self.count("error")

    @property
    def with_warnings(self):
        return sum(
            1 for row in self.rows if row.status == "ready" and row.warnings
        )


@dataclass
class ImportResult:
    donations_added: int = 0
    donors_created: int = 0
    skipped_duplicates: int = 0
    skipped_problems: int = 0


# ---------------------------------------------------------------------------
# Reading files
# ---------------------------------------------------------------------------

def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _cell_text(value):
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


def _read_tables(path):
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


# ---------------------------------------------------------------------------
# Parsing and validating rows
# ---------------------------------------------------------------------------

def _normalise_heading(value):
    text = re.sub(r"[^a-z0-9# ]", "", _cell_text(value).lower())
    return " ".join(text.split())


def _find_header(rows):
    """Find the heading row. Returns (index in rows, {field: column})."""

    for index, (_, cells) in enumerate(rows[:HEADER_SCAN_ROWS]):
        columns = {}
        for column, value in enumerate(cells):
            field_name = HEADING_ALIASES.get(_normalise_heading(value))
            if field_name and field_name not in columns:
                columns[field_name] = column
        if all(name in columns for name in REQUIRED_FIELDS):
            return index, columns

    return None, {}


def _closest_headings(tables):
    """Recognised column fields of the best-matching row in any sheet."""

    best = set()
    for _, rows in tables:
        for _, cells in rows[:HEADER_SCAN_ROWS]:
            found = {
                HEADING_ALIASES[_normalise_heading(value)]
                for value in cells
                if _normalise_heading(value) in HEADING_ALIASES
            }
            if len(found) > len(best):
                best = found
    return best


def _parse_import_date(value):
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    else:
        text = _TIME_SUFFIX.sub("", _cell_text(value))
        if not text:
            raise ValueError("The date is missing.")

        parsed = None
        match = _NUMERIC_DATE.match(text)

        if match:
            first, second, year = (int(part) for part in match.groups())

            if first > 12 and second <= 12:
                day, month = first, second
            elif second > 12 and first <= 12:
                month, day = first, second
            elif first <= 12 and second <= 12 and first == second:
                month = day = first
            elif first <= 12 and second <= 12:
                raise ValueError(
                    f"The date '{text}' could mean day/month or "
                    "month/day. Please write it as YYYY-MM-DD."
                )
            else:
                raise ValueError(f"The date '{text}' is not valid.")

            try:
                parsed = date(year, month, day)
            except ValueError:
                raise ValueError(f"The date '{text}' is not valid.") from None
        else:
            for pattern in _DATE_FORMATS:
                try:
                    parsed = datetime.strptime(text, pattern).date()
                    break
                except ValueError:
                    continue

        if parsed is None:
            raise ValueError(
                f"The date '{clip(text, 30)}' was not recognized. "
                "Use YYYY-MM-DD."
            )

    if parsed > date.today():
        raise ValueError("The date is in the future.")

    if parsed.year < MIN_YEAR:
        raise ValueError(f"The date is before {MIN_YEAR}. Please check it.")

    return parsed.isoformat()


def _parse_import_amount(value):
    if isinstance(value, bool):
        raise ValueError("The amount is not a number.")

    if _is_blank(value):
        raise ValueError("The amount is missing.")

    if isinstance(value, float):
        rounded = round(value, 2)
        if abs(value - rounded) > 1e-6:
            raise ValueError("The amount has more than two decimal places.")
        text = f"{rounded:.2f}"
    else:
        text = _cell_text(value) if not isinstance(value, Decimal) \
            else str(value)

    return parse_amount_to_cents(text)


def _parse_import_method(value):
    text = _cell_text(value)

    if not text:
        raise ValueError("The payment method is missing.")

    method = METHOD_ALIASES.get(text.lower())

    if method is None:
        raise ValueError(
            f"Unknown payment method '{clip(text, 30)}' (expected: "
            f"{', '.join(PAYMENT_METHODS)})."
        )

    return method


def _build_row(location, cells, columns):

    def cell(name):
        column = columns.get(name)
        if column is None or column >= len(cells):
            return None
        return cells[column]

    row = ImportRow(
        location=location,
        source_number=_cell_text(cell("number")),
    )

    row.name = _cell_text(cell("name"))
    row.address = _cell_text(cell("address"))

    if not row.name:
        row.errors.append("The donor's name is missing.")
    elif len(row.name) > 100:
        row.errors.append("The name is longer than 100 characters.")

    if len(row.address) > 250:
        row.errors.append("The address is longer than 250 characters.")
    elif not row.address:
        row.warnings.append(
            "No address, so a tax receipt cannot be addressed."
        )

    for attribute, parser, name in (
        ("donation_date", _parse_import_date, "date"),
        ("amount_cents", _parse_import_amount, "amount"),
        ("method", _parse_import_method, "method"),
    ):
        try:
            setattr(row, attribute, parser(cell(name)))
        except ValueError as exc:
            row.errors.append(str(exc))

    return row


def _load_existing(connection):
    """Existing donors and donations, for duplicate detection."""

    donors_by_key = {}
    addresses_by_name = {}

    for donor in connection.execute(
        "SELECT id, name, address FROM donors ORDER BY id"
    ).fetchall():
        name = " ".join(donor["name"].split())
        address = " ".join(donor["address"].split())
        key = (name.lower(), address.lower())
        donors_by_key.setdefault(key, []).append(donor["id"])
        addresses_by_name.setdefault(name.lower(), set()).add(address.lower())

    donations = {
        (row["donor_id"], row["donation_date"], row["amount_cents"],
         row["method"])
        for row in connection.execute(
            "SELECT donor_id, donation_date, amount_cents, method "
            "FROM donations"
        ).fetchall()
    }

    return donors_by_key, addresses_by_name, donations


def _flag_duplicates_and_donors(rows, existing):
    donors_by_key, addresses_by_name, donations = existing
    addresses_by_name = {k: set(v) for k, v in addresses_by_name.items()}
    first_seen = {}

    for row in rows:
        if row.errors:
            continue

        key = row.donor_key

        # Already in the database?
        for donor_id in donors_by_key.get(key, ()):
            if (donor_id, row.donation_date, row.amount_cents,
                    row.method) in donations:
                row.duplicate_note = "Already in the database."
                break

        # Repeated earlier in this same file?
        if not row.duplicate_note:
            earlier = first_seen.get(row.signature)
            if earlier:
                row.duplicate_note = f"Same as {earlier} in this file."
            else:
                first_seen[row.signature] = row.location

        # Same name as a known donor but a different address
        known = addresses_by_name.setdefault(key[0], set())
        if known and key[1] not in known:
            row.warnings.append(
                "A donor with this name but a different address already "
                "exists; a separate donor record will be created."
            )
        known.add(key[1])


def parse_donation_file(current_user, path):
    """Read and check a file without changing the database."""

    _require_upload(current_user)
    initialize_donation_tables()

    tables = _read_tables(path)
    multiple_sheets = len(tables) > 1

    rows = []
    ignored = []
    skipped_sheets = []

    for sheet_name, table in tables:
        header_index, columns = _find_header(table)

        if header_index is None:
            if any(not all(_is_blank(c) for c in cells) for _, cells in table):
                skipped_sheets.append(sheet_name or "the file")
            continue

        header_cells = table[header_index][1]
        used = set(columns.values())
        for column, value in enumerate(header_cells):
            heading = _cell_text(value)
            if heading and column not in used and heading not in ignored:
                ignored.append(heading)

        for number, cells in table[header_index + 1:]:
            if all(_is_blank(value) for value in cells):
                continue

            location = (
                f"{sheet_name} row {number}" if multiple_sheets
                else f"Row {number}"
            )
            rows.append(_build_row(location, cells, columns))

    if not rows:
        if skipped_sheets or not any(
            any(not all(_is_blank(c) for c in cells) for _, cells in table)
            for _, table in tables
        ):
            found = _closest_headings(tables)
            missing = [
                name.capitalize() for name in REQUIRED_FIELDS
                if name not in found
            ]
            if len(found) >= 2 and missing:
                raise ImportFileError(
                    "The file is missing required columns: "
                    + ", ".join(missing) + ". The heading row needs: "
                    "#, Date, Name, Address, Amount, Method (only Date, "
                    "Name, Amount and Method are required)."
                )
            raise ImportFileError(
                "No donation rows were found. The file needs a heading "
                "row with these columns: #, Date, Name, Address, "
                "Amount, Method (only Date, Name, Amount and Method are "
                "required)."
            )
        raise ImportFileError(
            "The file has headings but no donation rows under them."
        )

    if len(rows) > MAX_ROWS:
        raise ImportFileError(
            f"This file has more than {MAX_ROWS:,} rows. "
            "Please split it into smaller files."
        )

    with database_session() as connection:
        existing = _load_existing(connection)

    _flag_duplicates_and_donors(rows, existing)

    return ImportPreview(
        path=path,
        rows=rows,
        ignored_columns=ignored,
        skipped_sheets=skipped_sheets if multiple_sheets else [],
    )


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------

def _require_upload(current_user):
    if not user_has_permission(current_user, "upload_files"):
        raise PermissionError(
            "Your account can view records but cannot import files."
        )


def import_rows(current_user, preview, include_duplicates=False):
    """Save the reviewed rows. Rows with problems are never imported.

    Duplicates are skipped unless include_duplicates is True. Everything
    is saved in one transaction, so a failure part-way saves nothing.
    """
    _require_upload(current_user)
    initialize_donation_tables()

    result = ImportResult(
        skipped_problems=preview.errors,
    )
    first_id = last_id = None

    with database_session() as connection:
        donors_by_key, _, donations = _load_existing(connection)
        donor_ids = {key: ids[0] for key, ids in donors_by_key.items()}

        for row in preview.rows:
            if row.status == "error":
                continue

            if row.status == "duplicate" and not include_duplicates:
                result.skipped_duplicates += 1
                continue

            donor_id = donor_ids.get(row.donor_key)

            if (
                row.status == "ready"
                and not include_duplicates
                and donor_id is not None
                and (donor_id, row.donation_date, row.amount_cents,
                     row.method) in donations
            ):
                # Added by someone else since the file was reviewed.
                result.skipped_duplicates += 1
                continue

            if donor_id is None:
                donor_id = connection.execute(
                    "INSERT INTO donors (name, address) VALUES (?, ?)",
                    (row.name, row.address),
                ).lastrowid
                donor_ids[row.donor_key] = donor_id
                result.donors_created += 1

            donation_id = connection.execute(
                """
                INSERT INTO donations
                    (donor_id, donation_date, amount_cents, method, notes)
                VALUES (?, ?, ?, ?, '')
                """,
                (donor_id, row.donation_date, row.amount_cents, row.method),
            ).lastrowid

            donations.add(
                (donor_id, row.donation_date, row.amount_cents, row.method)
            )
            result.donations_added += 1
            first_id = donation_id if first_id is None else first_id
            last_id = donation_id

        if result.donations_added:
            log_event(
                connection, current_user, "donations_imported", "import",
                None,
                f"Imported {result.donations_added} donations from "
                f"'{clip(preview.filename, 80)}' "
                f"(donations #{first_id}\u2013#{last_id}; "
                f"{result.donors_created} new donors). Skipped "
                f"{result.skipped_duplicates} duplicates and "
                f"{result.skipped_problems} rows with problems.",
            )

    return result


def describe_row_amount(row):
    """Amount text for display in the review table."""
    return format_amount(row.amount_cents) if row.amount_cents else ""