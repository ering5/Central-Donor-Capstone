"""Charity Details: the information printed on every receipt, entered once."""
import io

import customtkinter as ctk
from PIL import Image
from tkinter import filedialog, messagebox

from db.auth import user_has_permission
from tax_receipts.store import (
    get_numbering_info,
    get_settings,
    prepare_image,
    save_settings,
)

IMAGE_TYPES = [("Images", "*.png *.jpg *.jpeg"), ("All files", "*.*")]


class CharityDetailsDialog(ctk.CTkToplevel):

    def __init__(self, master, current_user, on_saved=None):
        super().__init__(master)

        self.current_user = current_user
        self.on_saved = on_saved

        if not user_has_permission(current_user, "admin_tools"):
            messagebox.showerror(
                "Access Denied", "Administrator access is required.",
                parent=master
            )
            self.destroy()
            return

        try:
            self.settings = get_settings(current_user, include_images=True)
            self.numbering = get_numbering_info(current_user)
        except Exception as exc:
            messagebox.showerror(
                "Could Not Load Charity Details", str(exc), parent=master
            )
            self.destroy()
            return

        self.title("Charity Details")
        self.geometry("560x700")
        self.minsize(520, 520)
        self.transient(master.winfo_toplevel())

        # Images: what is saved now, and any change made in this window
        self.current_logo = self.settings["logo"]
        self.current_signature = self.settings["signature"]
        self.new_logo = None
        self.new_signature = None
        self.remove_logo = False
        self.remove_signature = False
        self.folder_changed = False

        self.entries = {}
        self.build_widgets()
        self.after(100, self._make_modal)

    def _make_modal(self):
        if self.winfo_exists():
            self.grab_set()
            self.focus_force()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _field(self, parent, key, label, hint=None):
        ctk.CTkLabel(parent, text=label, anchor="w").pack(
            fill="x", padx=20, pady=(12, 0)
        )
        entry = ctk.CTkEntry(parent)
        entry.pack(fill="x", padx=20, pady=(2, 0))
        entry.insert(0, self.settings.get(key) or "")
        self.entries[key] = entry

        if hint:
            ctk.CTkLabel(
                parent, text=hint, anchor="w", text_color="gray",
                wraplength=470, justify="left"
            ).pack(fill="x", padx=20, pady=(2, 0))

        return entry

    def _section(self, parent, text):
        ctk.CTkLabel(
            parent, text=text, font=("Arial", 16, "bold"), anchor="w"
        ).pack(fill="x", padx=20, pady=(24, 0))

    def build_widgets(self):

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(side="bottom", fill="x", padx=20, pady=15)

        ctk.CTkButton(
            buttons, text="Save", width=120, command=self.save
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Cancel", width=120, fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(side="left")

        body = ctk.CTkScrollableFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True)

        ctk.CTkLabel(
            body, text="Charity Details", font=("Arial", 24, "bold"),
            anchor="w"
        ).pack(fill="x", padx=20, pady=(15, 0))
        ctk.CTkLabel(
            body,
            text="Entered once and printed on every receipt. Use the name "
                 "and address exactly as they appear on your CRA registration.",
            text_color="gray", anchor="w", wraplength=480, justify="left"
        ).pack(fill="x", padx=20, pady=(2, 0))

        self._section(body, "Charity")
        self._field(body, "legal_name", "Legal name")
        self._field(body, "address_line1", "Street address")
        self._field(
            body, "address_line2", "City, province and postal code",
            hint="Example: Edmonton, AB A0A 0A0"
        )
        self._field(
            body, "registration_number", "Registration number",
            hint="Example: 123456789 RR0001"
        )
        self._field(
            body, "place_of_issue", "Place of issue",
            hint="The town or city where receipts are issued, "
                 "for example Edmonton, AB"
        )
        self._field(body, "website", "Website (optional)")

        self._section(body, "Signature")
        self._field(
            body, "signer_name", "Signer's name (optional)",
            hint="Printed under the signature line."
        )
        self._field(body, "signer_title", "Signer's title (optional)")

        self._section(body, "Images")
        ctk.CTkLabel(
            body,
            text="PNG or JPEG files. For the best result use a PNG with a "
                 "transparent background.",
            text_color="gray", anchor="w", wraplength=480, justify="left"
        ).pack(fill="x", padx=20, pady=(2, 0))

        self.logo_slot = self._image_row(
            body, "Logo", self.choose_logo, self.clear_logo
        )
        self.signature_slot = self._image_row(
            body, "Signature image", self.choose_signature,
            self.clear_signature
        )
        ctk.CTkLabel(
            body,
            text="Without a signature image, receipts print a blank "
                 "signature line to sign by hand.",
            text_color="gray", anchor="w", wraplength=480, justify="left"
        ).pack(fill="x", padx=20, pady=(2, 0))

        self.refresh_previews()

        self._section(body, "Receipt numbers")
        next_number = (
            self.settings["next_receipt_number"]
            or self.numbering["minimum_next"]
        )
        self._field(
            body, "next_number", "Next receipt number",
            hint=f"The highest number used so far is "
                 f"{self.numbering['highest_used']}, so this must be at "
                 f"least {self.numbering['minimum_next']}. Receipt "
                 "numbers are never reused."
        )
        entry = self.entries["next_number"]
        entry.delete(0, "end")
        entry.insert(0, str(next_number))

        self._section(body, "Saving receipts")
        ctk.CTkLabel(
            body, text="Receipt PDFs are saved in this folder:", anchor="w"
        ).pack(fill="x", padx=20, pady=(8, 0))

        folder_row = ctk.CTkFrame(body, fg_color="transparent")
        folder_row.pack(fill="x", padx=20, pady=(2, 20))
        self.folder_entry = ctk.CTkEntry(folder_row)
        self.folder_entry.pack(side="left", fill="x", expand=True)
        self.folder_entry.insert(0, self.settings["output_folder"])
        self.folder_entry.configure(state="disabled")
        ctk.CTkButton(
            folder_row, text="Change...", width=90, command=self.choose_folder
        ).pack(side="left", padx=(8, 0))

    def _image_row(self, parent, label, choose, clear):
        ctk.CTkLabel(parent, text=label, anchor="w").pack(
            fill="x", padx=20, pady=(12, 0)
        )
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(2, 0))

        slot = ctk.CTkFrame(row, width=230, height=90)
        slot.pack(side="left")
        slot.pack_propagate(False)

        buttons = ctk.CTkFrame(row, fg_color="transparent")
        buttons.pack(side="left", padx=12)
        ctk.CTkButton(
            buttons, text="Choose File...", width=120, command=choose
        ).pack(pady=(0, 6))
        ctk.CTkButton(
            buttons, text="Remove", width=120, fg_color="gray",
            hover_color="dim gray", command=clear
        ).pack()

        return slot

    # ------------------------------------------------------------------
    # Images
    # ------------------------------------------------------------------

    def _show_preview(self, slot, data):
        for child in slot.winfo_children():
            child.destroy()

        if not data:
            ctk.CTkLabel(slot, text="No image", text_color="gray").pack(
                expand=True
            )
            return

        image = Image.open(io.BytesIO(data))
        width, height = image.size
        scale = min(210 / width, 76 / height, 1.0)
        size = (max(1, int(width * scale)), max(1, int(height * scale)))

        picture = ctk.CTkImage(light_image=image, size=size)
        label = ctk.CTkLabel(slot, text="", image=picture)
        setattr(label, "image", picture)
        label.pack(expand=True)

    def refresh_previews(self):
        logo = self.new_logo or (
            None if self.remove_logo else self.current_logo
        )
        signature = self.new_signature or (
            None if self.remove_signature else self.current_signature
        )
        self._show_preview(self.logo_slot, logo)
        self._show_preview(self.signature_slot, signature)

    def _pick(self, kind, title):
        path = filedialog.askopenfilename(
            title=title, filetypes=IMAGE_TYPES, parent=self
        )
        if not path:
            return None

        try:
            return prepare_image(path, kind)
        except ValueError as exc:
            messagebox.showerror("Cannot Use Image", str(exc), parent=self)
            return None

    def choose_logo(self):
        data = self._pick("logo", "Choose the charity's logo")
        if data:
            self.new_logo = data
            self.remove_logo = False
            self.refresh_previews()

    def choose_signature(self):
        data = self._pick("signature", "Choose the signature image")
        if data:
            self.new_signature = data
            self.remove_signature = False
            self.refresh_previews()

    def clear_logo(self):
        self.new_logo = None
        self.remove_logo = True
        self.refresh_previews()

    def clear_signature(self):
        self.new_signature = None
        self.remove_signature = True
        self.refresh_previews()

    def choose_folder(self):
        folder = filedialog.askdirectory(
            title="Choose where receipt PDFs are saved", parent=self
        )
        if folder:
            self.folder_entry.configure(state="normal")
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, folder)
            self.folder_entry.configure(state="disabled")
            self.folder_changed = True

    # ------------------------------------------------------------------
    # Saving
    # ------------------------------------------------------------------

    def save(self):

        values = {
            key: entry.get() for key, entry in self.entries.items()
            if key != "next_number"
        }

        try:
            number = int(self.entries["next_number"].get().strip())
        except ValueError:
            messagebox.showerror(
                "Receipt Number",
                "Enter the next receipt number as a whole number.",
                parent=self
            )
            return

        try:
            save_settings(
                self.current_user,
                values,
                logo=self.new_logo,
                signature=self.new_signature,
                remove_logo=self.remove_logo,
                remove_signature=self.remove_signature,
                next_receipt_number=number,
                output_folder=(
                    self.folder_entry.get() if self.folder_changed else None
                ),
            )
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Save", str(exc), parent=self)
            return

        if self.on_saved:
            self.on_saved()

        self.destroy()