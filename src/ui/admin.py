"""Admin menu page."""
import customtkinter as ctk
from tkinter import messagebox

from db.auth import delete_user, list_users, user_has_permission
from tax_receipts.charity_dialog import CharityDetailsDialog
from ui.activity_log import ActivityLogWindow
from db.backup_restore import BackupRestoreDialog
from ui.user_management import (
    CreateUserDialog,
    ManageUserDialog,
    role_label,
)


class AdminScreen(ctk.CTkFrame):

    def __init__(self, master, on_back, current_user, on_logout=None):
        super().__init__(master)

        self.on_back = on_back
        self.on_logout = on_logout
        self.current_user = current_user
        self.users = {}
        self.activity_window = None
        # 0 means "nobody selected" (database ids start at 1).
        self.selected_user_id = ctk.IntVar(value=0)

        # Safety net only: the code that opens this screen should also check
        # the permission and not build it at all for non-administrators.
        if not user_has_permission(current_user, "manage_users"):
            messagebox.showerror(
                "Access Denied",
                "Administrator access is required.",
                parent=master,
            )
            self.destroy()
            return

        self.create_widgets()
        self.display_users()

    def create_widgets(self):

        self.scrollable_frame = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent"
        )
        self.scrollable_frame.pack(fill="both", expand=True)

        ctk.CTkLabel(
            self.scrollable_frame,
            text="Administrative Tools",
            font=("Arial", 28, "bold")
        ).pack(anchor="w", padx=25, pady=(25, 5))

        ctk.CTkLabel(
            self.scrollable_frame,
            text="Manage users and system settings.",
            font=("Arial", 14)
        ).pack(anchor="w", padx=25, pady=(0, 20))

        # User management section
        user_frame = ctk.CTkFrame(
            self.scrollable_frame,
            corner_radius=12
        )
        user_frame.pack(fill="x", padx=25, pady=10)

        ctk.CTkLabel(
            user_frame,
            text="User Accounts",
            font=("Arial", 20, "bold")
        ).pack(anchor="w", padx=20, pady=(20, 5))

        ctk.CTkLabel(
            user_frame,
            text="Select an account, then choose an action below.",
            text_color="gray"
        ).pack(anchor="w", padx=20, pady=(0, 10))

        # List of users
        self.user_list = ctk.CTkScrollableFrame(
            user_frame,
            height=150
        )
        self.user_list.pack(
            fill="x", padx=15, pady=(0, 10)
        )

        # User action buttons
        button_frame = ctk.CTkFrame(
            user_frame, fg_color="transparent"
        )
        button_frame.pack(
            fill="x", padx=20, pady=(0, 20)
        )

        ctk.CTkButton(
            button_frame,
            text="Create User",
            command=self.create_user
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            button_frame,
            text="Manage Selected User",
            fg_color="gray",
            hover_color="dim gray",
            command=self.manage_user
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            button_frame,
            text="Delete Selected User",
            fg_color="#b33a3a",
            hover_color="#8f2e2e",
            command=self.delete_selected_user
        ).pack(side="left")

        # Additional administrative actions
        ctk.CTkLabel(
            self.scrollable_frame,
            text="Other Tools",
            font=("Arial", 20, "bold")
        ).pack(anchor="w", padx=25, pady=(25, 10))

        ctk.CTkButton(
            self.scrollable_frame,
            text="System Activity",
            width=250,
            height=40,
            command=self.view_activity
        ).pack(anchor="w", padx=25, pady=5)

        ctk.CTkButton(
            self.scrollable_frame,
            text="System Settings",
            width=250,
            height=40,
            command=self.open_settings
        ).pack(anchor="w", padx=25, pady=5)

        ctk.CTkButton(
            self.scrollable_frame,
            text="Backup and Restore",
            width=250,
            height=40,
            command=self.open_backup_restore
        ).pack(anchor="w", padx=25, pady=5)

        ctk.CTkButton(
            self.scrollable_frame,
            text="Back to Dashboard",
            width=200,
            height=40,
            fg_color="gray",
            hover_color="dim gray",
            command=self.on_back
        ).pack(anchor="w", padx=25, pady=25)

    def display_users(self):
        """Reload accounts from the database and redraw the list."""

        for widget in self.user_list.winfo_children():
            widget.destroy()

        try:
            self.users = {user["id"]: user for user in list_users()}
        except Exception as exc:
            # Show the problem on screen instead of leaving the page blank.
            self.users = {}
            ctk.CTkLabel(
                self.user_list,
                text=f"Could not load user accounts: {exc}",
                text_color="#b33a3a",
                wraplength=500,
                justify="left"
            ).pack(anchor="w", padx=10, pady=10)
            return

        if self.selected_user_id.get() not in self.users:
            self.selected_user_id.set(0)

        for user in self.users.values():

            row = ctk.CTkFrame(
                self.user_list,
                fg_color="transparent"
            )
            row.pack(fill="x", padx=5, pady=5)

            ctk.CTkRadioButton(
                row,
                text=user["username"],
                variable=self.selected_user_id,
                value=user["id"],
                font=("Arial", 14, "bold")
            ).pack(side="left", padx=10)

            status = role_label(user["role"]) or ""
            if not user["active"]:
                status += " (inactive)"

            ctk.CTkLabel(
                row,
                text=status,
                text_color="gray"
            ).pack(side="right", padx=10)

    def get_selected_user(self):
        user = self.users.get(self.selected_user_id.get())

        if user is None:
            messagebox.showinfo(
                "Select a User",
                "Please select a user from the list first.",
                parent=self
            )

        return user

    def create_user(self):

        CreateUserDialog(
            self,
            self.current_user,
            on_saved=self.display_users
        )

    def manage_user(self):

        user = self.get_selected_user()
        if user is None:
            return

        ManageUserDialog(
            self,
            self.current_user,
            user,
            on_saved=self.display_users
        )

    def delete_selected_user(self):

        user = self.get_selected_user()
        if user is None:
            return

        if user["id"] == self.current_user["id"]:
            messagebox.showerror(
                "Cannot Delete",
                "You cannot delete your own account.",
                parent=self
            )
            return

        confirmed = messagebox.askyesno(
            "Delete User",
            f"Permanently delete the account '{user['username']}'?\n\n"
            "This cannot be undone. If you only want to stop this person "
            "from signing in, use Manage Selected User and deactivate "
            "the account instead.",
            icon="warning",
            parent=self
        )
        if not confirmed:
            return

        try:
            delete_user(self.current_user, user["id"])
        except (ValueError, PermissionError) as exc:
            messagebox.showerror(
                "Cannot Delete", str(exc), parent=self
            )
            return

        self.display_users()

    def view_activity(self):
        """Open the activity log window (or bring it forward if open)."""

        window = self.activity_window

        if window is not None and window.winfo_exists():
            window.load_entries()
            window.lift()
            window.focus_force()
            return

        self.activity_window = ActivityLogWindow(self, self.current_user)

    def open_backup_restore(self):
        """Back up or restore the database, or view the recovery key."""

        BackupRestoreDialog(
            self, self.current_user, on_restored=self.handle_restored
        )

    def handle_restored(self):
        """After a restore the signed-in user may not exist any more, so
        everyone signs in again."""

        sign_out = self.on_logout or getattr(
            self.winfo_toplevel(), "show_login", None
        )

        if sign_out:
            sign_out()
        else:
            self.on_back()

    def open_settings(self):
        """Charity details printed on tax receipts."""

        CharityDetailsDialog(self, self.current_user)

    def not_available(self, feature):

        messagebox.showinfo(
            feature,
            f"{feature} still needs implementation."
        )