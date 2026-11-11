"""Charity details, receipt numbering, issuing, voiding and replacing.

Rules this module enforces (Canada Revenue Agency):
  * every receipt has a unique serial number that is never reused
  * an issued receipt is never edited or deleted (the database refuses)
  * a mistake is fixed by voiding the receipt (kept on file marked VOID)
    and issuing a replacement that names the receipt it replaces
  * a gift with an advantage is split-receipted, and no receipt is issued
    when the advantage is more than 80% of the gift

Everything in one issuing run is saved together or not at all, together
with its audit-log entries.
"""

import io
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from PIL import Image, ImageOps

from db.audit import clip, log_event
from db.auth import user_has_permission
from db.donations import format_amount, initialize_donation_tables, parse_amount_to_cents
from db.encryption import database_session, register_database_reset
from tax_receipts.receipt import (
    check_printable,
    combine_pdfs,
    render_receipt,
    split_address,
    stamp_void,
    unprintable_characters,
)

VOID_REASONS = (
    "Receipt lost by the donor",
    "Error on the receipt",
    "Gift was returned or refunded",
    "Other",
)

MAX_IMAGE_FILE_BYTES = 10 * 1024 * 1024
LOGO_MAX_SIZE = (1200, 600)
SIGNATURE_MAX_SIZE = (900, 360)

_schema_ready = False

REQUIRED_LABELS = {
    "legal_name": "legal name",
    "address_line1": "street address",
    "address_line2": "city, province and postal code",
    "registration_number": "registration number",
    "place_of_issue": "place of issue",
}

_REGISTRATION = re.compile(r"^(\d{9})\s*RR\s*(\d{4})$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require(current_user, permission):
    if not user_has_permission(current_user, permission):
        if permission == "admin_tools":
            raise PermissionError("Administrator access is required.")
        raise PermissionError("You do not have permission to issue receipts.")


def default_output_folder():
    return str(Path.home() / "Documents" / "Donation Receipts")


def initialize_receipt_tables():
    """Create the receipt tables if they do not exist."""
    global _schema_ready

    initialize_donation_tables()

    with database_session() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS receipt_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                legal_name TEXT NOT NULL DEFAULT '',
                address_line1 TEXT NOT NULL DEFAULT '',
                address_line2 TEXT NOT NULL DEFAULT '',
                registration_number TEXT NOT NULL DEFAULT '',
                place_of_issue TEXT NOT NULL DEFAULT '',
                website TEXT NOT NULL DEFAULT '',
                signer_name TEXT NOT NULL DEFAULT '',
                signer_title TEXT NOT NULL DEFAULT '',
                logo BLOB,
                signature BLOB,
                next_receipt_number INTEGER,
                output_folder TEXT NOT NULL DEFAULT ''
            )
        """)
        connection.execute(
            "INSERT OR IGNORE INTO receipt_settings (id) VALUES (1)"
        )

        connection.execute("""
            CREATE TABLE IF NOT EXISTS receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                receipt_number TEXT NOT NULL UNIQUE,
                donation_id INTEGER NOT NULL REFERENCES donations(id),
                status TEXT NOT NULL DEFAULT 'issued'
                    CHECK(status IN ('issued', 'void')),
                issued_on TEXT NOT NULL,
                issued_by_id INTEGER,
                issued_by TEXT,
                replaces_number TEXT,
                snapshot TEXT NOT NULL,
                pdf BLOB NOT NULL,
                voided_on TEXT,
                voided_by TEXT,
                void_reason TEXT,
                replaced_by_number TEXT,
                void_pdf BLOB,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Only one live receipt per donation.
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_receipts_live "
            "ON receipts(donation_id) WHERE status = 'issued'"
        )

        # An issued receipt can never be edited or deleted. Only the void
        # details may be filled in, and a void receipt stays void.
        connection.execute("""
            CREATE TRIGGER IF NOT EXISTS receipts_no_delete
            BEFORE DELETE ON receipts
            BEGIN
                SELECT RAISE(ABORT, 'Receipts cannot be deleted.');
            END
        """)
        connection.execute("""
            CREATE TRIGGER IF NOT EXISTS receipts_no_edit
            BEFORE UPDATE OF receipt_number, donation_id, issued_on,
                issued_by_id, issued_by, replaces_number, snapshot, pdf
            ON receipts
            BEGIN
                SELECT RAISE(ABORT, 'An issued receipt cannot be changed.');
            END
        """)
        connection.execute("""
            CREATE TRIGGER IF NOT EXISTS receipts_void_is_final
            BEFORE UPDATE OF status ON receipts
            WHEN OLD.status = 'void'
            BEGIN
                SELECT RAISE(ABORT, 'A voided receipt cannot be reinstated.');
            END
        """)

    _schema_ready = True


