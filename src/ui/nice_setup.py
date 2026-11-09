"""nice_setup.py """
import customtkinter as ctk

from db.auth import (
    initialize_database,
    create_user,
    list_users,
)
from db.encryption import export_recovery_key


class FirstAdminSetupPage(ctk.CTkFrame):

    def __init__(self, master, on_complete=None):
        super().__init__(master, fg_color="transparent")

        self.on_complete = on_complete
        self.show_password = False
        self.recovery_key = None

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Centered setup card
        self.card = ctk.CTkFrame(
            self,
            corner_radius=18,
            width=480
        )
        self.card.grid(row=0, column=0, padx=20, pady=30)
        self.card.grid_columnconfigure(0, weight=1)
        self.card.grid_propagate(False)
        self.card.configure(width=480, height=560)

        self.show_initial_setup()

    def clear_card(self):
        for widget in self.card.winfo_children():
            widget.destroy()

    def show_initial_setup(self):

        self.clear_card()

        # Header
        ctk.CTkLabel(
            self.card,
            text="Donation Management System",
            font=ctk.CTkFont(size=23, weight="bold")
        ).pack(pady=(35, 5))

        ctk.CTkLabel(
            self.card,
            text="First-Time Setup",
            font=ctk.CTkFont(size=16),
            text_color="gray"
        ).pack(pady=(0, 20))

        ctk.CTkLabel(
            self.card,
            text="Create Administrator Account",
            font=ctk.CTkFont(size=19, weight="bold")
        ).pack(pady=(5, 8))

        ctk.CTkLabel(
            self.card,
            text=(
                "Create the first administrator account to begin\n"
                "managing your donation records."
            ),
            font=ctk.CTkFont(size=13),
            text_color="gray"
        ).pack(pady=(0, 25))

        # Initialize database and check for existing administrator
        try:
            initialize_database()

            if any(
                user["role"] == "administrator"
                for user in list_users()
            ):
                self.show_existing_admin()
                return

        except RuntimeError as error:
            self.show_error_page(
                f"Unable to initialize the database:\n{error}"
            )
            return

        # Username
        ctk.CTkLabel(
            self.card,
            text="Username",
            anchor="w",
            font=ctk.CTkFont(size=13, weight="bold")
        ).pack(fill="x", padx=55, pady=(0, 5))

        self.username_entry = ctk.CTkEntry(
            self.card,
            width=370,
            height=40,
            placeholder_text="Enter username"
        )
        self.username_entry.pack(pady=(0, 15))

        # Password
        ctk.CTkLabel(
            self.card,
            text="Password",
            anchor="w",
            font=ctk.CTkFont(size=13, weight="bold")
        ).pack(fill="x", padx=55, pady=(0, 5))

        self.password_entry = ctk.CTkEntry(
            self.card,
            width=370,
            height=40,
            placeholder_text="Minimum 12 characters",
            show="*"
        )
        self.password_entry.pack(pady=(0, 15))

        # Confirm password
        ctk.CTkLabel(
            self.card,
            text="Confirm Password",
            anchor="w",
            font=ctk.CTkFont(size=13, weight="bold")
        ).pack(fill="x", padx=55, pady=(0, 5))

        self.confirm_entry = ctk.CTkEntry(
            self.card,
            width=370,
            height=40,
            placeholder_text="Re-enter password",
            show="*"
        )
        self.confirm_entry.pack(pady=(0, 10))

        # Password visibility
        self.visibility_button = ctk.CTkButton(
            self.card,
            text="Show Password",
            width=120,
            height=28,
            fg_color="transparent",
            text_color=("gray20", "gray80"),
            hover_color=("gray85", "gray25"),
            command=self.toggle_password
        )
        self.visibility_button.pack(pady=(0, 10))

        # Error message
        self.error_label = ctk.CTkLabel(
            self.card,
            text="",
            text_color="#E05252",
            font=ctk.CTkFont(size=12)
        )
        self.error_label.pack(pady=5)

        # Create account
        ctk.CTkButton(
            self.card,
            text="Create Administrator Account",
            width=370,
            height=42,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self.create_admin
        ).pack(pady=(10, 20))

    def toggle_password(self):

        self.show_password = not self.show_password

        visibility = "" if self.show_password else "*"

        self.password_entry.configure(show=visibility)
        self.confirm_entry.configure(show=visibility)

        self.visibility_button.configure(
            text="Hide Password" if self.show_password
            else "Show Password"
        )

    def create_admin(self):

        username = self.username_entry.get().strip()
        password = self.password_entry.get()
        confirm = self.confirm_entry.get()

        # Validate input
        if not username:
            self.error_label.configure(
                text="Please enter a username."
            )
            return

        if len(password) < 12:
            self.error_label.configure(
                text="Password must be at least 12 characters."
            )
            return

        if password != confirm:
            self.error_label.configure(
                text="Passwords do not match."
            )
            return

        # Create administrator
        try:
            create_user(
                username,
                password,
                "administrator"
            )

        except ValueError as error:
            self.error_label.configure(text=str(error))
            return

        # Generate recovery key
        try:
            self.recovery_key = export_recovery_key()

        except Exception:
            self.show_error_page(
                "The administrator account was created, but the "
                "recovery key could not be exported.\n\n"
                "Do not close the application until this issue "
                "has been resolved."
            )
            return

        self.show_recovery_key()

    def show_recovery_key(self):

        self.clear_card()

        ctk.CTkLabel(
            self.card,
            text="Administrator Created!",
            font=ctk.CTkFont(size=23, weight="bold")
        ).pack(pady=(40, 10))

        ctk.CTkLabel(
            self.card,
            text="Database Recovery Key",
            font=ctk.CTkFont(size=18, weight="bold")
        ).pack(pady=(10, 15))

        ctk.CTkLabel(
            self.card,
            text=(
                "Your database is encrypted. This recovery key is\n"
                "essential if your computer or Windows account is\n"
                "replaced, reset, or becomes inaccessible."
            ),
            justify="center",
            text_color="gray"
        ).pack(pady=(0, 20))

        # Display recovery key
        self.key_entry = ctk.CTkTextbox(
            self.card,
            width=370,
            height=85,
            wrap="word",
            font=ctk.CTkFont(size=13)
        )
        self.key_entry.pack(pady=5)

        self.key_entry.insert("1.0", self.recovery_key)
        self.key_entry.configure(state="disabled")

        # Copy key
        ctk.CTkButton(
            self.card,
            text="Copy Recovery Key",
            width=200,
            height=35,
            command=self.copy_recovery_key
        ).pack(pady=15)

        ctk.CTkLabel(
            self.card,
            text=(
                "Store this key somewhere safe, away from this\n"
                "computer. A password manager or locked drawer\n"
                "are good options."
            ),
            justify="center",
            text_color="gray"
        ).pack(pady=5)

        # Confirmation
        self.saved_var = ctk.BooleanVar(value=False)

        ctk.CTkCheckBox(
            self.card,
            text="I have safely stored my recovery key.",
            variable=self.saved_var
        ).pack(pady=(20, 10))

        ctk.CTkButton(
            self.card,
            text="Finish Setup",
            width=370,
            height=42,
            command=self.finish_setup
        ).pack(pady=10)

    def copy_recovery_key(self):

        if self.recovery_key is None:
            return

        self.clipboard_clear()
        self.clipboard_append(self.recovery_key)

    def finish_setup(self):

        if not self.saved_var.get():
            return

        self.recovery_key = None

        self.clear_card()

        ctk.CTkLabel(
            self.card,
            text="Setup Complete!",
            font=ctk.CTkFont(size=25, weight="bold")
        ).pack(pady=(130, 15))

        ctk.CTkLabel(
            self.card,
            text=(
                "Your administrator account is ready.\n"
                "You can now begin using the application."
            ),
            justify="center",
            text_color="gray"
        ).pack(pady=10)

        ctk.CTkButton(
            self.card,
            text="Continue to Login",
            width=250,
            height=42,
            command=self.complete
        ).pack(pady=30)

    def complete(self):

        if self.on_complete:
            self.on_complete()

    def show_existing_admin(self):

        self.clear_card()

        ctk.CTkLabel(
            self.card,
            text="Setup Already Completed",
            font=ctk.CTkFont(size=22, weight="bold")
        ).pack(pady=(130, 15))

        ctk.CTkLabel(
            self.card,
            text=(
                "An administrator account already exists.\n"
                "First-time setup is no longer available."
            ),
            justify="center",
            text_color="gray"
        ).pack(pady=10)

    def show_error_page(self, message):

        self.clear_card()

        ctk.CTkLabel(
            self.card,
            text="Setup Error",
            font=ctk.CTkFont(size=23, weight="bold"),
            text_color="#E05252"
        ).pack(pady=(100, 20))

        ctk.CTkLabel(
            self.card,
            text=message,
            wraplength=380,
            justify="center"
        ).pack(padx=30, pady=10)
