"""Export donation records to an Excel workbook (.xlsx).

The first six columns (#, Date, Name, Address, Amount, Method) follow the
charity's own spreadsheet layout. Dates are real Excel dates and amounts are
real numbers, so the sheet can be sorted, filtered and totalled in Excel.

Donor names, addresses and notes come from outside sources, so any text that
looks like an Excel formula (starting with = + - or @) is stored strictly as
text and can never run.

Exporting copies personal information out of the program, so it needs the
export_records permission and every export is written to the activity log.
"""

import os
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from db.audit import log_event
from db.auth import user_has_permission
from db.donations import SOURCE_LABELS, format_amount, list_donations
from db.encryption import database_session

HEADERS = (
    "#", "Date", "Name", "Address", "Amount", "Method",
    "Source", "Receipt status", "Notes",
)
COLUMN_WIDTHS = (9, 12, 28, 44, 14, 11, 14, 24, 44)

MONEY_FORMAT = '"$"#,##0.00'
DATE_FORMAT = "yyyy-mm-dd"

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(bold=True, color="FFFFFF")


class ExportError(Exception):
    """An export problem. The message is meant for the user."""


def default_export_name():
    return f"Donations-{date.today().isoformat()}.xlsx"


def receipt_status(donation):
    """Plain-language receipt status for one donation."""
    source = donation["source"]

    if source == "benevity":
        return "Issued by Benevity"
    if source == "canadahelps":
        return "Issued by CanadaHelps"
    if donation["receipt_ref"]:
        return "Issued"
    if donation["pre_receipted"]:
        return "Voided (not re-issued)"
    return "Not yet issued"


def _receipt_cell(reference):
    """Receipt numbers that are plain numbers are stored as numbers."""
    if reference.isdigit() and (reference == "0" or not reference.startswith("0")):
        return int(reference)
    return reference or None


def _set_text(sheet, row, column, value):
    """Write text that is always treated as text, never as a formula."""
    cell = sheet.cell(row=row, column=column, value=value)
    if isinstance(value, str):
        cell.data_type = "s"
    return cell


def _money(cents):
    return Decimal(cents).scaleb(-2)