def _ensure_schema():
    if not _schema_ready:
        initialize_receipt_tables()


def _reset_schema_state():
    """Called after a backup is restored: check the tables again."""
    global _schema_ready
    _schema_ready = False


register_database_reset(_reset_schema_state)


def _clean(value):
    return " ".join(str(value or "").split())


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def _clean_signature(image):
    """Turn a signature on white paper into ink on a transparent background."""
    low, _high = image.getchannel("A").getextrema()
    if low < 250:
        return image  # already has transparency

    gray = image.convert("L")
    alpha = gray.point(
        lambda value: 0 if value >= 215
        else min(255, int((215 - value) * 255 / 120))
    )
    image.putalpha(alpha)
    return image


def prepare_image(path, kind):
    """Read a logo or signature file and return tidy PNG bytes.

    kind is "logo" or "signature". Accepts PNG and JPEG files.
    """
    try:
        if os.path.getsize(path) > MAX_IMAGE_FILE_BYTES:
            raise ValueError("That image file is larger than 10 MB.")

        image = Image.open(path)
        image.load()
    except ValueError:
        raise
    except Exception:
        raise ValueError(
            "That file could not be read as an image. Please choose a PNG "
            "or JPEG file."
        ) from None

    if image.format not in ("PNG", "JPEG"):
        raise ValueError("Please choose a PNG or JPEG image.")

    image = ImageOps.exif_transpose(image).convert("RGBA")

    if kind == "signature":
        image = _clean_signature(image)
        image.thumbnail(SIGNATURE_MAX_SIZE, Image.Resampling.LANCZOS)
    else:
        image.thumbnail(LOGO_MAX_SIZE, Image.Resampling.LANCZOS)

    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Numbering
# ---------------------------------------------------------------------------

def _highest_used_number(connection):
    """Highest purely numeric receipt number ever used (0 if none)."""
    numbers = [0]

    row = connection.execute(
        """
        SELECT MAX(CAST(receipt_ref AS INTEGER)) FROM donations
        WHERE source = 'direct' AND receipt_ref <> ''
          AND receipt_ref NOT GLOB '*[^0-9]*'
        """
    ).fetchone()
    numbers.append(row[0] or 0)

    row = connection.execute(
        """
        SELECT MAX(CAST(receipt_number AS INTEGER)) FROM receipts
        WHERE receipt_number NOT GLOB '*[^0-9]*'
        """
    ).fetchone()
    numbers.append(row[0] or 0)

    return max(numbers)


def get_numbering_info(current_user):
    """Return the highest number used, the lowest allowed next number, and
    the number set for the next receipt (None until it has been set)."""
    _require(current_user, "generate_receipts")
    _ensure_schema()

    with database_session() as connection:
        highest = _highest_used_number(connection)
        setting = connection.execute(
            "SELECT next_receipt_number FROM receipt_settings WHERE id = 1"
        ).fetchone()[0]

    return {
        "highest_used": highest,
        "minimum_next": highest + 1,
        "next_number": setting,
    }


def _allocate_numbers(connection, count):
    """Reserve `count` consecutive receipt numbers and return the first."""
    setting = connection.execute(
        "SELECT next_receipt_number FROM receipt_settings WHERE id = 1"
    ).fetchone()[0]

    if setting is None:
        raise ValueError(
            "The starting receipt number has not been set. An "
            "administrator needs to open Charity Details and save it."
        )

    start = max(setting, _highest_used_number(connection) + 1)

    connection.execute(
        "UPDATE receipt_settings SET next_receipt_number = ? WHERE id = 1",
        (start + count,),
    )

    return start


# ---------------------------------------------------------------------------
# Charity details
# ---------------------------------------------------------------------------

