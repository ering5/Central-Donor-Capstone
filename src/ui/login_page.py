
"""Login screen for the Central Donor application."""

import customtkinter as ctk
from tkinter import messagebox


class loginPageScreen(ctk.CTkFrame):

    def __init__(self, master, on_login):
        super().__init__(master)

        self.on_login = on_login
        self.show_login()

    def show_login(self):
        for widget in self.winfo_children():
            widget.destroy()

        self.login_frame = ctk.CTkFrame(
            self,
            width=380,
            corner_radius=15,
        )
        self.login_frame.place(
            relx=0.5,
            rely=0.5,
            anchor="center",
        )

        ctk.CTkLabel(
            self.login_frame,
            text="Donation Management System",
            font=("Arial", 24, "bold"),
            wraplength=330,
        ).pack(pady=(30, 8), padx=20)

        ctk.CTkLabel(
            self.login_frame,
            text="Please log in to continue.",
            font=("Arial", 14),
        ).pack(pady=(0, 25))

        self.username_entry = ctk.CTkEntry(
            self.login_frame,
            width=300,
            height=40,
            placeholder_text="Username",
        )
        self.username_entry.pack(pady=10)

        self.password_entry = ctk.CTkEntry(
            self.login_frame,
            width=300,
            height=40,
            placeholder_text="Password",
            show="*",
        )
        self.password_entry.pack(pady=10)

        self.password_entry.bind(
            "<Return>", lambda event: self.attempt_login()
        )

        ctk.CTkButton(
            self.login_frame,
            text="Log In",
            width=300,
            height=40,
            command=self.attempt_login,
        ).pack(pady=(20, 30))

        self.username_entry.focus_set()

    def attempt_login(self):
        username = self.username_entry.get().strip()
        password = self.password_entry.get()

        if not username or not password:
            messagebox.showwarning(
                "Missing Information",
                "Please enter your username and password.",
                parent=self,
            )
            return

        # The application verifies the credentials.
        success = self.on_login(username, password)

        if not success:
            messagebox.showerror(
                "Login Failed",
                "Invalid username or password, or the account is inactive.",
                parent=self,
            )
