import os
import subprocess
import sys

import customtkinter as ctk
from tkinter import filedialog, ttk, messagebox

from db.auth import user_has_permission
from db.donations import SOURCE_LABELS, format_amount, list_donations
from db.exporter import ExportError, default_export_name, export_donations
from ui.donation_dialog import DonationDialog


def open_path(path):
    """Open a file with the computer's default program."""
    path = str(path)

    try:
        if hasattr(os, "startfile"):
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except OSError as exc:
        messagebox.showerror(
            "Cannot Open", f"The file could not be opened:\n{exc}"
        )


class DonorRecordsScreen(ctk.CTkFrame):

    def __init__(self, master, on_back, current_user):
        super().__init__(master)

        self.on_back = on_back
        self.current_user = current_user

        # Viewer accounts can look at and search records, nothing more.
        # The database layer enforces this too; this just keeps the
        # interface honest.
        self.can_edit = user_has_permission(current_user, "edit_records")
        self.can_export = user_has_permission(current_user, "export_records")

        self.donations = []
        self.visible_donations = []
        self.donations_by_id = {}

        self.create_widgets()
        self.load_donations()

    def create_widgets(self):

        # Screen heading
        heading = ctk.CTkLabel(
            self,
            text="Donor Records",
            font=("Arial", 28, "bold")
        )
        heading.pack(anchor="w", padx=25, pady=(25, 5))

        subtitle = ctk.CTkLabel(
            self,
            text="Search and manage donation records.",
            font=("Arial", 14)
        )
        subtitle.pack(anchor="w", padx=25, pady=(0, 20 if self.can_edit else 5))

        if not self.can_edit:
            ctk.CTkLabel(
                self,
                text="View-only account: you can search and view records, "
                     "but not add, change or export them.",
                text_color="gray"
            ).pack(anchor="w", padx=25, pady=(0, 15))

        # Search bar
        search_frame = ctk.CTkFrame(self, fg_color="transparent")
        search_frame.pack(fill="x", padx=25, pady=5)

        self.search_entry = ctk.CTkEntry(
            search_frame,
            placeholder_text="Search by name, address, date, method or notes...",
            height=38
        )
        self.search_entry.pack(
            side="left", fill="x", expand=True, padx=(0, 10)
        )

        self.search_entry.bind(
            "<KeyRelease>", self.search_donations
        )

        self.add_button = ctk.CTkButton(
            search_frame,
            text="+ Add Donation",
            height=38,
            state="normal" if self.can_edit else "disabled",
            command=self.add_donation
        )
        self.add_button.pack(side="right")

        # Action buttons
        action_frame = ctk.CTkFrame(self, fg_color="transparent")
        action_frame.pack(fill="x", padx=25, pady=10)

        self.edit_button = ctk.CTkButton(
            action_frame,
            text="Edit Selected",
            width=130,
            state="normal" if self.can_edit else "disabled",
            command=self.edit_donation
        )
        self.edit_button.pack(side="left", padx=(0, 10))

        self.export_button = ctk.CTkButton(
            action_frame,
            text="Export to Excel",
            width=140,
            state="normal" if self.can_export else "disabled",
            command=self.export_to_excel
        )
        self.export_button.pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            action_frame,
            text="Back to Dashboard",
            width=160,
            fg_color="gray",
            hover_color="dim gray",
            command=self.on_back
        ).pack(side="left")

        # Table container
        table_frame = ctk.CTkFrame(self)
        table_frame.pack(
            fill="both", expand=True, padx=25, pady=(5, 25)
        )

        columns = (
            "number",
            "date",
            "name",
            "address",
            "amount",
            "method",
            "source",
            "notes"
        )

        self.table = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            selectmode="browse"
        )

        # Column headings and widths
        self.table.heading("number", text="Receipt #")
        self.table.heading("date", text="Date")
        self.table.heading("name", text="Name")
        self.table.heading("address", text="Address")
        self.table.heading("amount", text="Amount")
        self.table.heading("method", text="Method")
        self.table.heading("source", text="Source")
        self.table.heading("notes", text="Notes")

        self.table.column("number", width=85, anchor="center")
        self.table.column("date", width=105, anchor="center")
        self.table.column("name", width=150)
        self.table.column("address", width=200)
        self.table.column("amount", width=100, anchor="e")
        self.table.column("method", width=90)
        self.table.column("source", width=95)
        self.table.column("notes", width=180)

        # Double-clicking a row opens it for editing (editors only)
        if self.can_edit:
            self.table.bind("<Double-1>", self.on_row_double_click)

        # Scrollbar for larger lists
        scrollbar = ttk.Scrollbar(
            table_frame,
            orient="vertical",
            command=self.table.yview
        )
        self.table.configure(yscrollcommand=scrollbar.set)

        self.table.pack(
            side="left", fill="both", expand=True, padx=(10, 0), pady=10
        )
        scrollbar.pack(side="right", fill="y", padx=(0, 10), pady=10)

    def load_donations(self):
        """Reload every record from the database, keeping the search."""

        try:
            self.donations = list_donations(self.current_user)
        except Exception as exc:
            self.donations = []
            messagebox.showerror(
                "Could Not Load Records", str(exc), parent=self
            )

        self.donations_by_id = {d["id"]: d for d in self.donations}
        self.search_donations()

    def display_donations(self, donations=None):

        # Remove existing rows
        for item in self.table.get_children():
            self.table.delete(item)

        # Display either all records or filtered records
        if donations is None:
            donations = self.donations

        self.visible_donations = donations

        for donation in donations:
            self.table.insert(
                "",
                "end",
                iid=str(donation["id"]),
                values=(
                    donation["receipt_ref"],
                    donation["date"],
                    donation["name"],
                    donation["address"],
                    format_amount(donation["amount_cents"]),
                    donation["method"],
                    SOURCE_LABELS.get(donation["source"], donation["source"]),
                    donation["notes"]
                )
            )

    def search_donations(self, event=None):

        search_text = self.search_entry.get().strip().lower()

        filtered_donations = []

        for donation in self.donations:
            searchable_text = " ".join((
                donation["receipt_ref"],
                donation["date"],
                donation["name"],
                donation["address"],
                format_amount(donation["amount_cents"]),
                donation["method"],
                SOURCE_LABELS.get(donation["source"], donation["source"]) or "",
                donation["notes"]
            )).lower()

            if search_text in searchable_text:
                filtered_donations.append(donation)

        self.display_donations(filtered_donations)

    def get_selected_donation(self):

        selected = self.table.selection()

        if not selected:
            messagebox.showwarning(
                "No Record Selected",
                "Please select a donation record first.",
                parent=self
            )
            return None

        return self.donations_by_id.get(int(selected[0]))

    def check_can_edit(self):

        if not self.can_edit:
            messagebox.showwarning(
                "View-Only Account",
                "Your account can view records but cannot add or "
                "change them.",
                parent=self
            )
            return False

        return True

    def add_donation(self):

        if not self.check_can_edit():
            return

        DonationDialog(
            self,
            self.current_user,
            on_saved=self.load_donations
        )

    def edit_donation(self):

        if not self.check_can_edit():
            return

        donation = self.get_selected_donation()
        if donation is None:
            return

        DonationDialog(
            self,
            self.current_user,
            on_saved=self.load_donations,
            donation=donation
        )

    def export_to_excel(self):
        """Save the donations to an Excel file."""

        if not self.can_export:
            messagebox.showwarning(
                "View-Only Account",
                "Your account can view records but cannot export them.",
                parent=self
            )
            return

        if not self.donations:
            messagebox.showinfo(
                "Nothing to Export", "There are no donations to export.",
                parent=self
            )
            return

        shown = self.visible_donations
        donation_ids = None
        scope = ""

        # A search is narrowing the list: ask what to export.
        if len(shown) != len(self.donations):
            choice = messagebox.askyesnocancel(
                "Export to Excel",
                f"Your search is showing {len(shown)} of "
                f"{len(self.donations)} donations.\n\n"
                f"Yes: export only the {len(shown)} shown\n"
                f"No: export all {len(self.donations)}\n"
                "Cancel: do not export",
                parent=self
            )
            if choice is None:
                return
            if choice:
                if not shown:
                    messagebox.showinfo(
                        "Nothing to Export",
                        "No donations match the search.", parent=self
                    )
                    return
                donation_ids = [d["id"] for d in shown]
                scope = (
                    f"{len(shown)} donations matching the search "
                    f"'{self.search_entry.get().strip()}'"
                )

        path = filedialog.asksaveasfilename(
            parent=self,
            title="Save the donations as",
            initialfile=default_export_name(),
            defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx")]
        )
        if not path:
            return

        self.export_button.configure(text="Exporting...", state="disabled")
        self.update_idletasks()

        try:
            result = export_donations(
                self.current_user, path, donation_ids, scope
            )
        except (ExportError, PermissionError) as exc:
            messagebox.showerror("Export Failed", str(exc), parent=self)
            return
        except Exception as exc:
            messagebox.showerror(
                "Export Failed",
                f"The file could not be created:\n\n{exc}", parent=self
            )
            return
        finally:
            self.export_button.configure(
                text="Export to Excel",
                state="normal" if self.can_export else "disabled"
            )

        if messagebox.askyesno(
            "Export Complete",
            f"Saved {result['count']:,} donations "
            f"({format_amount(result['total_cents'])}) to:\n"
            f"{result['path']}\n\nOpen the file now?",
            parent=self
        ):
            open_path(result["path"])

    def on_row_double_click(self, event):

        # Ignore double-clicks on the column headings.
        if self.table.identify_region(event.x, event.y) == "cell":
            self.edit_donation()