def _load_settings(connection, include_images=False):
    row = connection.execute(
        "SELECT * FROM receipt_settings WHERE id = 1"
    ).fetchone()

    settings = {
        key: row[key] for key in (
            "legal_name", "address_line1", "address_line2",
            "registration_number", "place_of_issue", "website",
            "signer_name", "signer_title", "next_receipt_number",
        )
    }
    settings["has_logo"] = bool(row["logo"])
    settings["has_signature"] = bool(row["signature"])
    settings["output_folder"] = row["output_folder"] or default_output_folder()

    if include_images:
        settings["logo"] = row["logo"]
        settings["signature"] = row["signature"]

    return settings


def missing_settings(settings):
    """Names of the details still needed before receipts can be issued."""
    missing = [
        label for key, label in REQUIRED_LABELS.items()
        if not settings.get(key)
    ]
    if settings.get("next_receipt_number") is None:
        missing.append("starting receipt number")
    return missing


def get_settings(current_user, include_images=False):
    """Charity details (any user who can issue receipts may read them)."""
    _require(current_user, "generate_receipts")
    _ensure_schema()

    with database_session() as connection:
        return _load_settings(connection, include_images)


def _clean_settings(values):
    cleaned = {
        key: _clean(values.get(key))
        for key in (
            "legal_name", "address_line1", "address_line2",
            "registration_number", "place_of_issue", "website",
            "signer_name", "signer_title",
        )
    }

    for key, label in REQUIRED_LABELS.items():
        if not cleaned[key]:
            raise ValueError(f"Please enter the charity's {label}.")

    match = _REGISTRATION.match(cleaned["registration_number"])
    if not match:
        raise ValueError(
            "The registration number should look like 123456789 RR0001."
        )
    cleaned["registration_number"] = f"{match.group(1)} RR{match.group(2)}"

    for key, limit in (
        ("legal_name", 120), ("address_line1", 120), ("address_line2", 120),
        ("place_of_issue", 80), ("website", 120), ("signer_name", 80),
        ("signer_title", 80),
    ):
        if len(cleaned[key]) > limit:
            raise ValueError(f"That entry is too long ({limit} characters max).")

    check_printable(*cleaned.values())

    return cleaned


def save_settings(
    current_user,
    values,
    *,
    logo=None,
    signature=None,
    remove_logo=False,
    remove_signature=False,
    next_receipt_number=None,
    output_folder=None,
):
    """Save the charity details (administrators only)."""
    _require(current_user, "admin_tools")
    _ensure_schema()

    cleaned = _clean_settings(values)

    with database_session() as connection:
        before = _load_settings(connection)
        highest = _highest_used_number(connection)

        if next_receipt_number is not None:
            if next_receipt_number <= highest:
                raise ValueError(
                    f"The next receipt number must be at least {highest + 1}, "
                    f"because number {highest} has already been used."
                )
        elif before["next_receipt_number"] is None:
            raise ValueError("Please enter the next receipt number.")

        connection.execute(
            """
            UPDATE receipt_settings
            SET legal_name = ?, address_line1 = ?, address_line2 = ?,
                registration_number = ?, place_of_issue = ?, website = ?,
                signer_name = ?, signer_title = ?
            WHERE id = 1
            """,
            (
                cleaned["legal_name"], cleaned["address_line1"],
                cleaned["address_line2"], cleaned["registration_number"],
                cleaned["place_of_issue"], cleaned["website"],
                cleaned["signer_name"], cleaned["signer_title"],
            ),
        )

        changes = []

        for key, label in (
            ("legal_name", "Legal name"), ("address_line1", "Street address"),
            ("address_line2", "City, province, postal code"),
            ("registration_number", "Registration number"),
            ("place_of_issue", "Place of issue"), ("website", "Website"),
            ("signer_name", "Signer name"), ("signer_title", "Signer title"),
        ):
            if cleaned[key] != before[key]:
                changes.append(
                    f"{label}: '{clip(before[key], 60)}' \u2192 "
                    f"'{clip(cleaned[key], 60)}'"
                )

        if logo is not None:
            connection.execute(
                "UPDATE receipt_settings SET logo = ? WHERE id = 1", (logo,)
            )
            changes.append("Logo replaced")
        elif remove_logo and before["has_logo"]:
            connection.execute(
                "UPDATE receipt_settings SET logo = NULL WHERE id = 1"
            )
            changes.append("Logo removed")

        if signature is not None:
            connection.execute(
                "UPDATE receipt_settings SET signature = ? WHERE id = 1",
                (signature,),
            )
            changes.append("Signature image replaced")
        elif remove_signature and before["has_signature"]:
            connection.execute(
                "UPDATE receipt_settings SET signature = NULL WHERE id = 1"
            )
            changes.append("Signature image removed")

        if next_receipt_number is not None and (
            next_receipt_number != before["next_receipt_number"]
        ):
            connection.execute(
                "UPDATE receipt_settings SET next_receipt_number = ? "
                "WHERE id = 1",
                (next_receipt_number,),
            )
            changes.append(
                f"Next receipt number set to {next_receipt_number}"
            )

        if output_folder is not None and (
            output_folder != before["output_folder"]
        ):
            connection.execute(
                "UPDATE receipt_settings SET output_folder = ? WHERE id = 1",
                (output_folder,),
            )
            changes.append("Receipts folder changed")

        if changes:
            log_event(
                connection, current_user, "charity_settings_changed",
                "settings", 1, "; ".join(changes) + ".",
            )