def _build_workbook(donations, current_user, scope_note):
    workbook = Workbook()
    document_properties = workbook.properties
    if document_properties is None:
        from openpyxl.packaging.core import DocumentProperties

        document_properties = DocumentProperties()
        workbook.properties = document_properties
    assert document_properties is not None
    document_properties.creator = "Central Donor"
    document_properties.title = "Donations"

    # ----- Donations sheet
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Donations"

    for column, heading in enumerate(HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=heading)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for row_number, donation in enumerate(donations, start=2):
        receipt = _receipt_cell(donation["receipt_ref"])
        if isinstance(receipt, str):
            _set_text(sheet, row_number, 1, receipt)
        else:
            sheet.cell(row=row_number, column=1, value=receipt)

        date_cell = sheet.cell(
            row=row_number, column=2,
            value=date.fromisoformat(donation["date"]),
        )
        date_cell.number_format = DATE_FORMAT

        _set_text(sheet, row_number, 3, donation["name"])
        _set_text(sheet, row_number, 4, donation["address"])

        amount_cell = sheet.cell(
            row=row_number, column=5, value=_money(donation["amount_cents"])
        )
        amount_cell.number_format = MONEY_FORMAT

        _set_text(sheet, row_number, 6, donation["method"])
        _set_text(
            sheet, row_number, 7,
            SOURCE_LABELS.get(donation["source"], donation["source"]),
        )
        _set_text(sheet, row_number, 8, receipt_status(donation))
        _set_text(sheet, row_number, 9, donation["notes"])

    for column, width in enumerate(COLUMN_WIDTHS, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{len(donations) + 1}"

    # ----- Summary sheet (fixed values at the time of export)
    summary = workbook.create_sheet("Summary")
    total_cents = sum(d["amount_cents"] for d in donations)

    summary.column_dimensions["A"].width = 30
    summary.column_dimensions["B"].width = 18
    summary.column_dimensions["C"].width = 18

    summary["A1"] = "Donations export"
    summary["A1"].font = Font(bold=True, size=14)

    facts = (
        ("Exported on", datetime.now().strftime("%Y-%m-%d %H:%M")),
        ("Exported by", current_user["username"]),
        ("Included", scope_note or "All donations"),
        ("Number of donations", len(donations)),
        ("Earliest gift", donations[0]["date"]),
        ("Latest gift", donations[-1]["date"]),
    )
    row = 3
    for label, value in facts:
        summary.cell(row=row, column=1, value=label)
        _set_text(summary, row, 2, value)
        row += 1

    summary.cell(row=row, column=1, value="Total").font = Font(bold=True)
    total_cell = summary.cell(row=row, column=2, value=_money(total_cents))
    total_cell.number_format = MONEY_FORMAT
    total_cell.font = Font(bold=True)
    row += 2

    for title, key in (
        ("Total by payment method", lambda d: d["method"]),
        ("Total by source",
         lambda d: SOURCE_LABELS.get(d["source"], d["source"])),
        ("Total by year", lambda d: d["date"][:4]),
    ):
        totals = defaultdict(lambda: [0, 0])
        for donation in donations:
            entry = totals[key(donation)]
            entry[0] += 1
            entry[1] += donation["amount_cents"]

        summary.cell(row=row, column=1, value=title).font = Font(bold=True)
        summary.cell(row=row, column=2, value="Donations").font = Font(bold=True)
        summary.cell(row=row, column=3, value="Total").font = Font(bold=True)
        row += 1

        for name in sorted(totals):
            _set_text(summary, row, 1, name)
            summary.cell(row=row, column=2, value=totals[name][0])
            money = summary.cell(row=row, column=3, value=_money(totals[name][1]))
            money.number_format = MONEY_FORMAT
            row += 1
        row += 1

    summary.cell(
        row=row, column=1,
        value="These totals are fixed at the time of the export.",
    ).font = Font(italic=True, color="808080")

    return workbook, total_cents


def export_donations(
    current_user, destination, donation_ids=None, scope_note=""
):
    """Save donations to an Excel file.

    donation_ids limits the export to those donations (for example the ones
    matching a search); None exports everything. scope_note describes the
    selection and is written on the Summary sheet and in the activity log.

    Returns {"path", "count", "total_cents"}.
    """
    if not user_has_permission(current_user, "export_records"):
        raise PermissionError(
            "Your account can view records but cannot export them."
        )

    destination = Path(destination)
    if destination.suffix.lower() != ".xlsx":
        destination = destination.with_name(destination.name + ".xlsx")

    if not destination.parent.is_dir():
        raise ExportError(f"The folder {destination.parent} does not exist.")

    donations = list_donations(current_user)
    if donation_ids is not None:
        wanted = set(donation_ids)
        donations = [d for d in donations if d["id"] in wanted]

    if not donations:
        raise ExportError("There are no donations to export.")

    donations.sort(key=lambda d: (d["date"], d["id"]))

    workbook, total_cents = _build_workbook(donations, current_user, scope_note)

    partial = destination.with_name(destination.name + ".partial")
    try:
        workbook.save(partial)
        os.replace(partial, destination)
    except PermissionError as exc:
        raise ExportError(
            f"The file {destination.name} could not be saved. If it is open "
            "in Excel, close it and try again."
        ) from exc
    except OSError as exc:
        raise ExportError(
            f"The file could not be saved to {destination.parent}: "
            f"{exc.strerror or exc}."
        ) from exc
    finally:
        try:
            if partial.exists():
                partial.unlink()
        except OSError:
            pass

    with database_session() as connection:
        log_event(
            connection, current_user, "donations_exported", "export", None,
            f"Exported {len(donations)} donations totalling "
            f"{format_amount(total_cents)} to '{destination.name}'"
            + (f" ({scope_note})." if scope_note else "."),
        )

    return {
        "path": destination,
        "count": len(donations),
        "total_cents": total_cents,
    }