"""Dialog for adding or editing a donation."""
from datetime import date

import customtkinter as ctk
from tkinter import messagebox

from db.donations import (
    PAYMENT_METHODS,
    add_donation,
    amount_for_editing,
    list_donors,
    update_donation,
)

EXISTING = "Existing donor"
NEW = "New donor"
PLACEHOLDER = "Choose a donor..."


def _set_entry(entry, text, editable):
    """Fill an entry, optionally locking it so it is display-only."""
    entry.configure(state="normal")
    entry.delete(0, "end")
    entry.insert(0, text)
    if not editable:
        entry.configure(state="disabled")


class DonationDialog(ctk.CTkToplevel):
    """Add a donation (donation=None) or edit an existing one."""

    def __init__(self, master, current_user, on_saved, donation=None):
        super().__init__(master)

        self.current_user = current_user
        self.on_saved = on_saved
        self.donation = donation
        self.editing = donation is not None

        try:
            self.donors = list_donors(current_user)
        except Exception as exc:
            messagebox.showerror(
                "Could Not Load Donors", str(exc), parent=master
            )
            self.destroy()
            return

        self.title("Edit Donation" if self.editing else "Add Donation")
        self.geometry("470x760")
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())

        # Label shown in the donor drop-down -> donor record.
        self.donor_by_label = {}
        for donor in self.donors:
            label = donor["name"]
            if donor["address"]:
                label += f" \u2014 {donor['address']}"
            if label in self.donor_by_label:
                label += f" (#{donor['id']})"
            self.donor_by_label[label] = donor

        self.build_widgets()
        self.after(100, self._make_modal)

    def _make_modal(self):
        # The window must be visible before grab_set() will work.
        if self.winfo_exists():
            self.grab_set()
            self.focus_force()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _label(self, text, pady=(12, 0)):
        label = ctk.CTkLabel(self, text=text, anchor="w")
        label.pack(fill="x", padx=25, pady=pady)
        return label

    def build_widgets(self):

        ctk.CTkLabel(
            self,
            text="Edit Donation" if self.editing else "Add Donation",
            font=("Arial", 22, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 0))

        if self.donation is not None and self.donation.get("pre_receipted"):
            reference = self.donation.get("receipt_ref")
            ctk.CTkLabel(
                self,
                text=(
                    f"A tax receipt"
                    f"{f' ({reference})' if reference else ''} has already "
                    "been issued for this donation. Changing the amount or "
                    "date here does not change that receipt."
                ),
                text_color="#b36b00", wraplength=410, justify="left"
            ).pack(anchor="w", padx=25, pady=(8, 0))

        # Existing or new donor (new donors are only offered when adding)
        self.mode = ctk.StringVar(value=EXISTING if self.donors else NEW)

        if not self.editing and self.donors:
            ctk.CTkSegmentedButton(
                self,
                values=[EXISTING, NEW],
                variable=self.mode,
                command=self._apply_mode
            ).pack(fill="x", padx=25, pady=(15, 0))

        # Donor drop-down (hidden while entering a new donor)
        self.picker_frame = ctk.CTkFrame(self, fg_color="transparent")
        ctk.CTkLabel(
            self.picker_frame, text="Donor", anchor="w"
        ).pack(fill="x", pady=(12, 0))
        self.donor_menu = ctk.CTkComboBox(
            self.picker_frame,
            values=list(self.donor_by_label) or [PLACEHOLDER],
            state="readonly",
            command=self._apply_mode
        )
        self.donor_menu.pack(fill="x", pady=(2, 0))

        if self.editing:
            donation = self.donation or {}
            donor = next(
                (d for d in self.donors
                 if d["id"] == donation.get("donor_id")),
                None
            )
            self.donor_menu.set(self._label_for(donor) if donor else PLACEHOLDER)
        else:
            self.donor_menu.set(PLACEHOLDER)

        self.name_label = self._label("Donor name")
        self.name_entry = ctk.CTkEntry(self)
        self.name_entry.pack(fill="x", padx=25, pady=(2, 0))

        self._label("Donor address")
        self.address_entry = ctk.CTkEntry(self)
        self.address_entry.pack(fill="x", padx=25, pady=(2, 0))

        if self.editing:
            ctk.CTkLabel(
                self,
                text="Changing the name or address updates this donor's "
                     "record for all of their donations.",
                text_color="gray", wraplength=410, justify="left"
            ).pack(anchor="w", padx=25, pady=(4, 0))

        # Donation details
        self._label("Date (YYYY-MM-DD)", pady=(20, 0))
        self.date_entry = ctk.CTkEntry(self)
        self.date_entry.pack(fill="x", padx=25, pady=(2, 0))

        self._label("Amount")
        self.amount_entry = ctk.CTkEntry(self, placeholder_text="100.00")
        self.amount_entry.pack(fill="x", padx=25, pady=(2, 0))

        self._label("Payment method")
        self.method_menu = ctk.CTkOptionMenu(
            self, values=list(PAYMENT_METHODS), width=200
        )
        self.method_menu.pack(anchor="w", padx=25, pady=(2, 0))

        self._label("Notes (optional)")
        self.notes_entry = ctk.CTkEntry(
            self, placeholder_text="For example, what an in-kind gift was"
        )
        self.notes_entry.pack(fill="x", padx=25, pady=(2, 0))

        if self.donation is not None:
            self.date_entry.insert(0, self.donation["date"])
            self.amount_entry.insert(
                0, amount_for_editing(self.donation["amount_cents"])
            )
            self.method_menu.set(self.donation["method"])
            self.notes_entry.insert(0, self.donation["notes"])
        else:
            self.date_entry.insert(0, date.today().isoformat())

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=25)
        ctk.CTkButton(
            buttons, text="Save", command=self.submit
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Cancel", fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(side="left")

        self._apply_mode()

    # ------------------------------------------------------------------
    # Donor selection
    # ------------------------------------------------------------------

    def _label_for(self, donor):
        for label, candidate in self.donor_by_label.items():
            if candidate["id"] == donor["id"]:
                return label
        return PLACEHOLDER

    def _selected_donor(self):
        return self.donor_by_label.get(self.donor_menu.get())

    def _apply_mode(self, *_):
        """Show or hide the drop-down and set up the name/address boxes."""

        if self.mode.get() == EXISTING:
            self.picker_frame.pack(
                fill="x", padx=25, before=self.name_label
            )
            donor = self._selected_donor()
            # When adding for an existing donor the details are shown
            # read-only, so nothing needs retyping. When editing they can
            # be corrected.
            _set_entry(
                self.name_entry, donor["name"] if donor else "",
                editable=self.editing
            )
            _set_entry(
                self.address_entry, donor["address"] if donor else "",
                editable=self.editing
            )
        else:
            self.picker_frame.pack_forget()
            _set_entry(self.name_entry, "", editable=True)
            _set_entry(self.address_entry, "", editable=True)

    # ------------------------------------------------------------------
    # Saving
    # ------------------------------------------------------------------

    def submit(self):

        details = {
            "donation_date": self.date_entry.get(),
            "amount": self.amount_entry.get(),
            "method": self.method_menu.get(),
            "notes": self.notes_entry.get(),
        }

        try:
            using_existing = self.mode.get() == EXISTING
            donor = self._selected_donor() if using_existing else None

            if using_existing and donor is None:
                raise ValueError(
                    "Please choose a donor from the list, "
                    "or switch to New donor."
                )

            if self.editing:
                donation = self.donation
                if donation is None:
                    raise ValueError("No donation selected for editing.")

                update_donation(
                    self.current_user,
                    donation["id"],
                    donor_id=donor["id"] if donor else None,
                    donor_name=self.name_entry.get(),
                    donor_address=self.address_entry.get(),
                    **details
                )
            elif using_existing:
                assert donor is not None
                add_donation(
                    self.current_user, donor_id=donor["id"], **details
                )
            else:
                add_donation(
                    self.current_user,
                    donor_name=self.name_entry.get(),
                    donor_address=self.address_entry.get(),
                    **details
                )

        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Save", str(exc), parent=self)
            return

        self.on_saved()
        self.destroy()