# ---------------------------------------------------------------------------
# Advantage rules
# ---------------------------------------------------------------------------

def compute_eligible(amount_cents, advantage_cents):
    """Return (eligible amount, advantage_is_nominal).

    Raises ValueError when no receipt may be issued (advantage over 80% of
    the gift). An advantage of no more than the lesser of $75 or 10% of the
    gift is nominal and is not deducted.
    """
    if advantage_cents <= 0:
        return amount_cents, False

    if advantage_cents * 10 > amount_cents * 8:
        raise ValueError(
            "The benefit given to the donor is more than 80% of the gift, "
            "so CRA does not allow a receipt for it."
        )

    if advantage_cents <= 7500 and advantage_cents * 10 <= amount_cents:
        return amount_cents, True

    return amount_cents - advantage_cents, False


def _parse_advantage(text):
    text = _clean(text)
    if not text:
        return 0
    return parse_amount_to_cents(text)


# ---------------------------------------------------------------------------
# Donations waiting for receipts
# ---------------------------------------------------------------------------

_TO_ISSUE_SQL = """
    SELECT d.id, d.donor_id, d.donation_date AS date, d.amount_cents,
           d.method, d.notes, n.name, n.address
    FROM donations AS d
    JOIN donors AS n ON n.id = d.donor_id
    WHERE d.source = 'direct'
      AND d.pre_receipted = 0
      AND d.receipt_ref = ''
      AND NOT EXISTS (
          SELECT 1 FROM receipts AS r
          WHERE r.donation_id = d.id AND r.status = 'issued'
      )
"""


def _problems(row):
    """Reasons a donation cannot be receipted as it stands."""
    problems = []

    if not (row["address"] or "").strip():
        problems.append(
            "Needs a donor address (add it in Donor Records)."
        )

    bad = unprintable_characters(row["name"], row["address"])
    if bad:
        problems.append(
            "The name or address has characters the receipt cannot "
            f"print ({' '.join(bad)})."
        )

    return problems


def list_to_issue(current_user):
    """Donations that still need a receipt, oldest first."""
    _require(current_user, "generate_receipts")
    _ensure_schema()

    with database_session() as connection:
        rows = connection.execute(
            _TO_ISSUE_SQL + " ORDER BY d.donation_date, d.id"
        ).fetchall()

    result = []
    for row in rows:
        item = dict(row)
        item["problems"] = _problems(row)
        item["needs_details"] = row["method"] == "In-kind"
        result.append(item)

    return result


# ---------------------------------------------------------------------------
# Issuing
# ---------------------------------------------------------------------------

@dataclass
class IssuedReceipt:
    receipt_id: int
    number: str
    donation_id: int
    donor_name: str
    amount_cents: int
    filename: str
    pdf: bytes


@dataclass
class IssueResult:
    receipts: list = field(default_factory=list)
    skipped: list = field(default_factory=list)  # (donation_id, name, reason)


def receipt_filename(number, donor_name, void=False):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", donor_name).strip()[:50]
    suffix = " (VOID)" if void else ""
    return f"Receipt {number} - {safe}{suffix}.pdf"


