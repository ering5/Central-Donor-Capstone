"""Dialogs for issuing a single receipt with details, and for voiding one."""

import customtkinter as ctk
from tkinter import messagebox

from db.donations import format_amount, parse_amount_to_cents
from tax_receipts.store import (
    VOID_REASONS,
    compute_eligible,
    issue_receipts,
    void_receipt,
)

REPLACE_WARNING = (
    "The replacement uses the donation and donor details as they are now. "
    "If the receipt had a mistake, correct it in Donor Records first."
)


class _ModalDialog(ctk.CTkToplevel):

    def __init__(self, master, title, width, height):
        super().__init__(master)
        self.title(title)
        self.geometry(f"{width}x{height}")
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())
        self.after(100, self._make_modal)

    def _make_modal(self):
        if self.winfo_exists():
            self.grab_set()
            self.focus_force()

    def _label(self, text, pady=(12, 0), color=None):
        label = ctk.CTkLabel(
            self, text=text, anchor="w", wraplength=440, justify="left",
            text_color=color
        )
        label.pack(fill="x", padx=25, pady=pady)
        return label

    def _entry(self, placeholder=None, text=""):
        entry = ctk.CTkEntry(self, placeholder_text=placeholder)
        entry.pack(fill="x", padx=25, pady=(2, 0))
        if text:
            entry.insert(0, text)
        return entry


class IssueReceiptDialog(_ModalDialog):
    """Issue one receipt, with the details only some gifts need."""

    def __init__(self, master, current_user, donation, on_issued):
        in_kind = donation["method"] == "In-kind"
        super().__init__(
            master, "Issue Receipt", 500, 690 if in_kind else 560
        )

        self.current_user = current_user
        self.donation = donation
        self.on_issued = on_issued
        self.in_kind = in_kind

        ctk.CTkLabel(
            self, text="Issue Receipt", font=("Arial", 22, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 0))

        address = donation["address"].strip() or "(no address)"
        self._label(
            f"{donation['name']}\n{address}\n"
            f"Gift of {format_amount(donation['amount_cents'])} "
            f"({donation['method']}) received {donation['date']}",
            pady=(8, 0)
        )

        if in_kind:
            self._label("Description of the gift (required)")
            self.gift_entry = self._entry(
                "For example: three used laptops", donation["notes"]
            )
            self._label("Appraised by (optional)")
            self.appraiser_entry = self._entry("Name of the appraiser")
            self._label("Appraiser's address (optional)")
            self.appraiser_address_entry = self._entry()
            if donation["amount_cents"] > 100000:
                self._label(
                    "CRA strongly recommends an independent appraisal for "
                    "gifts over $1,000.",
                    pady=(4, 0), color="gray"
                )

        self._label("Benefit given to the donor in return (if any)",
                    pady=(18, 0))
        self.advantage_entry = self._entry("0.00")
        self.advantage_entry.bind("<KeyRelease>", self.update_eligible)
        self._label("Description of the benefit")
        self.advantage_description_entry = self._entry(
            "For example: dinner for two at the gala"
        )

        self.eligible_label = ctk.CTkLabel(
            self, text="", anchor="w", wraplength=440, justify="left",
            font=("Arial", 14, "bold")
        )
        self.eligible_label.pack(fill="x", padx=25, pady=(16, 0))
        self.eligible_note = ctk.CTkLabel(
            self, text="", anchor="w", wraplength=440, justify="left",
            text_color="gray"
        )
        self.eligible_note.pack(fill="x", padx=25, pady=(2, 0))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=22)
        self.issue_button = ctk.CTkButton(
            buttons, text="Issue Receipt", command=self.issue
        )
        self.issue_button.pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Cancel", fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(side="left")

        self.update_eligible()

    def update_eligible(self, event=None):
        """Show the eligible amount for the benefit typed so far."""
        text = self.advantage_entry.get().strip()
        amount = self.donation["amount_cents"]

        try:
            advantage = parse_amount_to_cents(text) if text else 0
            eligible, nominal = compute_eligible(amount, advantage)
        except ValueError as exc:
            self.eligible_label.configure(text="")
            self.eligible_note.configure(text=str(exc), text_color="#b36b00")
            self.issue_button.configure(state="disabled")
            return

        self.issue_button.configure(state="normal")
        self.eligible_label.configure(
            text=f"Eligible amount of gift: {format_amount(eligible)}"
        )
        self.eligible_note.configure(
            text=(
                "The benefit is nominal (no more than $75 or 10% of the "
                "gift), so it is not deducted."
                if nominal else ""
            ),
            text_color="gray"
        )

    def issue(self):

        request = {
            "donation_id": self.donation["id"],
            "advantage": self.advantage_entry.get(),
            "advantage_description":
                self.advantage_description_entry.get(),
        }

        if self.in_kind:
            request.update({
                "gift_description": self.gift_entry.get(),
                "appraiser_name": self.appraiser_entry.get(),
                "appraiser_address": self.appraiser_address_entry.get(),
            })

        try:
            result = issue_receipts(self.current_user, [request])
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Issue Receipt", str(exc), parent=self)
            return

        if result.skipped:
            messagebox.showerror(
                "Cannot Issue Receipt", result.skipped[0][2], parent=self
            )
            return

        self.on_issued(result)
        self.destroy()


class VoidReceiptDialog(_ModalDialog):
    """Void a receipt (administrators), optionally issuing a replacement."""

    def __init__(self, master, current_user, receipt, on_done):
        super().__init__(master, "Void Receipt", 500, 520)

        self.current_user = current_user
        self.receipt = receipt
        self.on_done = on_done

        ctk.CTkLabel(
            self, text=f"Void Receipt {receipt['number']}",
            font=("Arial", 22, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 0))

        self._label(
            f"{receipt['donor']}, gift of "
            f"{format_amount(receipt['amount_cents'])}",
            pady=(6, 0)
        )
        self._label(
            "A voided receipt stays on file, marked VOID, and its number "
            "is never reused.",
            pady=(10, 0), color="gray"
        )

        self._label("Reason", pady=(16, 0))
        self.reason_menu = ctk.CTkOptionMenu(
            self, values=list(VOID_REASONS), width=300,
            command=self.reason_changed
        )
        self.reason_menu.set(VOID_REASONS[1])
        self.reason_menu.pack(anchor="w", padx=25, pady=(2, 0))

        self._label("Details (optional)")
        self.details_entry = self._entry(
            "For example: wrong street number"
        )

        self.replace_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            self, text="Issue a replacement receipt",
            variable=self.replace_var
        ).pack(anchor="w", padx=25, pady=(18, 0))
        self._label(REPLACE_WARNING, pady=(6, 0), color="gray")

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=22)
        ctk.CTkButton(
            buttons, text="Void Receipt", fg_color="#b33a3a",
            hover_color="#8f2e2e", command=self.confirm
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Cancel", fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(side="left")

    def reason_changed(self, choice):
        # A returned gift is not receipted again.
        self.replace_var.set(choice != VOID_REASONS[2])

    def confirm(self):

        reason = self.reason_menu.get()
        details = self.details_entry.get().strip()
        if details:
            reason = f"{reason}: {details}"

        replace = self.replace_var.get()

        if not messagebox.askyesno(
            "Void Receipt",
            f"Void receipt {self.receipt['number']}"
            + (" and issue a replacement" if replace else "")
            + "?\n\nThis cannot be undone.",
            icon="warning", parent=self
        ):
            return

        try:
            replacement = void_receipt(
                self.current_user, self.receipt["id"], reason, replace
            )
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Void Receipt", str(exc), parent=self)
            return

        self.on_done(replacement)
        self.destroy()