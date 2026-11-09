"""main.py"""
from tkinter import messagebox

import customtkinter as ctk
from ui.login_page import loginPageScreen
from ui.donar_records import DonorRecordsScreen
from ui.upload_files import UploadFilesScreen
from ui.admin import AdminScreen
from ui.menu import MainMenuScreen, ChangePasswordScreen
from tax_receipts.tax_receipts import TaxReceiptsScreen
from ui.nice_setup import FirstAdminSetupPage
from db.auth import (
    initialize_database,
    authenticate_user,
    user_has_permission,
    list_users,
)

# Basic appearance settings
ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")


class DonorApp(ctk.CTk):

    def __init__(self):
        super().__init__()

        self.title("Donor Management System")
        self.geometry("800x550")
        self.minsize(650, 450)
        initialize_database()
        self.current_user = None
        users = list_users()

        if not any(user["role"] == "administrator" for user in users):
          self.show_setup()
        else:
         self.show_login()
        

    # ---------- helpers ----------

    def _switch_to(self, screen_class, **kwargs):
        """Destroy whatever is on screen and show a new screen."""
        for widget in self.winfo_children():
            widget.destroy()

        screen = screen_class(self, **kwargs)
        screen.pack(fill="both", expand=True)

    def _require_permission(self, permission):
        """Send the user back to the dashboard if they lack permission."""
        if not user_has_permission(self.current_user, permission):
            self.show_dashboard()
            return False
        return True

    # ---------- login / dashboard ----------

    def show_login(self):
        self.current_user = None
        self._switch_to(loginPageScreen, on_login=self.handle_login)

    def handle_login(self, username, password):
        user = authenticate_user(username, password)

        if user is None:
            return False

        self.current_user = user
        self.show_dashboard()
        return True

    def show_dashboard(self):
        # Never display the dashboard without an authenticated session.
        if self.current_user is None:
            self.show_login()
            return

        self._switch_to(
            MainMenuScreen,
            user=self.current_user,
            on_records=self.show_records,
            on_upload=self.show_upload,
            on_receipts=self.show_tax_receipts,
            on_admin=self.show_admin,
            on_change_password=self.show_change_password,
            on_logout=self.show_login,
        )
    def show_setup(self):
     self.current_user = None

     self._switch_to(
        FirstAdminSetupPage,
        on_complete=self.show_login,
    )
    # ---------- other screens ----------

    def show_change_password(self):
        # Any logged-in user may change their own password.
        if self.current_user is None:
            self.show_login()
            return

        self._switch_to(
            ChangePasswordScreen,
            user=self.current_user,
            on_back=self.show_dashboard,
        )

    def show_upload(self):
        if self._require_permission("upload_files"):
            self._switch_to(
                UploadFilesScreen,
                on_back=self.show_dashboard,
                current_user=self.current_user,
            )

    def show_tax_receipts(self):
        if self._require_permission("generate_receipts"):
            self._switch_to(
             TaxReceiptsScreen,
             on_back=self.show_dashboard,
             current_user=self.current_user,
)
            

    def show_admin(self):
     if not user_has_permission(self.current_user, "manage_users"):
        messagebox.showerror(
            "Access Denied", "Administrator access is required."
        )
        return

     else :
        self._switch_to(
        AdminScreen,
        on_back=self.show_dashboard,
        current_user=self.current_user,
    )

    def show_records(self):
        if self._require_permission("view_records"):
            self._switch_to(
                DonorRecordsScreen,
                on_back=self.show_dashboard,
                current_user=self.current_user,
            )


            

if __name__ == "__main__":
    app = DonorApp()
    app.mainloop()