def _snapshot(settings, row, number, issued_on, extras, replaces=None):
    amount = row["amount_cents"]
    advantage = extras.get("advantage_cents", 0)
    eligible, nominal = compute_eligible(amount, advantage)
    in_kind = row["method"] == "In-kind"

    gift_description = _clean(extras.get("gift_description"))
    if in_kind and not gift_description:
        raise ValueError(
            "An in-kind gift needs a description of the property."
        )

    if advantage and not _clean(extras.get("advantage_description")):
        raise ValueError(
            "Please describe the benefit given to the donor."
        )

    return {
        "receipt_number": str(number),
        "issued_on": issued_on,
        "donation_date": row["date"],
        "charity": {
            "legal_name": settings["legal_name"],
            "address_lines": [
                line for line in (
                    settings["address_line1"], settings["address_line2"]
                ) if line
            ],
            "registration_number": settings["registration_number"],
            "place_of_issue": settings["place_of_issue"],
            "website": settings["website"],
            "signer_name": settings["signer_name"],
            "signer_title": settings["signer_title"],
        },
        "donor": {
            "name": _clean(row["name"]),
            "address_lines": split_address(row["address"]),
        },
        "amount_cents": amount,
        "advantage_cents": advantage,
        "advantage_description": _clean(extras.get("advantage_description")),
        "advantage_nominal": nominal,
        "eligible_cents": eligible,
        "method": row["method"],
        "in_kind": in_kind,
        "gift_description": gift_description if in_kind else "",
        "appraiser_name": _clean(extras.get("appraiser_name")) if in_kind else "",
        "appraiser_address": (
            _clean(extras.get("appraiser_address")) if in_kind else ""
        ),
        "replaces_number": replaces,
    }


def _check_ready_to_issue(settings):
    missing = missing_settings(settings)
    if missing:
        raise ValueError(
            "Charity details are incomplete (missing: "
            + ", ".join(missing)
            + "). An administrator needs to complete them first."
        )


def _extras_from_request(request):
    return {
        "advantage_cents": _parse_advantage(request.get("advantage")),
        "advantage_description": request.get("advantage_description", ""),
        "gift_description": request.get("gift_description", ""),
        "appraiser_name": request.get("appraiser_name", ""),
        "appraiser_address": request.get("appraiser_address", ""),
    }


