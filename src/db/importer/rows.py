"""Turning spreadsheet rows into ImportRow objects, one builder per layout."""

from db.audit import clip
from db.donations import format_amount, parse_amount_to_cents

from .constants import MAX_NOTES, METHOD_ALIASES, VOIDED_VALUES
from .models import ImportRow
from .readers import cell_text, is_blank
from .values import (
    amount_text,
    is_zero_or_blank,
    parse_import_amount,
    parse_import_date,
    parse_import_method,
)


def _set_date(row, value, layout, order, inferred):
    try:
        row.donation_date, assumed = parse_import_date(value, order)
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
    row.receipt_ref = cell_text(get("number"))
    row.pre_receipted = bool(row.receipt_ref)

    if len(row.receipt_ref) > 50:
        row.errors.append("The receipt number is longer than 50 characters.")
    elif not row.receipt_ref:
        row.warnings.append(
            "No receipt number (#). The program will treat this donation "
            "as not yet receipted."
        )

    row.name = cell_text(get("name"))
    row.address = cell_text(get("address"))

    _check_name_and_address(row)
    if not row.address and not row.errors:
        row.warnings.append(
            "No address, so a tax receipt cannot be addressed."
        )

    for attribute, parser, name in (
        ("amount_cents", parse_import_amount, "amount"),
        ("method", parse_import_method, "method"),
    ):
        value = get(name)
        try:
            setattr(row, attribute, parser(value))
        except ValueError as exc:
            if attribute == "method":
                method_text = cell_text(value)
                if (
                    method_text
                    and METHOD_ALIASES.get(method_text.lower()) is None
                ):
                    row.unknown_method = method_text
            row.errors.append(str(exc))


def _build_benevity_row(row, get, layout):
    row.method = "Online"
    row.pre_receipted = True
    row.external_id = cell_text(get("external_id"))

    notes = []

    currency = cell_text(get("currency")).upper()
    if currency and currency != "CAD":
        row.errors.append(
            f"The donation is in {currency}; only Canadian dollar (CAD) "
            "donations can be imported."
        )

    _set_platform_donor(
        row,
        cell_text(get("first")), cell_text(get("last")),
        "",
        [
            cell_text(get("address1")), cell_text(get("city")),
            cell_text(get("province")), cell_text(get("postal")),
        ],
        cell_text(get("country")),
    )
    _check_name_and_address(row)

    company = cell_text(get("company"))
    if company:
        notes.append(f"Company: {company}")

    match_cents = 0
    try:
        if not is_blank(get("match")):
            match_cents = parse_amount_to_cents(amount_text(get("match")))
    except ValueError:
        row.warnings.append("The match amount was not understood.")

    try:
        row.amount_cents = parse_import_amount(get("amount"))
    except ValueError as exc:
        if match_cents > 0 and is_zero_or_blank(get("amount")):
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
    row.external_id = cell_text(get("external_id"))
    row.receipt_ref = cell_text(get("receipt"))

    notes = []

    _set_platform_donor(
        row,
        cell_text(get("first")), cell_text(get("last")),
        cell_text(get("company")),
        [
            cell_text(get("address1")), cell_text(get("address2")),
            cell_text(get("city")), cell_text(get("province")),
            cell_text(get("postal")),
        ],
        cell_text(get("country")),
    )
    _check_name_and_address(row)

    company = cell_text(get("company"))
    if company and row.name != company and row.name != "Anonymous":
        notes.append(f"Company: {company}")

    try:
        row.amount_cents = parse_import_amount(get("amount"))
    except ValueError as exc:
        row.errors.append(str(exc))

    if row.amount_cents and not is_blank(get("receiptable")):
        try:
            receiptable = parse_amount_to_cents(amount_text(get("receiptable")))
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
        text = cell_text(get(key))
        if text:
            notes.append(f"{label}: {text}")

    if not row.external_id:
        row.warnings.append(
            "No transaction number, so repeat imports cannot be "
            "recognized exactly."
        )

    row.notes = clip("; ".join(notes), MAX_NOTES)


def build_row(location, cells, columns, layout, order, inferred):
    """Build one ImportRow, or None for a totals/footer line."""

    def get(name):
        column = columns.get(name)
        if column is None or column >= len(cells):
            return None
        return cells[column]

    if layout.key != "direct" and all(
        is_blank(get(name)) for name in ("external_id", "date", "amount")
    ):
        # Totals or footer lines at the end of a platform report.
        return None

    row = ImportRow(location=location, source=layout.key)

    if (
        layout.key == "canadahelps"
        and cell_text(get("voided")).lower() in VOIDED_VALUES
    ):
        row.skip_note = "Voided or refunded transaction."
        row.external_id = cell_text(get("external_id"))
        row.name = " ".join(
            part for part in (
                cell_text(get("first")), cell_text(get("last"))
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
