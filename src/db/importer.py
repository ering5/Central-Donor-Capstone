"""Import donation records from Excel or CSV files.

Three layouts are recognised automatically from the heading row:

  * The charity's own list:  #  Date  Name  Address  Amount  Method
    (only Date, Name, Amount and Method are required)
  * Benevity donation/disbursement report (Causes Portal CSV)
  * CanadaHelps "Data Download" CSV

Reading a file never changes the database: parse_donation_file() builds a
preview that the user reviews, and import_rows() then saves the approved
rows in one transaction (all of them or none) with a single audit-log entry.

Donations from Benevity and CanadaHelps are recorded as already receipted:
those platforms issue the tax receipt themselves, so the program must never
issue a second one. Their transaction IDs are stored so that importing the
same report twice cannot create duplicates.
"""

import csv
import io
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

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
HEADER_SCAN_ROWS = 40
MIN_YEAR = 1990
MAX_NOTES = 500

# ---------------------------------------------------------------------------
# File layouts
# ---------------------------------------------------------------------------

# The charity's own list. Normalised heading -> field.
DIRECT_COLUMNS = {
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

BENEVITY_COLUMNS = {
    "transaction id": "external_id",
    "donation date": "date",
    "donation amount": "amount",
    "match amount": "match",
    "donation currency": "currency",
    "company name": "company",
    "donor first name": "first",
    "donor last name": "last",
    "donor address": "address1",
    "donor city": "city",
    "original donor state province": "province",
    "donor zip postal code": "postal",
    "donor country": "country",
}

CANADAHELPS_COLUMNS = {
    "transaction number": "external_id",
    "receipt #": "receipt",
    "amount": "amount",
    "receiptable amount": "receiptable",
    "donation date": "date",
    "donor first name": "first",
    "donor last name": "last",
    "donor company name": "company",
    "donor address 1": "address1",
    "donor address 2": "address2",
    "donor city": "city",
    "donor province state": "province",
    "donor postal zip code": "postal",
    "donor country": "country",
    "voided trans detail": "voided",
    "fund designation": "fund",
    "page title event title": "event",
    "in honour of": "in_honour",
    "honouree": "honouree",
    "in memory of": "in_memory",
}


@dataclass(frozen=True)
class FileFormat:
    key: str
    label: str
    columns: dict
    required: tuple
    # Order used for slash dates that could be read either way.
    default_date_order: Optional[str] = None
    infer_date_order: bool = False


FORMATS = (
    # Platform exports first: they are the most specific.
    FileFormat(
        "benevity", "Benevity", BENEVITY_COLUMNS,
        ("external_id", "date", "amount"),
        default_date_order="mdy", infer_date_order=True,
    ),
    FileFormat(
        "canadahelps", "CanadaHelps", CANADAHELPS_COLUMNS,
        ("external_id", "date", "amount"),
        default_date_order="dmy", infer_date_order=True,
    ),
    FileFormat(
        "direct", "Charity list", DIRECT_COLUMNS,
        ("date", "name", "amount", "method"),
    ),
)

REQUIRED_DIRECT_FIELDS = ("date", "name", "amount", "method")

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
    source: str = "direct"
    external_id: str = ""
    receipt_ref: str = ""
    pre_receipted: bool = False
    donation_date: str = ""
    name: str = ""
    address: str = ""
    amount_cents: int = 0
    method: str = ""
    notes: str = ""
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    skip_note: str = ""
    duplicate_note: str = ""

    @property
    def status(self):
        if self.errors:
            return "error"
        if self.skip_note:
            return "skipped"
        if self.duplicate_note:
            return "duplicate"
        return "ready"

    @property
    def donor_key(self):
        return (self.name.lower(), self.address.lower())

    @property
    def external_key(self):
        return (self.source, self.external_id) if self.external_id else None

    @property
    def receipt_key(self):
        """The charity's own receipt number, which must be unique."""
        if self.source == "direct" and self.receipt_ref:
            return (self.source, self.receipt_ref)
        return None

    @property
    def signature(self):
        return (self.donor_key, self.donation_date, self.amount_cents,
                self.method)

    def issues(self):
        notes = list(self.errors)
        if self.skip_note:
            notes.append(self.skip_note)
        if self.duplicate_note:
            notes.append(self.duplicate_note)
        notes.extend(self.warnings)
        return "; ".join(notes)


@dataclass
class ImportPreview:
    path: str
    rows: list
    format_labels: list = field(default_factory=list)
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
    def skipped(self):
        return self.count("skipped")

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
    skipped_other: int = 0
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
# Headings and layout detection
# ---------------------------------------------------------------------------

def _normalise_heading(value):
    """Lower-case, with punctuation turned into single spaces."""
    text = re.sub(r"[^a-z0-9#]+", " ", _cell_text(value).lower())
    return text.strip()


def _find_header(rows):
    """Find the heading row and its layout.

    Returns (row index, {field: column}, FileFormat) or (None, {}, None).
    """

    for index, (_, cells) in enumerate(rows[:HEADER_SCAN_ROWS]):
        headings = [_normalise_heading(value) for value in cells]

        for layout in FORMATS:
            columns = {}
            for column, heading in enumerate(headings):
                field_name = layout.columns.get(heading)
                if field_name and field_name not in columns:
                    columns[field_name] = column
            if all(name in columns for name in layout.required):
                return index, columns, layout

    return None, {}, None


def _closest_headings(tables):
    """Recognised direct-list fields of the best-matching row in any sheet."""

    best = set()
    for _, rows in tables:
        for _, cells in rows[:HEADER_SCAN_ROWS]:
            found = {
                DIRECT_COLUMNS[_normalise_heading(value)]
                for value in cells
                if _normalise_heading(value) in DIRECT_COLUMNS
            }
            if len(found) > len(best):
                best = found
    return best


# ---------------------------------------------------------------------------
# Parsing values
# ---------------------------------------------------------------------------

def _parse_import_date(value, order=None):
    """Return (ISO date, assumed).

    order ("dmy" or "mdy") says how to read slash dates that could go
    either way, such as 03/04/2026; without it those are rejected. assumed
    is True when that choice had to be applied.
    """
    assumed = False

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
                if order == "dmy":
                    day, month = first, second
                elif order == "mdy":
                    month, day = first, second
                else:
                    raise ValueError(
                        f"The date '{text}' could mean day/month or "
                        "month/day. Please write it as YYYY-MM-DD."
                    )
                assumed = True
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

    return parsed.isoformat(), assumed


def _infer_date_order(layout, body, columns):
    """Work out day/month order from the file's own unambiguous dates.

    Returns (order, inferred). When nothing in the file settles it, the
    layout's usual order is returned with inferred=False.
    """
    if not layout.infer_date_order:
        return None, False

    column = columns["date"]
    day_first = month_first = False

    for _, cells in body:
        if column >= len(cells) or isinstance(cells[column], (datetime, date)):
            continue
        match = _NUMERIC_DATE.match(
            _TIME_SUFFIX.sub("", _cell_text(cells[column]))
        )
        if match:
            first, second = int(match.group(1)), int(match.group(2))
            if first > 12 and second <= 12:
                day_first = True
            elif second > 12 and first <= 12:
                month_first = True

    if day_first and not month_first:
        return "dmy", True
    if month_first and not day_first:
        return "mdy", True

    return layout.default_date_order, False


def _is_zero_or_blank(value):
    if _is_blank(value):
        return True
    try:
        text = _amount_text(value).replace("$", "").replace(",", "")
        return Decimal(text) == 0
    except (ValueError, ArithmeticError):
        return False


def _amount_text(value):
    if isinstance(value, float):
        rounded = round(value, 2)
        if abs(value - rounded) > 1e-6:
            raise ValueError("The amount has more than two decimal places.")
        return f"{rounded:.2f}"
    if isinstance(value, Decimal):
        return str(value)
    return _cell_text(value)


def _parse_import_amount(value):
    if isinstance(value, bool):
        raise ValueError("The amount is not a number.")

    if _is_blank(value):
        raise ValueError("The amount is missing.")

    return parse_amount_to_cents(_amount_text(value))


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


# ---------------------------------------------------------------------------
# Building rows
# ---------------------------------------------------------------------------

def _set_date(row, value, layout, order, inferred):
    try:
        row.donation_date, assumed = _parse_import_date(value, order)
    except ValueError as exc:
        row.errors.append(str(exc))
        return

    if assumed and not inferred:
        reading = "day/month" if order == "dmy" else "month/day"
        row.warnings.append(
            f"The date was read as {reading}, the usual order for "
            f"{layout.label} files. Please check it."
        )


def _check_name_and_address(row):
    if not row.name:
        row.errors.append("The donor's name is missing.")
    elif len(row.name) > 100:
        row.errors.append("The name is longer than 100 characters.")

    if len(row.address) > 250:
        row.errors.append("The address is longer than 250 characters.")


def _set_platform_donor(row, first, last, company, address_parts, country):
    """Set donor name/address for a Benevity or CanadaHelps row."""

    person = " ".join(part for part in (first, last) if part)
    anonymous = (not person and not company) or any(
        part.lower() == "anonymous" for part in (first, last, person)
    )

    if anonymous:
        row.name = "Anonymous"
        row.address = ""
        return

    row.name = person or company

    parts = [part for part in address_parts if part]
    if country and country.lower() not in ("canada", "ca", "can"):
        parts.append(country)
    row.address = ", ".join(parts)


def _build_direct_row(row, get, layout):
    # The "#" column is the receipt number already issued to the donor.
    row.receipt_ref = _cell_text(get("number"))
    row.pre_receipted = bool(row.receipt_ref)

    if len(row.receipt_ref) > 50:
        row.errors.append("The receipt number is longer than 50 characters.")
    elif not row.receipt_ref:
        row.warnings.append(
            "No receipt number (#). The program will treat this donation "
            "as not yet receipted."
        )

    row.name = _cell_text(get("name"))
    row.address = _cell_text(get("address"))

    _check_name_and_address(row)
    if not row.address and not row.errors:
        row.warnings.append(
            "No address, so a tax receipt cannot be addressed."
        )

    for attribute, parser, name in (
        ("amount_cents", _parse_import_amount, "amount"),
        ("method", _parse_import_method, "method"),
    ):
        try:
            setattr(row, attribute, parser(get(name)))
        except ValueError as exc:
            row.errors.append(str(exc))


def _build_benevity_row(row, get, layout):
    row.method = "Online"
    row.pre_receipted = True
    row.external_id = _cell_text(get("external_id"))

    notes = []

    currency = _cell_text(get("currency")).upper()
    if currency and currency != "CAD":
        row.errors.append(
            f"The donation is in {currency}; only Canadian dollar (CAD) "
            "donations can be imported."
        )

    _set_platform_donor(
        row,
        _cell_text(get("first")), _cell_text(get("last")),
        "",
        [
            _cell_text(get("address1")), _cell_text(get("city")),
            _cell_text(get("province")), _cell_text(get("postal")),
        ],
        _cell_text(get("country")),
    )
    _check_name_and_address(row)

    company = _cell_text(get("company"))
    if company:
        notes.append(f"Company: {company}")

    match_cents = 0
    try:
        if not _is_blank(get("match")):
            match_cents = parse_amount_to_cents(_amount_text(get("match")))
    except ValueError:
        row.warnings.append("The match amount was not understood.")

    try:
        row.amount_cents = _parse_import_amount(get("amount"))
    except ValueError as exc:
        if match_cents > 0 and _is_zero_or_blank(get("amount")):
            row.errors.append(
                "This row is only a corporate match (no gift from the "
                "donor). Matched gifts are not imported yet."
            )
        else:
            row.errors.append(str(exc))

    if match_cents > 0 and not row.errors:
        notes.append(
            f"Corporate match of {format_amount(match_cents)} "
            "(not included in the amount)"
        )

    if not row.external_id:
        row.warnings.append(
            "No transaction ID, so repeat imports cannot be recognized "
            "exactly."
        )

    row.notes = clip("; ".join(notes), MAX_NOTES)


def _build_canadahelps_row(row, get, layout):
    row.method = "Online"
    row.pre_receipted = True
    row.external_id = _cell_text(get("external_id"))
    row.receipt_ref = _cell_text(get("receipt"))

    notes = []

    _set_platform_donor(
        row,
        _cell_text(get("first")), _cell_text(get("last")),
        _cell_text(get("company")),
        [
            _cell_text(get("address1")), _cell_text(get("address2")),
            _cell_text(get("city")), _cell_text(get("province")),
            _cell_text(get("postal")),
        ],
        _cell_text(get("country")),
    )
    _check_name_and_address(row)

    company = _cell_text(get("company"))
    if company and row.name != company and row.name != "Anonymous":
        notes.append(f"Company: {company}")

    try:
        row.amount_cents = _parse_import_amount(get("amount"))
    except ValueError as exc:
        row.errors.append(str(exc))

    if row.amount_cents and not _is_blank(get("receiptable")):
        try:
            receiptable = parse_amount_to_cents(_amount_text(get("receiptable")))
            if receiptable != row.amount_cents:
                notes.append(
                    f"Receiptable amount {format_amount(receiptable)}"
                )
        except ValueError:
            pass

    for label, key in (
        ("Fund", "fund"), ("Event", "event"),
        ("In honour of", "honouree"), ("In memory of", "in_memory"),
    ):
        text = _cell_text(get(key))
        if text:
            notes.append(f"{label}: {text}")

    if not row.external_id:
        row.warnings.append(
            "No transaction number, so repeat imports cannot be "
            "recognized exactly."
        )

    row.notes = clip("; ".join(notes), MAX_NOTES)


_VOIDED_VALUES = ("true", "yes", "y", "1")


def _build_row(location, cells, columns, layout, order, inferred):

    def get(name):
        column = columns.get(name)
        if column is None or column >= len(cells):
            return None
        return cells[column]

    if layout.key != "direct" and all(
        _is_blank(get(name)) for name in ("external_id", "date", "amount")
    ):
        # Totals or footer lines at the end of a platform report.
        return None

    row = ImportRow(location=location, source=layout.key)

    if (
        layout.key == "canadahelps"
        and _cell_text(get("voided")).lower() in _VOIDED_VALUES
    ):
        row.skip_note = "Voided or refunded transaction."
        row.external_id = _cell_text(get("external_id"))
        row.name = " ".join(
            part for part in (
                _cell_text(get("first")), _cell_text(get("last"))
            ) if part
        )
        return row

    _set_date(row, get("date"), layout, order, inferred)

    if layout.key == "benevity":
        _build_benevity_row(row, get, layout)
    elif layout.key == "canadahelps":
        _build_canadahelps_row(row, get, layout)
    else:
        _build_direct_row(row, get, layout)

    return row


# ---------------------------------------------------------------------------
# Duplicates
# ---------------------------------------------------------------------------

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

    donations = set()
    external_keys = set()
    receipts = {}

    for row in connection.execute(
        "SELECT donor_id, donation_date, amount_cents, method, source, "
        "external_id, receipt_ref FROM donations"
    ).fetchall():
        details = (
            row["donor_id"], row["donation_date"], row["amount_cents"],
            row["method"],
        )
        donations.add(details)
        if row["external_id"]:
            external_keys.add((row["source"], row["external_id"]))
        if row["source"] == "direct" and row["receipt_ref"]:
            receipts.setdefault(
                (row["source"], row["receipt_ref"]), set()
            ).add(details)

    return donors_by_key, addresses_by_name, donations, external_keys, receipts


def _flag_duplicates_and_donors(rows, existing):
    donors_by_key, addresses_by_name, donations, external_keys, receipts = (
        existing
    )
    addresses_by_name = {k: set(v) for k, v in addresses_by_name.items()}
    first_seen = {}
    first_seen_external = {}
    first_seen_receipt = {}

    for row in rows:
        if row.status in ("error", "skipped"):
            continue

        key = row.donor_key
        external_key = row.external_key

        if external_key:
            # Platform transactions are matched by their transaction ID.
            if external_key in external_keys:
                row.skip_note = (
                    f"Already imported (transaction {row.external_id})."
                )
            elif external_key in first_seen_external:
                row.skip_note = (
                    f"Same transaction ID as "
                    f"{first_seen_external[external_key]} in this file."
                )
            else:
                first_seen_external[external_key] = row.location
        else:
            receipt_key = row.receipt_key

            if receipt_key:
                # Receipt numbers must never be used twice.
                owners = receipts.get(receipt_key)
                if owners is not None:
                    if any(
                        (donor_id, row.donation_date, row.amount_cents,
                         row.method) in owners
                        for donor_id in donors_by_key.get(key, ())
                    ):
                        row.skip_note = (
                            f"Already imported (receipt {row.receipt_ref})."
                        )
                    else:
                        row.errors.append(
                            f"Receipt number {row.receipt_ref} is already "
                            "used by a different donation."
                        )
                elif receipt_key in first_seen_receipt:
                    earlier_row, earlier_signature = (
                        first_seen_receipt[receipt_key]
                    )
                    if earlier_signature == row.signature:
                        row.skip_note = (
                            f"Same receipt number and details as "
                            f"{earlier_row} in this file."
                        )
                    else:
                        row.errors.append(
                            f"Receipt number {row.receipt_ref} is also "
                            f"used by {earlier_row} in this file."
                        )
                else:
                    first_seen_receipt[receipt_key] = (
                        row.location, row.signature
                    )

                if row.status in ("error", "skipped"):
                    continue

            for donor_id in donors_by_key.get(key, ()):
                if (donor_id, row.donation_date, row.amount_cents,
                        row.method) in donations:
                    row.duplicate_note = "Already in the database."
                    break

            if not row.duplicate_note:
                earlier = first_seen.get(row.signature)
                if earlier:
                    row.duplicate_note = f"Same as {earlier} in this file."
                else:
                    first_seen[row.signature] = row.location

        if row.status == "skipped":
            continue

        # Same name as a known donor but a different address
        known = addresses_by_name.setdefault(key[0], set())
        if known and key[1] not in known and row.name != "Anonymous":
            row.warnings.append(
                "A donor with this name but a different address already "
                "exists; a separate donor record will be created."
            )
        known.add(key[1])


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _require_upload(current_user):
    if not user_has_permission(current_user, "upload_files"):
        raise PermissionError(
            "Your account can view records but cannot import files."
        )


def parse_donation_file(current_user, path):
    """Read and check a file without changing the database."""

    _require_upload(current_user)
    initialize_donation_tables()

    tables = _read_tables(path)
    multiple_sheets = len(tables) > 1

    rows = []
    format_labels = []
    ignored = []
    skipped_sheets = []

    for sheet_name, table in tables:
        header_index, columns, layout = _find_header(table)

        if header_index is None or layout is None:
            if any(not all(_is_blank(c) for c in cells) for _, cells in table):
                skipped_sheets.append(sheet_name or "the file")
            continue

        if layout.label not in format_labels:
            format_labels.append(layout.label)

        if layout.key == "direct":
            used = set(columns.values())
            for column, value in enumerate(table[header_index][1]):
                heading = _cell_text(value)
                if heading and column not in used and heading not in ignored:
                    ignored.append(heading)

        body = table[header_index + 1:]
        order, inferred = _infer_date_order(layout, body, columns)

        for number, cells in body:
            if all(_is_blank(value) for value in cells):
                continue

            location = (
                f"{sheet_name} row {number}" if multiple_sheets
                else f"Row {number}"
            )
            row = _build_row(
                location, cells, columns, layout, order, inferred
            )
            if row is not None:
                rows.append(row)

    if not rows:
        if skipped_sheets or not any(
            any(not all(_is_blank(c) for c in cells) for _, cells in table)
            for _, table in tables
        ):
            found = _closest_headings(tables)
            missing = [
                name.capitalize() for name in REQUIRED_DIRECT_FIELDS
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
                "No donation rows were found. Supported files are the "
                "charity's own list (headings: #, Date, Name, Address, "
                "Amount, Method), Benevity donation reports and "
                "CanadaHelps data downloads."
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
        format_labels=format_labels,
        ignored_columns=ignored,
        skipped_sheets=skipped_sheets if multiple_sheets else [],
    )


def import_rows(current_user, preview, include_duplicates=False):
    """Save the reviewed rows. Rows with problems are never imported.

    Duplicates are skipped unless include_duplicates is True. Skipped rows
    (voided, or transactions already imported) are never saved. Everything
    is written in one transaction, so a failure part-way saves nothing.
    """
    _require_upload(current_user)
    initialize_donation_tables()

    result = ImportResult(skipped_problems=preview.errors)

    with database_session() as connection:
        donors_by_key, _, donations, external_keys, receipts = (
            _load_existing(connection)
        )
        used_receipts = set(receipts)
        donor_ids = {key: ids[0] for key, ids in donors_by_key.items()}

        for row in preview.rows:
            if row.status == "error":
                continue

            if row.status == "skipped":
                result.skipped_other += 1
                continue

            if row.status == "duplicate" and not include_duplicates:
                result.skipped_duplicates += 1
                continue

            # Added by someone else since the file was reviewed?
            if row.external_key and row.external_key in external_keys:
                result.skipped_other += 1
                continue

            if row.receipt_key and row.receipt_key in used_receipts:
                result.skipped_other += 1
                continue

            donor_id = donor_ids.get(row.donor_key)

            if (
                row.status == "ready"
                and not row.external_key
                and not include_duplicates
                and donor_id is not None
                and (donor_id, row.donation_date, row.amount_cents,
                     row.method) in donations
            ):
                result.skipped_duplicates += 1
                continue

            if donor_id is None:
                donor_id = connection.execute(
                    "INSERT INTO donors (name, address) VALUES (?, ?)",
                    (row.name, row.address),
                ).lastrowid
                donor_ids[row.donor_key] = donor_id
                result.donors_created += 1

            connection.execute(
                """
                INSERT INTO donations
                    (donor_id, donation_date, amount_cents, method, notes,
                     source, external_id, receipt_ref, pre_receipted)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    donor_id, row.donation_date, row.amount_cents,
                    row.method, row.notes, row.source,
                    row.external_id or None, row.receipt_ref,
                    1 if row.pre_receipted else 0,
                ),
            ).lastrowid

            donations.add(
                (donor_id, row.donation_date, row.amount_cents, row.method)
            )
            if row.external_key:
                external_keys.add(row.external_key)
            if row.receipt_key:
                used_receipts.add(row.receipt_key)

            result.donations_added += 1

        if result.donations_added:
            log_event(
                connection, current_user, "donations_imported", "import",
                None,
                f"Imported {result.donations_added} donations from "
                f"'{clip(preview.filename, 80)}' "
                f"({', '.join(preview.format_labels)}; "
                f"{result.donors_created} new donors). Skipped "
                f"{result.skipped_duplicates} duplicates, "
                f"{result.skipped_other} already imported or voided, and "
                f"{result.skipped_problems} rows with problems.",
            )

    return result