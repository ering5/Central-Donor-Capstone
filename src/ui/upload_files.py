"""ui/upload_files.py
user can upload csv files from benevity, canadahelps, and their own excel files. The files will be validated and then imported into the database.
The user will be able to review the file before importing, and will be warned about duplicate or incomplete records. The user will be able to cancel the import if they wish.
"""

import customtkinter as ctk
from tkinter import filedialog, messagebox, ttk
import os

from db.auth import user_has_permission
from db.donations import format_amount
from db.importer import (
    ImportFileError, confirm_unknown_method, import_rows,
    parse_donation_file,
)
ALL_ROWS = "All rows"
NEEDS_ATTENTION = "Needs attention"

STATUS_LABELS = {
    "ready": "Ready",
    "duplicate": "Duplicate",
    "skipped": "Skipped",
    "error": "Problem",
}


class UploadFilesScreen(ctk.CTkFrame):

    def __init__(self, master, on_back, current_user):
        super().__init__(master)

        self.on_back = on_back
        self.current_user = current_user
        self.selected_file = None
        self.preview = None

        # Viewer accounts cannot import. The database layer enforces this
        # too; this keeps the interface honest.
        self.can_upload = user_has_permission(current_user, "upload_files")

        self.create_widgets()
        self.create_review_widgets()

    # ------------------------------------------------------------------
    # Step 1: choose a file
    # ------------------------------------------------------------------

    def create_widgets(self):
        self.scrollable_frame = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent"
        )
        self.scrollable_frame.pack(fill="both", expand=True)

        ctk.CTkLabel(
            self.scrollable_frame,
            text="Upload Files",
            font=("Arial", 28, "bold")
        ).pack(anchor="w", padx=25, pady=(25, 5))

        ctk.CTkLabel(
            self.scrollable_frame,
            text="Import donation records from an Excel or CSV file.",
            font=("Arial", 14)
        ).pack(anchor="w", padx=25, pady=(0, 25 if self.can_upload else 5))

        if not self.can_upload:
            ctk.CTkLabel(
                self.scrollable_frame,
                text="View-only account: you cannot import files.",
                text_color="gray"
            ).pack(anchor="w", padx=25, pady=(0, 20))

        # Main upload panel
        panel = ctk.CTkFrame(self.scrollable_frame, corner_radius=12)
        panel.pack(fill="x", padx=25, pady=10)

        ctk.CTkLabel(
            panel,
            text="Select a file to upload",
            font=("Arial", 20, "bold")
        ).pack(pady=(25, 10))

        ctk.CTkLabel(
            panel,
            text="Supported formats: .xlsx, .xls and .csv",
            text_color="gray"
        ).pack(pady=5)

        ctk.CTkLabel(
            panel,
            text="Your own list (columns: #  Date  Name  Address  Amount  "
                 "Method), a Benevity report, or a CanadaHelps data download",
            text_color="gray"
        ).pack(pady=(0, 5))

        self.browse_button = ctk.CTkButton(
            panel,
            text="Browse Files",
            width=200,
            height=40,
            state="normal" if self.can_upload else "disabled",
            command=self.browse_file
        )
        self.browse_button.pack(pady=20)

        self.file_label = ctk.CTkLabel(
            panel,
            text="No file selected",
            wraplength=500
        )
        self.file_label.pack(padx=20, pady=(0, 15))

        self.upload_button = ctk.CTkButton(
            panel,
            text="Continue to Import",
            width=200,
            height=40,
            state="disabled",
            command=self.import_file
        )
        self.upload_button.pack(pady=(0, 25))

        # Instructions
        ctk.CTkLabel(
            self.scrollable_frame,
            text="Before importing",
            font=("Arial", 18, "bold")
        ).pack(anchor="w", padx=25, pady=(25, 10))

        instructions = (
            "1. Select your Excel or CSV file.\n"
            "2. Review the file before importing.\n"
            "3. Confirm that the columns match the expected format.\n"
            "4. Check for duplicate or incomplete records."
        )

        ctk.CTkLabel(
            self.scrollable_frame,
            text=instructions,
            justify="left",
            font=("Arial", 14)
        ).pack(anchor="w", padx=30, pady=(0, 20))

        ctk.CTkButton(
            self.scrollable_frame,
            text="Back to Dashboard",
            fg_color="gray",
            hover_color="dim gray",
            command=self.on_back
        ).pack(anchor="w", padx=25, pady=10)

    def browse_file(self):

        if not self.can_upload:
            return

        file_path = filedialog.askopenfilename(
            title="Select a donation records file",
            filetypes=[
                ("Supported files", "*.xlsx *.xls *.csv"),
                ("Excel files", "*.xlsx *.xls"),
                ("CSV files", "*.csv"),
                ("All files", "*.*")
            ]
        )

        if not file_path:
            return

        extension = os.path.splitext(file_path)[1].lower()

        if extension not in (".xlsx", ".xls", ".csv"):
            messagebox.showerror(
                "Unsupported File",
                "Please select an Excel or CSV file."
            )
            return

        self.selected_file = file_path

        self.file_label.configure(
            text=f"Selected file: {os.path.basename(file_path)}"
        )

        self.upload_button.configure(state="normal")

    def import_file(self):
        """Read and check the file, then show it for review.

        Nothing is saved to the database at this point.
        """

        if not self.selected_file:
            return

        if not self.can_upload:
            return

        self.upload_button.configure(text="Reading file...", state="disabled")
        self.update_idletasks()

        try:
            preview = parse_donation_file(
                self.current_user, self.selected_file
            )
        except ImportFileError as exc:
            messagebox.showerror("Cannot Read File", str(exc), parent=self)
            return
        except PermissionError as exc:
            messagebox.showerror("Not Allowed", str(exc), parent=self)
            return
        except Exception as exc:
            messagebox.showerror(
                "Cannot Read File",
                f"Something went wrong while reading the file:\n\n{exc}",
                parent=self
            )
            return
        finally:
            self.upload_button.configure(
                text="Continue to Import", state="normal"
            )

        self.preview = preview
        self.show_review()

    # ------------------------------------------------------------------
    # Step 2: review and confirm
    # ------------------------------------------------------------------

    def create_review_widgets(self):
        """Build the review panel (hidden until a file has been read)."""

        self.review_frame = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent"
        )

        ctk.CTkLabel(
            self.review_frame,
            text="Review Import",
            font=("Arial", 28, "bold")
        ).pack(anchor="w", padx=25, pady=(25, 5))

        self.review_file_label = ctk.CTkLabel(
            self.review_frame, text="", font=("Arial", 14)
        )
        self.review_file_label.pack(anchor="w", padx=25, pady=(0, 10))

        self.summary_label = ctk.CTkLabel(
            self.review_frame,
            text="",
            font=("Arial", 14, "bold"),
            justify="left",
            wraplength=900
        )
        self.summary_label.pack(anchor="w", padx=25, pady=(0, 2))

        self.note_label = ctk.CTkLabel(
            self.review_frame,
            text="",
            text_color="gray",
            justify="left",
            wraplength=900
        )
        self.note_label.pack(anchor="w", padx=25, pady=(0, 8))

        # Filter and duplicate option
        options = ctk.CTkFrame(self.review_frame, fg_color="transparent")
        options.pack(fill="x", padx=25, pady=(0, 8))

        ctk.CTkLabel(options, text="Show:").pack(side="left", padx=(0, 8))

        self.filter_menu = ctk.CTkSegmentedButton(
            options,
            values=[NEEDS_ATTENTION, ALL_ROWS],
            command=lambda _choice: self.refresh_table()
        )
        self.filter_menu.set(NEEDS_ATTENTION)
        self.filter_menu.pack(side="left", padx=(0, 20))

        self.include_duplicates = ctk.BooleanVar(value=False)
        self.duplicates_checkbox = ctk.CTkCheckBox(
            options,
            text="Also import rows marked Duplicate",
            variable=self.include_duplicates,
            command=self.update_import_button
        )
        self.duplicates_checkbox.pack(side="left")

        # Table
        table_frame = ctk.CTkFrame(self.review_frame)
        table_frame.pack(fill="both", expand=True, padx=25, pady=(0, 10))

        columns = (
            "row", "status", "receipt", "date", "name", "address",
            "amount", "method", "issues"
        )

        self.table = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            selectmode="browse"
        )

        headings = {
            "row": "Row", "status": "Status", "receipt": "Receipt #",
            "date": "Date",
            "name": "Name", "address": "Address", "amount": "Amount",
            "method": "Method", "issues": "Notes"
        }
        for key, text in headings.items():
            self.table.heading(key, text=text)

        self.table.column("row", width=125, stretch=False)
        self.table.column("status", width=85, anchor="center", stretch=False)
        self.table.column("receipt", width=85, anchor="center", stretch=False)
        self.table.column("date", width=95, anchor="center", stretch=False)
        self.table.column("name", width=140)
        self.table.column("address", width=170)
        self.table.column("amount", width=90, anchor="e", stretch=False)
        self.table.column("method", width=75, stretch=False)
        self.table.column("issues", width=300)

        self.table.tag_configure("error", foreground="#b33a3a")
        self.table.tag_configure("duplicate", foreground="#b36b00")
        self.table.tag_configure("skipped", foreground="gray")
        self.table.tag_configure("warning", foreground="#7a6200")

        scrollbar = ttk.Scrollbar(
            table_frame, orient="vertical", command=self.table.yview
        )
        self.table.configure(yscrollcommand=scrollbar.set)

        self.table.pack(
            side="left", fill="both", expand=True, padx=(10, 0), pady=10
        )
        scrollbar.pack(side="right", fill="y", padx=(0, 10), pady=10)

        # Full text of the selected row's notes
        self.issue_box = ctk.CTkTextbox(
            self.review_frame, height=60, wrap="word"
        )
        self.issue_box.pack(fill="x", padx=25, pady=(0, 10))
        self.table.bind("<<TreeviewSelect>>", self.show_selected_issue)
                # Quick fix for an unrecognized payment method
        fix_frame = ctk.CTkFrame(self.review_frame)
        fix_frame.pack(fill="x", padx=25, pady=(0, 10))

        self.fix_label = ctk.CTkLabel(
            fix_frame, text="", wraplength=620, justify="left", anchor="w"
        )
        self.fix_label.pack(
            side="left", fill="x", expand=True, padx=15, pady=10
        )

        self.fix_button = ctk.CTkButton(
            fix_frame,
            text="Set Method to Other...",
            width=200,
            command=self.fix_selected_method
        )
        self.fix_button.pack(side="right", padx=15, pady=10)
        self.update_fix_bar(None)
        buttons = ctk.CTkFrame(self.review_frame, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=(0, 25))

        self.confirm_button = ctk.CTkButton(
            buttons,
            text="Import Records",
            width=200,
            height=40,
            command=self.confirm_import
        )
        self.confirm_button.pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            buttons,
            text="Cancel Import",
            width=160,
            height=40,
            fg_color="gray",
            hover_color="dim gray",
            command=self.cancel_import
        ).pack(side="left")

    def update_summary(self):
        """Refresh the summary, notes and duplicate checkbox."""

        preview = self.preview
        if preview is None:
            return

        self.review_file_label.configure(
            text=f"File: {preview.filename}   "
                 f"(recognized as: {', '.join(preview.format_labels)})"
        )

        parts = [f"{len(preview.rows):,} rows read: {preview.ready:,} ready"]
        if preview.duplicates:
            parts.append(
                f"{preview.duplicates:,} "
                f"{'duplicate' if preview.duplicates == 1 else 'duplicates'}"
            )
        if preview.skipped:
            parts.append(
                f"{preview.skipped:,} skipped (already imported or voided)"
            )
        if preview.errors:
            parts.append(
                f"{preview.errors:,} with problems (will not be imported)"
            )
        summary = ", ".join(parts) + "."
        if preview.with_warnings:
            summary += (
                f"  {preview.with_warnings:,} ready rows have warnings."
            )
        self.summary_label.configure(text=summary)

        notes = []
        if any(label != "Charity list" for label in preview.format_labels):
            notes.append(
                "Benevity and CanadaHelps donations are saved as already "
                "receipted, because those platforms issue the tax receipt "
                "themselves. Contact details such as email and phone, and "
                "fees, are not imported."
            )
        if "Charity list" in preview.format_labels:
            notes.append(
                "Rows with a receipt number (#) are saved as already "
                "receipted, and receipt numbers cannot be used twice."
            )
        if preview.method_fixes:
            notes.append(
                f"{preview.method_fixes:,} unrecognized payment "
                f"{'method was' if preview.method_fixes == 1 else 'methods were'}"
                " set to Other (the original text is in the notes). "
                "Your file itself is not changed."
            )
        if preview.ignored_columns:
            notes.append(
                "Columns not used: " + ", ".join(preview.ignored_columns)
                + "."
            )
        if preview.skipped_sheets:
            notes.append(
                "Sheets skipped (no matching columns): "
                + ", ".join(preview.skipped_sheets) + "."
            )
        if preview.errors:
            notes.append(
                "Rows with problems are skipped. Fix them in your file "
                "and import it again; rows already imported are skipped "
                "or marked as duplicates."
            )
        self.note_label.configure(text="  ".join(notes))

        if preview.duplicates:
            self.duplicates_checkbox.pack(side="left")
        else:
            self.duplicates_checkbox.pack_forget()

    def show_review(self):
        """Switch from the file picker to the review panel."""

        preview = self.preview
        if preview is None:
            return

        self.include_duplicates.set(False)
        self.update_summary()

        needs_attention = (
            preview.errors or preview.duplicates or preview.skipped
            or preview.with_warnings
        )
        self.filter_menu.set(NEEDS_ATTENTION if needs_attention else ALL_ROWS)

        self.refresh_table()
        self.update_import_button()

        self.scrollable_frame.pack_forget()
        self.review_frame.pack(fill="both", expand=True)
    def refresh_table(self):

        preview = self.preview
        if preview is None:
            return

        for item in self.table.get_children():
            self.table.delete(item)

        only_attention = self.filter_menu.get() == NEEDS_ATTENTION

        for index, row in enumerate(preview.rows):

            flagged = row.status != "ready" or bool(row.warnings)
            if only_attention and not flagged:
                continue

            if row.status == "error":
                tag = "error"
            elif row.status == "duplicate":
                tag = "duplicate"
            elif row.status == "skipped":
                tag = "skipped"
            elif row.warnings:
                tag = "warning"
            else:
                tag = ""

            self.table.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    row.location,
                    STATUS_LABELS[row.status],
                    row.receipt_ref,
                    row.donation_date,
                    row.name,
                    row.address,
                    format_amount(row.amount_cents)
                    if row.amount_cents else "",
                    row.method,
                    row.issues()
                ),
                tags=(tag,) if tag else ()
            )

        self.set_issue_text("Select a row to see its notes.")
        self.update_fix_bar(None)
    
    def set_issue_text(self, text):
        self.issue_box.configure(state="normal")
        self.issue_box.delete("1.0", "end")
        self.issue_box.insert("1.0", text)
        self.issue_box.configure(state="disabled")

    def show_selected_issue(self, event=None):

        selected = self.table.selection()
        preview = self.preview
        if not selected or preview is None:
            return

        row = preview.rows[int(selected[0])]
        self.set_issue_text(row.issues() or "No problems found in this row.")
        self.update_fix_bar(row)

    def importable_count(self):
        preview = self.preview
        if preview is None:
            return 0

        count = preview.ready
        if self.include_duplicates.get():
            count += preview.duplicates
        return count

    def update_import_button(self):

        count = self.importable_count()

        self.confirm_button.configure(
            text=f"Import {count:,} {'Record' if count == 1 else 'Records'}",
            state="normal" if count else "disabled"
        )

    def confirm_import(self):

        preview = self.preview
        if preview is None:
            return

        count = self.importable_count()
        if not count:
            return

        confirmed = messagebox.askyesno(
            "Import Records",
            f"Import {count:,} donation "
            f"{'record' if count == 1 else 'records'} from "
            f"{preview.filename}?\n\n"
            "Imported records cannot be removed from within the program, "
            "so check the review list first.",
            parent=self
        )
        if not confirmed:
            return

        self.confirm_button.configure(text="Importing...", state="disabled")
        self.update_idletasks()

        try:
            result = import_rows(
                self.current_user,
                preview,
                include_duplicates=self.include_duplicates.get()
            )
        except Exception as exc:
            messagebox.showerror(
                "Import Failed",
                f"The import could not be completed and nothing was "
                f"saved.\n\n{exc}",
                parent=self
            )
            self.update_import_button()
            return

        message = (
            f"Imported {result.donations_added:,} donation "
            f"{'record' if result.donations_added == 1 else 'records'}"
            f" ({result.donors_created:,} new "
            f"{'donor' if result.donors_created == 1 else 'donors'})."
        )
        if result.skipped_other:
            message += (
                f"\nSkipped {result.skipped_other:,} already imported or "
                "voided."
            )
        if result.skipped_duplicates:
            message += (
                f"\nSkipped {result.skipped_duplicates:,} "
                f"{'duplicate' if result.skipped_duplicates == 1 else 'duplicates'}."
            )
        if result.skipped_problems:
            message += (
                f"\nSkipped {result.skipped_problems:,} rows with problems."
            )
        message += "\n\nYou can see them under Donor Records."

        messagebox.showinfo("Import Complete", message, parent=self)

        self.return_to_file_picker()

    def cancel_import(self):
        """Leave the review without saving anything."""
        self.return_to_file_picker()

    def return_to_file_picker(self):

        self.preview = None
        self.selected_file = None

        self.file_label.configure(text="No file selected")
        self.upload_button.configure(state="disabled")

        self.review_frame.pack_forget()
        self.scrollable_frame.pack(fill="both", expand=True)

    def update_fix_bar(self, row):
        """Offer the quick fix only for an unrecognized payment method."""

        if self.can_upload and row is not None and row.can_confirm_unknown_method:
            self.fix_label.configure(
                text=f"The payment method \"{row.unknown_method}\" is not "
                     "recognized. You can save this donation as \"Other\" "
                     "and keep the original text in its notes."
            )
            self.fix_button.configure(state="normal")
        else:
            self.fix_label.configure(
                text="To fix an unrecognized payment method, select its "
                     "row in the list above."
            )
            self.fix_button.configure(state="disabled")

    def fix_selected_method(self):
        """Set the selected row's payment method to Other, after asking."""

        preview = self.preview
        selected = self.table.selection()
        if preview is None or not selected:
            return

        index = int(selected[0])
        row = preview.rows[index]
        if not row.can_confirm_unknown_method:
            return

        amount = format_amount(row.amount_cents) if row.amount_cents else "no amount"
        confirmed = messagebox.askyesno(
            "Change Payment Method",
            f"{row.location}: {row.name or 'unnamed donor'}, "
            f"{row.donation_date or 'no date'}, {amount}\n\n"
            f"The payment method \"{row.unknown_method}\" is not "
            "recognized.\n\n"
            "Save this donation with the payment method \"Other\" and add "
            f"\"Payment method: {row.unknown_method}\" to its notes?",
            parent=self
        )
        if not confirmed:
            return

        try:
            confirm_unknown_method(self.current_user, preview, row)
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Change Method", str(exc), parent=self)
            return

        self.update_summary()
        self.refresh_table()
        self.update_import_button()

        if row.status == "error":
            messagebox.showinfo(
                "Payment Method Changed",
                "The payment method was changed, but this row has other "
                "problems and will not be imported until they are fixed "
                "in your file.",
                parent=self
            )

        self.select_next_fixable(index)

    def select_next_fixable(self, after_index):
        """Select the next row that can still be fixed, to speed up a run
        of them."""

        preview = self.preview
        if preview is None:
            return

        fixable = [
            i for i, r in enumerate(preview.rows)
            if r.can_confirm_unknown_method
        ]
        ordered = (
            [i for i in fixable if i > after_index]
            + [i for i in fixable if i <= after_index]
        )
        for i in ordered:
            iid = str(i)
            if self.table.exists(iid):
                self.table.selection_set(iid)
                self.table.focus(iid)
                self.table.see(iid)
                return