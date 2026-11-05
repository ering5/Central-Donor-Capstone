
"""Dialogs used by the admin page to create and manage user accounts."""
import customtkinter as ctk
from tkinter import messagebox

from db.auth import (
    create_user,
    reset_user_password,
    set_user_active,
    update_user_role,
    user_has_permission,
)

# Database value -> friendly label shown in the interface.
ROLE_LABELS = {
    "administrator": "Administrator",
    "regular": "Regular User",
    "viewer": "Viewer",
}
LABEL_TO_ROLE = {label: role for role, label in ROLE_LABELS.items()}


def role_label(role):
    return ROLE_LABELS.get(role, role)


class _BaseDialog(ctk.CTkToplevel):
    """Modal window that sits on top of the admin page."""

    def __init__(self, master, title, width, height):
        super().__init__(master)
        self.title(title)
        self.geometry(f"{width}x{height}")
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())
        # CustomTkinter windows must be visible before grab_set() works.
        self.after(100, self._make_modal)

    def _make_modal(self):
        if self.winfo_exists():
            self.grab_set()
            self.focus_force()

    def _field(self, label, show=None):
        ctk.CTkLabel(self, text=label, anchor="w").pack(
            fill="x", padx=25, pady=(12, 0)
        )
        entry = ctk.CTkEntry(self, show=show)
        entry.pack(fill="x", padx=25, pady=(2, 0))
        return entry


class CreateUserDialog(_BaseDialog):

    def __init__(self, master, current_user, on_saved):
        super().__init__(master, "Create User", 380, 470)
        self.current_user = current_user
        self.on_saved = on_saved

        self.username_entry = self._field("Username")
        self.password_entry = self._field(
            "Password (at least 12 characters)", show="•"
        )
        self.confirm_entry = self._field("Confirm password", show="•")

        ctk.CTkLabel(self, text="Role", anchor="w").pack(
            fill="x", padx=25, pady=(12, 0)
        )
        self.role_menu = ctk.CTkOptionMenu(
            self, values=list(LABEL_TO_ROLE), width=200
        )
        self.role_menu.set(ROLE_LABELS["regular"])
        self.role_menu.pack(anchor="w", padx=25, pady=(2, 0))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=25)
        ctk.CTkButton(
            buttons, text="Create User", command=self.submit
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Cancel", fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(side="left")

        self.username_entry.focus()

    def submit(self):
        if not user_has_permission(self.current_user, "manage_users"):
            messagebox.showerror(
                "Access Denied", "Administrator access is required.",
                parent=self,
            )
            return

        password = self.password_entry.get()

        if password != self.confirm_entry.get():
            messagebox.showerror(
                "Passwords Do Not Match",
                "Please enter the same password twice.",
                parent=self,
            )
            return

        try:
            create_user(
                self.username_entry.get(),
                password,
                LABEL_TO_ROLE[self.role_menu.get()],
                actor=self.current_user,
            )
        except ValueError as exc:
            messagebox.showerror("Cannot Create User", str(exc), parent=self)
            return

        self.on_saved()
        self.destroy()


class ManageUserDialog(_BaseDialog):
    """Change role, reset password, or activate/deactivate an account."""

    def __init__(self, master, current_user, user, on_saved):
        super().__init__(master, "Manage User", 400, 560)
        self.current_user = current_user
        self.user = dict(user)
        self.on_saved = on_saved
        is_self = user["id"] == current_user["id"]

        ctk.CTkLabel(
            self, text=self.user["username"], font=("Arial", 22, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 0))

        if is_self:
            ctk.CTkLabel(
                self,
                text="This is your own account, so you cannot change "
                     "its role or deactivate it here.",
                text_color="gray", wraplength=340, justify="left",
            ).pack(anchor="w", padx=25, pady=(5, 0))

        # Role
        ctk.CTkLabel(self, text="Role", anchor="w").pack(
            fill="x", padx=25, pady=(15, 0)
        )
        role_row = ctk.CTkFrame(self, fg_color="transparent")
        role_row.pack(fill="x", padx=25, pady=(2, 0))
        self.role_menu = ctk.CTkOptionMenu(
            role_row, values=list(LABEL_TO_ROLE), width=180
        )
        self.role_menu.set(
            role_label(self.user["role"]) or ROLE_LABELS["regular"]
        )
        self.role_menu.pack(side="left", padx=(0, 10))
        self.role_button = ctk.CTkButton(
            role_row, text="Save Role", width=100, command=self.save_role
        )
        self.role_button.pack(side="left")

        # Password
        self.password_entry = self._field(
            "New password (at least 12 characters)", show="•"
        )
        self.confirm_entry = self._field("Confirm new password", show="•")
        ctk.CTkButton(
            self, text="Reset Password", command=self.reset_password
        ).pack(anchor="w", padx=25, pady=(12, 0))

        # Active / inactive
        ctk.CTkLabel(self, text="Account status", anchor="w").pack(
            fill="x", padx=25, pady=(20, 0)
        )
        self.status_button = ctk.CTkButton(
            self, width=180, command=self.toggle_active
        )
        self.status_button.pack(anchor="w", padx=25, pady=(2, 0))
        self._refresh_status_button()

        if is_self:
            self.role_menu.configure(state="disabled")
            self.role_button.configure(state="disabled")
            self.status_button.configure(state="disabled")

        ctk.CTkButton(
            self, text="Close", fg_color="gray", hover_color="dim gray",
            command=self.destroy
        ).pack(anchor="w", padx=25, pady=25)

    def _refresh_status_button(self):
        if self.user["active"]:
            self.status_button.configure(
                text="Deactivate Account",
                fg_color="#b33a3a", hover_color="#8f2e2e",
            )
        else:
            self.status_button.configure(
                text="Reactivate Account",
                fg_color="#2e7d32", hover_color="#1b5e20",
            )

    def _run(self, action, *args):
        """Run an auth action; show any error and report success."""
        try:
            action(self.current_user, self.user["id"], *args)
        except (ValueError, PermissionError) as exc:
            messagebox.showerror("Cannot Save Changes", str(exc), parent=self)
            return False
        self.on_saved()
        return True

    def save_role(self):
        new_role = LABEL_TO_ROLE[self.role_menu.get()]
        if self._run(update_user_role, new_role):
            self.user["role"] = new_role
            messagebox.showinfo("Role Updated", "Role saved.", parent=self)

    def reset_password(self):
        password = self.password_entry.get()

        if password != self.confirm_entry.get():
            messagebox.showerror(
                "Passwords Do Not Match",
                "Please enter the same password twice.",
                parent=self,
            )
            return

        if self._run(reset_user_password, password):
            self.password_entry.delete(0, "end")
            self.confirm_entry.delete(0, "end")
            messagebox.showinfo(
                "Password Reset", "Password updated.", parent=self
            )

    def toggle_active(self):
        make_active = not self.user["active"]
        if self._run(set_user_active, make_active):
            self.user["active"] = int(make_active)
            self._refresh_status_button()