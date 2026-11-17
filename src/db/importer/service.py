"""The importer's public functions: parse a file, quick-fix, save rows."""

from db.audit import clip, log_event
from db.auth import user_has_permission
from db.donations import initialize_donation_tables
from db.encryption import database_session

from .constants import MAX_ROWS, REQUIRED_DIRECT_FIELDS
from .duplicates import flag_duplicates_and_donors, load_existing
from .errors import ImportFileError
from .headings import closest_headings, find_header
from .models import ImportPreview, ImportResult
from .readers import cell_text, is_blank, read_tables
from .rows import build_row
from .values import infer_date_order


def _require_upload(current_user):
    if not user_has_permission(current_user, "upload_files"):
        raise PermissionError(
            "Your account can view records but cannot import files."
        )


def parse_donation_file(current_user, path):
    """Read and check a file without changing the database."""

    _require_upload(current_user)
    initialize_donation_tables()

    tables = read_tables(path)
    multiple_sheets = len(tables) > 1

    rows = []
    format_labels = []
    ignored = []
    skipped_sheets = []

    for sheet_name, table in tables:
        header_index, columns, layout = find_header(table)

        if header_index is None or layout is None:
            if any(not all(is_blank(c) for c in cells) for _, cells in table):
                skipped_sheets.append(sheet_name or "the file")
            continue

        if layout.label not in format_labels:
            format_labels.append(layout.label)

        if layout.key == "direct":
            used = set(columns.values())
            for column, value in enumerate(table[header_index][1]):
                heading = cell_text(value)
                if heading and column not in used and heading not in ignored:
                    ignored.append(heading)

        body = table[header_index + 1:]
        order, inferred = infer_date_order(layout, body, columns)

        for number, cells in body:
            if all(is_blank(value) for value in cells):
                continue

            location = (
                f"{sheet_name} row {number}" if multiple_sheets
                else f"Row {number}"
            )
            row = build_row(
                location, cells, columns, layout, order, inferred
            )
            if row is not None:
                rows.append(row)

    if not rows:
        if skipped_sheets or not any(
            any(not all(is_blank(c) for c in cells) for _, cells in table)
            for _, table in tables
        ):
            found = closest_headings(tables)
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
        existing = load_existing(connection)

    flag_duplicates_and_donors(rows, existing)

    return ImportPreview(
        path=path,
        rows=rows,
        format_labels=format_labels,
        ignored_columns=ignored,
        skipped_sheets=skipped_sheets if multiple_sheets else [],
        existing=existing,
    )


def confirm_unknown_method(current_user, preview, row):
    """Save one row's unrecognized payment method as 'Other'.

    The original text is kept in the row's notes. Only changes the
    preview, never the database.
    """
    _require_upload(current_user)
    row.confirm_unknown_payment_method(preview.rows, preview.existing)
    preview.method_fixes += 1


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
            load_existing(connection)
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
            fixes = (
                f" {preview.method_fixes} unrecognized payment methods "
                "were set to Other during review."
                if preview.method_fixes else ""
            )
            log_event(
                connection, current_user, "donations_imported", "import",
                None,
                f"Imported {result.donations_added} donations from "
                f"'{clip(preview.filename, 80)}' "
                f"({', '.join(preview.format_labels)}; "
                f"{result.donors_created} new donors). Skipped "
                f"{result.skipped_duplicates} duplicates, "
                f"{result.skipped_other} already imported or voided, and "
                f"{result.skipped_problems} rows with problems.{fixes}",
            )

    return result
