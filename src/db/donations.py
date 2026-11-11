"""Donor and donation records for Central Donor.

Every public function checks the caller's role, so viewer accounts can read
records but can never add or change them, whatever the interface does.
Every change is written to the audit log in the same transaction.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from db.audit import clip, log_event
from db.auth import user_has_permission
from db.encryption import database_session, register_database_reset

PAYMENT_METHODS = ("Cash", "Cheque", "Debit", "Online", "In-kind", "Other")

# Where a donation came from. Benevity and CanadaHelps issue their own tax
# receipts, so those donations are stored as already receipted (pre_receipted)
# and the receipt feature must never issue a second receipt for them.
SOURCE_LABELS = {
    "direct": "Direct",
    "benevity": "Benevity",
    "canadahelps": "CanadaHelps",
}

MAX_NAME_LENGTH = 100
MAX_ADDRESS_LENGTH = 250
MAX_NOTES_LENGTH = 500
MAX_AMOUNT = Decimal("100000000")

_schema_ready = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require(current_user, permission):
    if not user_has_permission(current_user, permission):
        if permission == "edit_records":
            raise PermissionError(
                "Your account can view records but cannot add or change them."
            )
        raise PermissionError("You do not have permission to do that.")


def initialize_donation_tables():
    """Create the donors and donations tables if they do not exist."""
    global _schema_ready

    with database_session() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS donors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                address TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS donations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                donor_id INTEGER NOT NULL REFERENCES donors(id),
                donation_date TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
                method TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'direct',
                external_id TEXT,
                receipt_ref TEXT NOT NULL DEFAULT '',
                pre_receipted INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Databases created before imports existed lack the newer columns.
        existing_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(donations)"
            ).fetchall()
        }
        for column, definition in (
            ("source", "TEXT NOT NULL DEFAULT 'direct'"),
            ("external_id", "TEXT"),
            ("receipt_ref", "TEXT NOT NULL DEFAULT ''"),
            ("pre_receipted", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in existing_columns:
                connection.execute(
                    f"ALTER TABLE donations ADD COLUMN {column} {definition}"
                )

        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_donations_donor "
            "ON donations(donor_id)"
        )
        # No two of the charity's own donations may share a receipt number.
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_donations_direct_receipt "
            "ON donations(receipt_ref) "
            "WHERE source = 'direct' AND receipt_ref <> ''"
        )
        # A platform transaction can be stored only once.
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_donations_external "
            "ON donations(source, external_id) WHERE external_id IS NOT NULL"
        )

    _schema_ready = True


def _ensure_schema():
    if not _schema_ready:
        initialize_donation_tables()


def _reset_schema_state():
    """Called after a backup is restored: check the tables again."""
    global _schema_ready
    _schema_ready = False


register_database_reset(_reset_schema_state)


# ---------------------------------------------------------------------------
# Validation and formatting
# ---------------------------------------------------------------------------

def parse_amount_to_cents(value):
    """Turn text such as '$1,250.50' into whole cents (125050).

    Money is stored as integer cents so totals on tax receipts never pick
    up floating-point rounding errors.
    """
    text = str(value).strip().replace("$", "").replace(",", "")

    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(
            "Enter the amount as a number, for example 100.00."
        ) from None

    if not amount.is_finite():
        raise ValueError("Enter the amount as a number, for example 100.00.")

    if amount <= 0:
        raise ValueError("The amount must be greater than zero.")

    if amount > MAX_AMOUNT:
        raise ValueError("That amount is too large. Please check it.")

    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("The amount can have at most two decimal places.")

    return int(amount * 100)


def format_amount(cents):
    return f"${cents // 100:,}.{cents % 100:02d}"


def amount_for_editing(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def _parse_date(value):
    try:
        parsed = datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(
            "Enter the date as YYYY-MM-DD, for example 2026-10-30."
        ) from None

    if parsed > date.today():
        raise ValueError("The donation date cannot be in the future.")

    return parsed.isoformat()


def _validate_donation(donation_date, amount, method, notes):
    donation_date = _parse_date(donation_date)
    amount_cents = parse_amount_to_cents(amount)

    if method not in PAYMENT_METHODS:
        raise ValueError("Please choose a payment method.")

    notes = (notes or "").strip()
    if len(notes) > MAX_NOTES_LENGTH:
        raise ValueError(
            f"Notes must be {MAX_NOTES_LENGTH} characters or fewer."
        )

    return donation_date, amount_cents, method, notes


def _validate_donor(name, address):
    name = (name or "").strip()
    address = (address or "").strip()

    if not name:
        raise ValueError("Please enter the donor's name.")

    if len(name) > MAX_NAME_LENGTH:
        raise ValueError(
            f"The name must be {MAX_NAME_LENGTH} characters or fewer."
        )

    if len(address) > MAX_ADDRESS_LENGTH:
        raise ValueError(
            f"The address must be {MAX_ADDRESS_LENGTH} characters or fewer."
        )

    return name, address


def _changed(label, old, new):
    return f"{label}: '{clip(old)}' \u2192 '{clip(new)}'"


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def list_donors(current_user):
    """Return all donors, sorted by name."""
    _require(current_user, "view_records")
    _ensure_schema()

    with database_session() as connection:
        rows = connection.execute(
            """
            SELECT id, name, address
            FROM donors
            ORDER BY name COLLATE NOCASE, id
            """
        ).fetchall()

    return [dict(row) for row in rows]


def list_donations(current_user):
    """Return every donation with its donor's details, newest first."""
    _require(current_user, "view_records")
    _ensure_schema()

    with database_session() as connection:
        rows = connection.execute(
            """
            SELECT d.id,
                   d.donor_id,
                   d.donation_date AS date,
                   d.amount_cents,
                   d.method,
                   d.notes,
                   d.source,
                   d.receipt_ref,
                   d.pre_receipted,
                   n.name,
                   n.address
            FROM donations AS d
            JOIN donors AS n ON n.id = d.donor_id
            ORDER BY d.donation_date DESC, d.id DESC
            """
        ).fetchall()

    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Writing (administrator and regular accounts only)
