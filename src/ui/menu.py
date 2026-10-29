"""ui/main_menu.py"""
import customtkinter as ctk
from db.auth import (
    authenticate_user,
    change_password,
    user_has_permission,
)

MIN_PASSWORD_LENGTH = 8


class MainMenuScreen(ctk.CTkFrame):
    """The dashboard shown after login."""

    def __init__(self, master, user, on_records, on_upload, on_receipts,
                 on_admin, on_change_password, on_logout):
        super().__init__(master)

        ctk.CTkLabel(
            self,
            text=f"Welcome {user['username']} - {user['role'].title()} account",
            font=("Arial", 26, "bold"),
        ).pack(pady=(40, 10))

        ctk.CTkLabel(
            self,
            text="What would you like to do?",
            font=("Arial", 16),
        ).pack(pady=(0, 25))

        actions = [
            ("Update/View Records", "view_records", on_records),
            ("Upload Files", "upload_files", on_upload),
            ("Generate Tax Receipts", "generate_receipts", on_receipts),
            ("Administrative Tools", "admin_tools", on_admin),
        ]

        for label, permission, callback in actions:
            if user_has_permission(user, permission):
                ctk.CTkButton(
                    self,
                    text=label,
                    width=250,
                    height=45,
                    command=callback,
                ).pack(pady=8)

        # Available to every logged-in user, so no permission check.
        ctk.CTkButton(
            self,
            text="Change Password",
            width=250,
            height=45,
            command=on_change_password,
        ).pack(pady=8)

        ctk.CTkButton(
            self,
            text="Log Out",
            width=250,
            fg_color="gray",
            hover_color="dim gray",
            command=on_logout,
        ).pack(pady=(25, 10))


class ChangePasswordScreen(ctk.CTkFrame):
    """Lets the logged-in user change their own password."""

    def __init__(self, master, user, on_back):
        super().__init__(master)
        self.user = user
        self.on_back = on_back

        ctk.CTkLabel(
            self,
            text="Change Password",
            font=("Arial", 26, "bold"),
        ).pack(pady=(40, 20))

        self.current_entry = self._make_entry("Current password")
        self.new_entry = self._make_entry("New password")
        self.confirm_entry = self._make_entry("Confirm new password")
        self.confirm_entry.bind("<Return>", lambda event: self.submit())

        self.status_label = ctk.CTkLabel(self, text="", font=("Arial", 13))
        self.status_label.pack(pady=(5, 5))

        ctk.CTkButton(
            self,
            text="Save New Password",
            width=250,
            height=40,
            command=self.submit,
        ).pack(pady=8)

        ctk.CTkButton(
            self,
            text="Back",
            width=250,
            fg_color="gray",
            hover_color="dim gray",
            command=self.on_back,
        ).pack(pady=8)

    def _make_entry(self, placeholder):
        entry = ctk.CTkEntry(
            self,
            placeholder_text=placeholder,
            show="*",
            width=250,
            height=38,
        )
        entry.pack(pady=6)
        return entry

    def _show_error(self, message):
        self.status_label.configure(text=message, text_color="red")

    def submit(self):
        current = self.current_entry.get()
        new = self.new_entry.get()
        confirm = self.confirm_entry.get()

        if not current or not new or not confirm:
            self._show_error("Please fill in all fields.")
            return

        # Re-verify the current password before allowing a change.
        if authenticate_user(self.user["username"], current) is None:
            self._show_error("Current password is incorrect.")
            return

        if new != confirm:
            self._show_error("New passwords do not match.")
            return

        if len(new) < MIN_PASSWORD_LENGTH:
            self._show_error(
                f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
            )
            return

        if new == current:
            self._show_error("New password must be different.")
            return

        change_password(self.user["id"], new)

        for entry in (self.current_entry, self.new_entry, self.confirm_entry):
            entry.delete(0, "end")

        self.status_label.configure(
            text="Password updated successfully.",
            text_color="green",
        )