"""Limits, file layouts and lookup tables for the donation importer."""

import re
from dataclasses import dataclass
from typing import Optional

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ROWS = 20000
HEADER_SCAN_ROWS = 40
MIN_YEAR = 1990
MAX_NOTES = 500

# Start of the error text for an unrecognized payment method. The quick fix
# on the review screen looks for it, so it is defined once, here.
UNKNOWN_METHOD_PREFIX = "Unknown payment method '"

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

# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

METHOD_ALIASES = {
    "cash": "Cash",
    "cheque": "Cheque", "check": "Cheque",
    "debit": "Debit", "debit card": "Debit",
    "online": "Online",
    "in-kind": "In-kind", "in kind": "In-kind", "inkind": "In-kind",
    "other": "Other",
}

DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d",
    "%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%d-%B-%Y",
    "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y",
)
NUMERIC_DATE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$")
TIME_SUFFIX = re.compile(r"[ T]\d{1,2}:\d{2}(:\d{2})?(\.\d+)?$")

VOIDED_VALUES = ("true", "yes", "y", "1")