# ---------------------------------------------------------------------------

def add_donation(
    current_user,
    *,
    donation_date,
    amount,
    method,
    notes="",
    donor_id=None,
    donor_name=None,
    donor_address="",
):
    """Record a donation.

    Pass donor_id for an existing donor, or donor_name (and optionally
    donor_address) to create a new donor in the same step.
    """
    _require(current_user, "edit_records")
    _ensure_schema()

    fields = _validate_donation(donation_date, amount, method, notes)
    new_donor = None

    if donor_id is None:
        new_donor = _validate_donor(donor_name, donor_address)

    with database_session() as connection:
        if new_donor is not None:
            name, address = new_donor
            donor_id = connection.execute(
                "INSERT INTO donors (name, address) VALUES (?, ?)",
                new_donor,
            ).lastrowid
            log_event(
                connection, current_user, "donor_created", "donor", donor_id,
                f"Added donor '{name}'"
                + (f", {clip(address)}." if address else "."),
            )
        else:
            row = connection.execute(
                "SELECT name FROM donors WHERE id = ?", (donor_id,)
            ).fetchone()
            if row is None:
                raise ValueError("That donor no longer exists.")
            name = row["name"]

        donation_date, amount_cents, method, notes = fields

        donation_id = connection.execute(
            """
            INSERT INTO donations
                (donor_id, donation_date, amount_cents, method, notes)
            VALUES (?, ?, ?, ?, ?)
            """,
            (donor_id, donation_date, amount_cents, method, notes),
        ).lastrowid

        details = (
            f"Donation of {format_amount(amount_cents)} by "
            f"{method} dated {donation_date} from '{name}'."
        )
        if notes:
            details += f" Notes: '{clip(notes)}'."

        log_event(
            connection, current_user, "donation_added", "donation",
            donation_id, details,
        )

        return donation_id


def update_donation(
    current_user,
    donation_id,
    *,
    donor_id,
    donor_name,
    donor_address,
    donation_date,
    amount,
    method,
    notes="",
):
    """Change a donation and the name/address of its donor.

    Donor details are shared: correcting an address here corrects it for
    every donation from that donor. The audit log records the old and new
    value of everything that actually changed.
    """
    _require(current_user, "edit_records")
    _ensure_schema()

    new_date, new_cents, new_method, new_notes = _validate_donation(
        donation_date, amount, method, notes
    )
    new_name, new_address = _validate_donor(donor_name, donor_address)

    with database_session() as connection:
        old = connection.execute(
            """
            SELECT d.donor_id, d.donation_date, d.amount_cents, d.method,
                   d.notes, d.receipt_ref, n.name AS donor_name
            FROM donations AS d
            JOIN donors AS n ON n.id = d.donor_id
            WHERE d.id = ?
            """,
            (donation_id,),
        ).fetchone()

        if old is None:
            raise ValueError("That donation record no longer exists.")

        donor = connection.execute(
            "SELECT name, address FROM donors WHERE id = ?", (donor_id,)
        ).fetchone()

        if donor is None:
            raise ValueError("That donor no longer exists.")

        # Changes to the donor's shared details
        donor_changes = []
        if new_name != donor["name"]:
            donor_changes.append(_changed("Name", donor["name"], new_name))
        if new_address != donor["address"]:
            donor_changes.append(
                _changed("Address", donor["address"], new_address)
            )

        if donor_changes:
            connection.execute(
                "UPDATE donors SET name = ?, address = ? WHERE id = ?",
                (new_name, new_address, donor_id),
            )
            log_event(
                connection, current_user, "donor_edited", "donor", donor_id,
                f"Donor '{donor['name']}' (all of their donations): "
                + "; ".join(donor_changes) + ".",
            )

        # Changes to the donation itself
        changes = []
        if donor_id != old["donor_id"]:
            changes.append(_changed("Donor", old["donor_name"], new_name))
        if new_date != old["donation_date"]:
            changes.append(_changed("Date", old["donation_date"], new_date))
        if new_cents != old["amount_cents"]:
            changes.append(
                _changed(
                    "Amount",
                    format_amount(old["amount_cents"]),
                    format_amount(new_cents),
                )
            )
        if new_method != old["method"]:
            changes.append(_changed("Method", old["method"], new_method))
        if new_notes != old["notes"]:
            changes.append(_changed("Notes", old["notes"], new_notes))

        if changes:
            connection.execute(
                """
                UPDATE donations
                SET donor_id = ?,
                    donation_date = ?,
                    amount_cents = ?,
                    method = ?,
                    notes = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (donor_id, new_date, new_cents, new_method, new_notes,
                 donation_id),
            )
            log_event(
                connection, current_user, "donation_edited", "donation",
                donation_id,
                f"Donation of {format_amount(old['amount_cents'])} from "
                f"'{old['donor_name']}' dated {old['donation_date']}"
                + (f" (receipt {old['receipt_ref']})"
                   if old["receipt_ref"] else "")
                + ": " + "; ".join(changes) + ".",
            )