def _insert_receipt(
    connection, current_user, snapshot, pdf, donation_id, replaces=None
):
    receipt_id = connection.execute(
        """
        INSERT INTO receipts
            (receipt_number, donation_id, status, issued_on, issued_by_id,
             issued_by, replaces_number, snapshot, pdf)
        VALUES (?, ?, 'issued', ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot["receipt_number"], donation_id, snapshot["issued_on"],
            current_user["id"], current_user["username"], replaces,
            json.dumps(snapshot), pdf,
        ),
    ).lastrowid

    connection.execute(
        "UPDATE donations SET receipt_ref = ?, pre_receipted = 1, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (snapshot["receipt_number"], donation_id),
    )

    return receipt_id


def _audit_issue(connection, current_user, receipt_id, snapshot, replaces=None):
    text = (
        f"Receipt {snapshot['receipt_number']}: "
        f"{format_amount(snapshot['eligible_cents'])} eligible amount for "
        f"'{snapshot['donor']['name']}', gift dated "
        f"{snapshot['donation_date']}"
    )
    if replaces:
        text += f"; replaces receipt {replaces}"
    log_event(
        connection, current_user, "receipt_issued", "receipt", receipt_id,
        text + ".",
    )


def issue_receipts(current_user, requests):
    """Issue receipts for the given donations.

    requests is a list of dicts with a donation_id and, optionally, the
    details that only some gifts need: advantage, advantage_description,
    gift_description, appraiser_name, appraiser_address.

    Donations that cannot be receipted are returned in `skipped` with the
    reason and use no receipt number. Everything else is saved together.
    """
    _require(current_user, "generate_receipts")
    _ensure_schema()

    result = IssueResult()
    today = date.today().isoformat()

    with database_session() as connection:
        settings = _load_settings(connection, include_images=True)
        _check_ready_to_issue(settings)

        valid = []
        for request in requests:
            donation_id = int(request["donation_id"])
            row = connection.execute(
                _TO_ISSUE_SQL + " AND d.id = ?", (donation_id,)
            ).fetchone()

            if row is None:
                result.skipped.append((
                    donation_id, "",
                    "Already receipted, or not eligible for a receipt.",
                ))
                continue

            problems = _problems(row)
            if problems:
                result.skipped.append((donation_id, row["name"], problems[0]))
                continue

            try:
                extras = _extras_from_request(request)
                _snapshot(settings, row, 0, today, extras)  # validate only
            except ValueError as exc:
                result.skipped.append((donation_id, row["name"], str(exc)))
                continue

            valid.append((row, extras))

        if not valid:
            return result

        # Oldest gifts get the lowest numbers.
        valid.sort(key=lambda item: (item[0]["date"], item[0]["id"]))
        start = _allocate_numbers(connection, len(valid))

        for offset, (row, extras) in enumerate(valid):
            number = start + offset
            snapshot = _snapshot(settings, row, number, today, extras)
            pdf = render_receipt(
                snapshot, settings["logo"], settings["signature"]
            )
            receipt_id = _insert_receipt(
                connection, current_user, snapshot, pdf, row["id"]
            )
            _audit_issue(connection, current_user, receipt_id, snapshot)

            result.receipts.append(IssuedReceipt(
                receipt_id=receipt_id,
                number=str(number),
                donation_id=row["id"],
                donor_name=snapshot["donor"]["name"],
                amount_cents=row["amount_cents"],
                filename=receipt_filename(number, snapshot["donor"]["name"]),
                pdf=pdf,
            ))

    return result


# ---------------------------------------------------------------------------
# Listing, opening, saving
# ---------------------------------------------------------------------------

def list_receipts(current_user):
    """Every receipt issued, newest first."""
    _require(current_user, "generate_receipts")
    _ensure_schema()

    with database_session() as connection:
        rows = connection.execute(
            """
            SELECT id, receipt_number, status, issued_on, replaces_number,
                   replaced_by_number, void_reason, voided_on, snapshot
            FROM receipts
            ORDER BY id DESC
            """
        ).fetchall()

    receipts = []
    for row in rows:
        snapshot = json.loads(row["snapshot"])
        receipts.append({
            "id": row["id"],
            "number": row["receipt_number"],
            "status": row["status"],
            "issued_on": row["issued_on"],
            "donor": snapshot["donor"]["name"],
            "donation_date": snapshot["donation_date"],
            "amount_cents": snapshot["amount_cents"],
            "eligible_cents": snapshot["eligible_cents"],
            "replaces_number": row["replaces_number"],
            "replaced_by_number": row["replaced_by_number"],
            "void_reason": row["void_reason"],
            "voided_on": row["voided_on"],
        })

    return receipts


def get_receipt_file(current_user, receipt_id):
    """Return (file name, PDF bytes). A voided receipt comes back stamped."""
    _require(current_user, "generate_receipts")
    _ensure_schema()

    with database_session() as connection:
        row = connection.execute(
            "SELECT receipt_number, status, pdf, void_pdf, snapshot "
            "FROM receipts WHERE id = ?",
            (receipt_id,),
        ).fetchone()

    if row is None:
        raise ValueError("That receipt was not found.")

    snapshot = json.loads(row["snapshot"])
    void = row["status"] == "void"
    data = row["void_pdf"] if void and row["void_pdf"] else row["pdf"]

    return (
        receipt_filename(row["receipt_number"], snapshot["donor"]["name"], void),
        data,
    )


def resolve_output_folder(current_user):
    return Path(get_settings(current_user)["output_folder"])


def write_pdfs(current_user, issued, combined=False):
    """Save newly issued receipts into the receipts folder.

    Returns (folder, [file paths]). The receipts are already stored safely
    in the database, so a failure here only affects these extra copies.
    """
    folder = resolve_output_folder(current_user)

    try:
        folder.mkdir(parents=True, exist_ok=True)
        paths = []

        for receipt in issued:
            path = folder / receipt.filename
            path.write_bytes(receipt.pdf)
            paths.append(path)

        if combined and len(issued) > 1:
            first, last = issued[0].number, issued[-1].number
            path = folder / f"Receipts {first}-{last} (combined for printing).pdf"
            path.write_bytes(combine_pdfs([r.pdf for r in issued]))
            paths.append(path)
    except OSError as exc:
        raise ValueError(
            f"The receipts were issued and stored, but the PDF files could "
            f"not be saved to {folder}: {exc.strerror or exc}. Open them "
            "from the Issued Receipts tab instead, or ask an administrator "
            "to change the folder in Charity Details."
        ) from exc

    return folder, paths


def write_single_file(current_user, receipt_id):
    """Save one stored receipt (for opening or printing). Returns the path."""
    name, data = get_receipt_file(current_user, receipt_id)
    folder = resolve_output_folder(current_user)

    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(data)
    except OSError as exc:
        raise ValueError(
            f"The file could not be saved to {folder}: {exc.strerror or exc}."
        ) from exc

    return path


# ---------------------------------------------------------------------------
# Voiding and replacing
# ---------------------------------------------------------------------------

def void_receipt(current_user, receipt_id, reason, replace):
    """Void an issued receipt and optionally issue its replacement.

    Administrators only. The replacement is built from the donation and
    donor as they are now, so correct any mistakes in Donor Records first.
    Returns the replacement as an IssuedReceipt, or None.
    """
    _require(current_user, "admin_tools")
    _ensure_schema()

    reason = _clean(reason)
    if not reason:
        raise ValueError("Please give a reason for voiding the receipt.")

    today = date.today().isoformat()
    replacement = None

    with database_session() as connection:
        old = connection.execute(
            "SELECT * FROM receipts WHERE id = ?", (receipt_id,)
        ).fetchone()

        if old is None:
            raise ValueError("That receipt was not found.")
        if old["status"] != "issued":
            raise ValueError("That receipt has already been voided.")

        old_snapshot = json.loads(old["snapshot"])
        old_number = old["receipt_number"]
        donation_id = old["donation_id"]

        settings = None
        new_snapshot = None
        row = None
        extras = {}
        if replace:
            settings = _load_settings(connection, include_images=True)
            _check_ready_to_issue(settings)

            row = connection.execute(
                """
                SELECT d.id, d.donation_date AS date, d.amount_cents,
                       d.method, n.name, n.address
                FROM donations AS d JOIN donors AS n ON n.id = d.donor_id
                WHERE d.id = ?
                """,
                (donation_id,),
            ).fetchone()

            problems = _problems(row)
            if problems:
                raise ValueError(problems[0])

            extras = {
                "advantage_cents": old_snapshot["advantage_cents"],
                "advantage_description": old_snapshot["advantage_description"],
                "gift_description": old_snapshot["gift_description"],
                "appraiser_name": old_snapshot["appraiser_name"],
                "appraiser_address": old_snapshot["appraiser_address"],
            }
            # Validate before touching anything.
            _snapshot(settings, row, 0, today, extras, old_number)

        # Void the old receipt first (only one live receipt per donation).
        connection.execute(
            """
            UPDATE receipts
            SET status = 'void', voided_on = ?, voided_by = ?,
                void_reason = ?, void_pdf = ?
            WHERE id = ?
            """,
            (today, current_user["username"], reason,
             stamp_void(old["pdf"]), receipt_id),
        )

        if replace:
            assert row is not None
            assert settings is not None
            number = _allocate_numbers(connection, 1)
            new_snapshot = _snapshot(
                settings, row, number, today, extras, old_number
            )
            pdf = render_receipt(
                new_snapshot, settings["logo"], settings["signature"]
            )
            new_id = _insert_receipt(
                connection, current_user, new_snapshot, pdf, donation_id,
                replaces=old_number,
            )
            connection.execute(
                "UPDATE receipts SET replaced_by_number = ? WHERE id = ?",
                (str(number), receipt_id),
            )
            _audit_issue(
                connection, current_user, new_id, new_snapshot, old_number
            )
            replacement = IssuedReceipt(
                receipt_id=new_id,
                number=str(number),
                donation_id=donation_id,
                donor_name=new_snapshot["donor"]["name"],
                amount_cents=row["amount_cents"],
                filename=receipt_filename(
                    number, new_snapshot["donor"]["name"]
                ),
                pdf=pdf,
            )
        else:
            # Gift returned and so on: keep it from being receipted again.
            connection.execute(
                "UPDATE donations SET receipt_ref = '', "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (donation_id,),
            )

        log_event(
            connection, current_user, "receipt_voided", "receipt", receipt_id,
            f"Voided receipt {old_number} for "
            f"'{old_snapshot['donor']['name']}' ({reason})"
            + (f"; replaced by receipt {replacement.number}."
               if replacement else "; no replacement issued."),
        )

    return replacement