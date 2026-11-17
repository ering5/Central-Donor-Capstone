"""Data classes shared by the importer and the review screen."""

import os
from dataclasses import dataclass, field

from db.audit import clip

from .constants import MAX_NOTES, UNKNOWN_METHOD_PREFIX
from .duplicates import flag_duplicates_and_donors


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
    unknown_method: str = ""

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

    @property
    def can_confirm_unknown_method(self):
        """True if the quick fix (method -> Other) applies to this row."""
        return bool(self.unknown_method) and any(
            error.startswith(UNKNOWN_METHOD_PREFIX) for error in self.errors
        )

    def issues(self):
        notes = list(self.errors)
        if self.skip_note:
            notes.append(self.skip_note)
        if self.duplicate_note:
            notes.append(self.duplicate_note)
        notes.extend(self.warnings)
        return "; ".join(notes)

    def confirm_unknown_payment_method(self, rows, existing):
        if not self.unknown_method:
            raise ValueError("This row has no unknown payment method.")

        method_error = next(
            (
                error for error in self.errors
                if error.startswith(UNKNOWN_METHOD_PREFIX)
            ),
            None,
        )
        if method_error is None:
            raise ValueError("This row has no unconfirmed method error.")

        if not any(row is self for row in rows):
            raise ValueError("This row is not part of the import preview.")

        was_error = self.status == "error"
        self.errors.remove(method_error)
        self.method = "Other"
        note = f"Payment method: {self.unknown_method}"
        self.notes = clip(
            "; ".join(part for part in (self.notes, note) if part),
            MAX_NOTES,
        )

        if was_error and self.status != "error":
            for row in rows:
                row.duplicate_note = ""
            flag_duplicates_and_donors(rows, existing)


@dataclass
class ImportPreview:
    path: str
    rows: list
    format_labels: list = field(default_factory=list)
    ignored_columns: list = field(default_factory=list)
    skipped_sheets: list = field(default_factory=list)
    # Existing donors/donations, kept so a row can be re-checked after a
    # quick fix without going back to the database.
    existing: tuple = field(default=None, repr=False)
    method_fixes: int = 0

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
