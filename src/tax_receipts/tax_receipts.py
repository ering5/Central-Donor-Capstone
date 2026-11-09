"""tax_receipts/tax_receipts.py

Issue official donation receipts (PDF) and keep a permanent copy of each.
"""
import os
import subprocess
import sys

import customtkinter as ctk
from tkinter import filedialog, messagebox, ttk

from db.auth import user_has_permission
from db.donations import format_amount
from tax_receipts.charity_dialog import CharityDetailsDialog
from tax_receipts.receipt_dialog import IssueReceiptDialog, VoidReceiptDialog
from tax_receipts.store import (
    get_numbering_info,
    get_receipt_file,
    IssueResult,
    get_settings,
    issue_receipts,
    list_receipts,
    list_to_issue,
    missing_settings,
    write_pdfs,
    write_single_file,
)

TO_ISSUE_TAB = "To Issue"
ISSUED_TAB = "Issued Receipts"


def open_path(path):
    """Open a file or folder with the computer's default program."""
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


class TaxReceiptsScreen(ctk.CTkFrame):

    def __init__(self, master, on_back, current_user):
        super().__init__(master)

        self.on_back = on_back
        self.current_user = current_user
        self.is_admin = user_has_permission(current_user, "admin_tools")

        self.settings = {}
        self.count_text = ""
        self.folder_text = ""
        self.pending = {}
        self.visible_pending = []
        self.receipts = {}
        self.combine = ctk.BooleanVar(value=True)

        self.create_widgets()
        self.refresh()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def create_widgets(self):

        ctk.CTkLabel(
            self, text="Tax Receipts", font=("Arial", 28, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 2))

        ctk.CTkLabel(
            self,
            text="Issue official donation receipts and keep a copy of each.",
            font=("Arial", 14)
        ).pack(anchor="w", padx=25, pady=(0, 8))

        # Shown only while the charity details are incomplete
        self.banner = ctk.CTkFrame(self, fg_color="#fff3d6")
        self.banner_label = ctk.CTkLabel(
            self.banner, text="", text_color="#7a5200", wraplength=520,
            justify="left", anchor="w"
        )
        self.banner_label.pack(side="left", padx=12, pady=8)
        self.banner_button = ctk.CTkButton(
            self.banner, text="Set Up Charity Details", width=170,
            command=self.open_charity_details
        )

        # Bottom bar first so it is never squeezed out of small windows
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=25, pady=(4, 15))

        ctk.CTkButton(
            bottom, text="Back to Dashboard", width=160, fg_color="gray",
            hover_color="dim gray", command=self.on_back
        ).pack(side="left")

        if self.is_admin:
            ctk.CTkButton(
                bottom, text="Charity Details...", width=150,
                command=self.open_charity_details
            ).pack(side="left", padx=10)

        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True, padx=20, pady=(0, 4))

        self.build_to_issue_tab(self.tabs.add(TO_ISSUE_TAB))
        self.build_issued_tab(self.tabs.add(ISSUED_TAB))

    def _make_table(self, parent, columns, headings, widths, **options):
        frame = ctk.CTkFrame(parent)
        frame.pack(fill="both", expand=True, pady=(6, 6))

        table = ttk.Treeview(
            frame, columns=columns, show="headings", **options
        )
        for key, heading in zip(columns, headings):
            table.heading(key, text=heading)
        for key, (width, anchor, stretch) in zip(columns, widths):
            table.column(key, width=width, anchor=anchor, stretch=stretch)

        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        table.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        scrollbar.pack(side="right", fill="y", padx=(0, 8), pady=8)

        return table

    def build_to_issue_tab(self, tab):

        top = ctk.CTkFrame(tab, fg_color="transparent")
        top.pack(fill="x")

        self.pending_search = ctk.CTkEntry(
            top, placeholder_text="Search by name, address, date or method..."
        )
        self.pending_search.pack(side="left", fill="x", expand=True)
        self.pending_search.bind("<KeyRelease>", lambda e: self.show_pending())

        ctk.CTkButton(
            top, text="Select All Ready", width=130,
            command=self.select_all_ready
        ).pack(side="left", padx=(8, 0))

        # Buttons first (bottom) so the table takes the leftover space
        actions = ctk.CTkFrame(tab, fg_color="transparent")
        actions.pack(side="bottom", fill="x")

        self.generate_button = ctk.CTkButton(
            actions, text="Generate Receipts for Selected", width=230,
            command=self.generate_selected
        )
        self.generate_button.pack(side="right")

        self.details_button = ctk.CTkButton(
            actions, text="Issue with Details...", width=160,
            fg_color="gray", hover_color="dim gray",
            command=self.issue_with_details
        )
        self.details_button.pack(side="right", padx=(0, 8))

        ctk.CTkCheckBox(
            actions, text="Also make a combined PDF",
            variable=self.combine
        ).pack(side="right", padx=(0, 14))

        self.folder_label = ctk.CTkLabel(
            tab, text="", text_color="gray", anchor="w", wraplength=700
        )
        self.folder_label.pack(side="bottom", fill="x")

        self.pending_table = self._make_table(
            tab,
            ("date", "name", "address", "amount", "method", "notes"),
            ("Date", "Name", "Address", "Amount", "Method", "Status"),
            ((95, "center", False), (140, "w", True), (190, "w", True),
             (85, "e", False), (70, "w", False), (230, "w", True)),
            selectmode="extended"
        )
        self.pending_table.tag_configure("blocked", foreground="#b33a3a")
        self.pending_table.tag_configure("details", foreground="#b36b00")

    def build_issued_tab(self, tab):

        top = ctk.CTkFrame(tab, fg_color="transparent")
        top.pack(fill="x")

        self.issued_search = ctk.CTkEntry(
            top, placeholder_text="Search by receipt number, donor or date..."
        )
        self.issued_search.pack(side="left", fill="x", expand=True)
        self.issued_search.bind("<KeyRelease>", lambda e: self.show_issued())

        actions = ctk.CTkFrame(tab, fg_color="transparent")
        actions.pack(side="bottom", fill="x")

        self.issued_count = ctk.CTkLabel(actions, text="", text_color="gray")
        self.issued_count.pack(side="left")

        if self.is_admin:
            ctk.CTkButton(
                actions, text="Void / Replace...", width=140,
                fg_color="#b33a3a", hover_color="#8f2e2e",
                command=self.void_selected
            ).pack(side="right")

        ctk.CTkButton(
            actions, text="Save Copy As...", width=130,
            fg_color="gray", hover_color="dim gray", command=self.save_copy
        ).pack(side="right", padx=(0, 8))

        ctk.CTkButton(
            actions, text="Open PDF", width=110, command=self.open_selected
        ).pack(side="right", padx=(0, 8))

        self.issued_table = self._make_table(
            tab,
            ("number", "issued", "donor", "gift", "amount", "eligible",
             "status", "notes"),
            ("Receipt #", "Issued", "Donor", "Gift Date", "Amount",
             "Eligible", "Status", "Notes"),
            ((85, "center", False), (90, "center", False), (140, "w", True),
             (90, "center", False), (80, "e", False), (80, "e", False),
             (65, "center", False), (230, "w", True)),
            selectmode="browse"
        )
        self.issued_table.tag_configure("void", foreground="gray")
        self.issued_table.bind("<Double-1>", self.on_issued_double_click)

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    def refresh(self):
        """Reload everything from the database."""

        try:
            self.settings = get_settings(self.current_user)
            self.pending = {d["id"]: d for d in list_to_issue(self.current_user)}
            self.receipts = {r["id"]: r for r in list_receipts(self.current_user)}
        except Exception as exc:
            messagebox.showerror(
                "Could Not Load Receipts", str(exc), parent=self
            )
            self.pending, self.receipts = {}, {}

        self.update_banner()
        self.show_pending()
        self.show_issued()

    def update_banner(self):

        missing = missing_settings(self.settings) if self.settings else []
        usable = not missing
        state = "normal" if usable else "disabled"
        self.generate_button.configure(state=state)
        self.details_button.configure(state=state)

        self.folder_text = self.settings.get("output_folder", "")
        self.update_status()

        if usable:
            self.banner.pack_forget()
            return

        self.banner_label.configure(
            text="Charity details are needed before receipts can be "
                 f"issued (missing: {', '.join(missing)})."
                 + ("" if self.is_admin else
                    " Please ask an administrator to complete them.")
        )
        if self.is_admin:
            self.banner_button.pack(side="right", padx=12, pady=8)
        else:
            self.banner_button.pack_forget()

        self.banner.pack(fill="x", padx=25, pady=(0, 8), before=self.tabs)

    def show_pending(self):

        text = self.pending_search.get().strip().lower()

        for item in self.pending_table.get_children():
            self.pending_table.delete(item)

        self.visible_pending = []
        ready = 0

        for donation in self.pending.values():
            searchable = " ".join((
                donation["date"], donation["name"], donation["address"],
                donation["method"], format_amount(donation["amount_cents"]),
            )).lower()
            if text and text not in searchable:
                continue

            if donation["problems"]:
                status, tag = donation["problems"][0], "blocked"
            elif donation["needs_details"]:
                status, tag = (
                    "In-kind gift: use Issue with Details...", "details"
                )
            else:
                status, tag = "Ready", ""
                ready += 1

            self.visible_pending.append(donation)
            self.pending_table.insert(
                "", "end", iid=str(donation["id"]),
                values=(
                    donation["date"], donation["name"], donation["address"],
                    format_amount(donation["amount_cents"]),
                    donation["method"], status
                ),
                tags=(tag,) if tag else ()
            )

        total = len(self.pending)
        self.count_text = (
            f"{total} waiting for a receipt, {ready} ready to issue"
            if total else "Every donation has a receipt."
        )
        self.update_status()

    def update_status(self):
        """One line under the table: how many are waiting, and where the
        PDFs are saved."""
        self.folder_label.configure(
            text=f"{self.count_text}   |   Receipt PDFs are saved to: "
                 f"{self.folder_text}"
        )

    def show_issued(self):

        text = self.issued_search.get().strip().lower()

        for item in self.issued_table.get_children():
            self.issued_table.delete(item)

        shown = 0
        for receipt in self.receipts.values():
            if receipt["status"] == "void":
                notes = f"Voided {receipt['voided_on']}: {receipt['void_reason']}"
                if receipt["replaced_by_number"]:
                    notes += f" (replaced by {receipt['replaced_by_number']})"
            elif receipt["replaces_number"]:
                notes = f"Replaces receipt {receipt['replaces_number']}"
            else:
                notes = ""

            searchable = " ".join((
                receipt["number"], receipt["donor"], receipt["issued_on"],
                receipt["donation_date"], receipt["status"], notes,
            )).lower()
            if text and text not in searchable:
                continue

            shown += 1
            self.issued_table.insert(
                "", "end", iid=str(receipt["id"]),
                values=(
                    receipt["number"], receipt["issued_on"], receipt["donor"],
                    receipt["donation_date"],
                    format_amount(receipt["amount_cents"]),
                    format_amount(receipt["eligible_cents"]),
                    "Void" if receipt["status"] == "void" else "Issued",
                    notes
                ),
                tags=("void",) if receipt["status"] == "void" else ()
            )

        self.issued_count.configure(
            text=f"{shown} receipt{'' if shown == 1 else 's'}"
        )

    # ------------------------------------------------------------------
    # Issuing
    # ------------------------------------------------------------------

    def select_all_ready(self):
        ready = [
            str(d["id"]) for d in self.visible_pending
            if not d["problems"] and not d["needs_details"]
        ]
        self.pending_table.selection_set(ready)

        if not ready:
            messagebox.showinfo(
                "Nothing Ready",
                "No donations are ready to issue in one go. Items marked "
                "in red or orange need attention first.",
                parent=self
            )

    def selected_pending(self):
        return [
            self.pending[int(item)]
            for item in self.pending_table.selection()
            if int(item) in self.pending
        ]

    def generate_selected(self):

        selected = self.selected_pending()

        if not selected:
            messagebox.showinfo(
                "Select Donations",
                "Click the donations to receipt (hold Ctrl or Shift to pick "
                "several), or press Select All Ready.",
                parent=self
            )
            return

        ready = [
            d for d in selected if not d["problems"] and not d["needs_details"]
        ]
        left_out = len(selected) - len(ready)

        if not ready:
            messagebox.showinfo(
                "Cannot Issue",
                "None of the selected donations can be issued in one go. "
                "Read the Status column for what each one needs.",
                parent=self
            )
            return

        try:
            info = get_numbering_info(self.current_user)
        except Exception as exc:
            messagebox.showerror("Cannot Issue", str(exc), parent=self)
            return

        first = max(info["next_number"] or 0, info["minimum_next"])
        last = first + len(ready) - 1
        numbers = str(first) if first == last else f"{first} to {last}"

        message = (
            f"Issue {len(ready)} receipt{'' if len(ready) == 1 else 's'} "
            f"(number {numbers}), dated today?\n\n"
            "Once issued, a receipt cannot be edited or deleted. If a gift "
            "came with a benefit such as a dinner ticket, cancel and use "
            "Issue with Details instead."
        )
        if left_out:
            message += (
                f"\n\n{left_out} selected donation"
                f"{' is' if left_out == 1 else 's are'} not ready and will "
                "be skipped."
            )

        if not messagebox.askyesno("Issue Receipts", message, parent=self):
            return

        self.generate_button.configure(text="Issuing...", state="disabled")
        self.update_idletasks()

        try:
            result = issue_receipts(
                self.current_user, [{"donation_id": d["id"]} for d in ready]
            )
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Issue Receipts", str(exc), parent=self)
            result = None
        except Exception as exc:
            messagebox.showerror(
                "Cannot Issue Receipts",
                f"Nothing was issued.\n\n{exc}", parent=self
            )
            result = None
        finally:
            self.generate_button.configure(
                text="Generate Receipts for Selected"
            )

        if result is not None:
            self.after_issue(result)
        else:
            self.refresh()

    def issue_with_details(self):

        selected = self.selected_pending()

        if len(selected) != 1:
            messagebox.showinfo(
                "Select One Donation",
                "Select a single donation, then choose Issue with Details.",
                parent=self
            )
            return

        donation = selected[0]
        if donation["problems"]:
            messagebox.showinfo(
                "Cannot Issue", donation["problems"][0], parent=self
            )
            return

        IssueReceiptDialog(
            self, self.current_user, donation, on_issued=self.after_issue
        )

    def after_issue(self, result, heading=None):
        """Save PDF copies, tell the user, and refresh the lists."""

        issued = result.receipts

        if not issued:
            reasons = "\n".join(
                f"{name or 'Donation'}: {why}" for _, name, why in result.skipped
            )
            messagebox.showwarning(
                "Nothing Issued", reasons or "No receipts were issued.",
                parent=self
            )
            self.refresh()
            return

        numbers = (
            issued[0].number if len(issued) == 1
            else f"{issued[0].number} to {issued[-1].number}"
        )
        message = heading or (
            f"Issued {len(issued)} receipt{'' if len(issued) == 1 else 's'} "
            f"(number {numbers})."
        )

        if result.skipped:
            message += (
                f"\n\n{len(result.skipped)} skipped:\n"
                + "\n".join(
                    f"- {name or 'Donation'}: {why}"
                    for _, name, why in result.skipped[:6]
                )
            )

        folder = None
        try:
            folder, _paths = write_pdfs(
                self.current_user, issued, combined=self.combine.get()
            )
        except ValueError as exc:
            message += f"\n\n{exc}"
            messagebox.showwarning("Receipts Issued", message, parent=self)

        if folder is not None:
            message += f"\n\nSaved to:\n{folder}\n\nOpen the folder now?"
            if messagebox.askyesno("Receipts Issued", message, parent=self):
                open_path(folder)

        self.refresh()
        self.tabs.set(TO_ISSUE_TAB)

    # ------------------------------------------------------------------
    # Issued receipts
    # ------------------------------------------------------------------

    def selected_receipt(self):

        selected = self.issued_table.selection()
        if not selected:
            messagebox.showinfo(
                "Select a Receipt", "Please select a receipt first.",
                parent=self
            )
            return None

        return self.receipts.get(int(selected[0]))

    def on_issued_double_click(self, event):
        if self.issued_table.identify_region(event.x, event.y) == "cell":
            self.open_selected()

    def open_selected(self):

        receipt = self.selected_receipt()
        if receipt is None:
            return

        try:
            path = write_single_file(self.current_user, receipt["id"])
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Open", str(exc), parent=self)
            return

        open_path(path)

    def save_copy(self):

        receipt = self.selected_receipt()
        if receipt is None:
            return

        try:
            name, data = get_receipt_file(self.current_user, receipt["id"])
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Save", str(exc), parent=self)
            return

        path = filedialog.asksaveasfilename(
            title="Save a copy of the receipt", initialfile=name,
            defaultextension=".pdf", filetypes=[("PDF files", "*.pdf")],
            parent=self
        )
        if not path:
            return

        try:
            with open(path, "wb") as handle:
                handle.write(data)
        except OSError as exc:
            messagebox.showerror("Cannot Save", str(exc), parent=self)

    def void_selected(self):

        receipt = self.selected_receipt()
        if receipt is None:
            return

        if receipt["status"] == "void":
            messagebox.showinfo(
                "Already Void", "That receipt has already been voided.",
                parent=self
            )
            return

        VoidReceiptDialog(
            self, self.current_user, receipt, on_done=self.after_void
        )

    def after_void(self, replacement):

        if replacement is None:
            messagebox.showinfo(
                "Receipt Voided",
                "The receipt was voided and stays on file marked VOID.",
                parent=self
            )
            self.refresh()
            return

        self.after_issue(
            IssueResult(receipts=[replacement]),
            heading=f"The receipt was voided and replaced by receipt "
                    f"{replacement.number}."
        )
        self.tabs.set(ISSUED_TAB)

    # ------------------------------------------------------------------
    # Charity details
    # ------------------------------------------------------------------

    def open_charity_details(self):
        if not self.is_admin:
            return

        CharityDetailsDialog(
            self, self.current_user, on_saved=self.refresh
        )