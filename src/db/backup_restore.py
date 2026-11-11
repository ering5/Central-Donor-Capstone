"""Backup and Restore window for the administrator tools."""
import customtkinter as ctk
from tkinter import filedialog, messagebox

from db.backup import (
    BACKUP_EXTENSION,
    BackupError,
    BackupKeyError,
    create_backup,
    default_backup_name,
    describe,
    get_backup_status,
    inspect_backup,
    restore_backup,
    reveal_recovery_key,
)

BACKUP_FILE_TYPES = [
    ("Central Donor backup", f"*{BACKUP_EXTENSION}"),
    ("All files", "*.*"),
]


class _ModalWindow(ctk.CTkToplevel):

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

    def destroy(self):
        parent = self.master
        super().destroy()
        # Closing a window that was opened on top of another modal window
        # releases the grab, so give it back to the one underneath.
        if isinstance(parent, _ModalWindow):
            try:
                parent.after(50, parent._make_modal)
            except Exception:
                pass


class PromptDialog(_ModalWindow):
    """Ask for one piece of text (a password or a recovery key)."""

    def __init__(self, master, title, message, on_submit, secret=False):
        super().__init__(master, title, 460, 230)
        self.on_submit = on_submit

        ctk.CTkLabel(
            self, text=message, wraplength=410, justify="left", anchor="w"
        ).pack(fill="x", padx=25, pady=(22, 8))

        self.entry = ctk.CTkEntry(self, show="\u2022" if secret else "")
        self.entry.pack(fill="x", padx=25)
        self.entry.bind("<Return>", lambda event: self.submit())

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=22)
        ctk.CTkButton(
            buttons, text="OK", width=100, command=self.submit
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Cancel", width=100, fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(side="left")

        self.after(150, self.entry.focus_set)

    def submit(self):
        value = self.entry.get()
        self.destroy()
        self.on_submit(value)


class RecoveryKeyDialog(_ModalWindow):

    def __init__(self, master, key):
        super().__init__(master, "Recovery Key", 520, 340)
        self.key = key

        ctk.CTkLabel(
            self, text="Recovery Key", font=("Arial", 22, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 0))

        ctk.CTkLabel(
            self,
            text="This key opens the donor database and every backup. If "
                 "this computer is lost or replaced, backups cannot be "
                 "restored without it. Keep it somewhere safe and away "
                 "from this computer, such as a password manager or a "
                 "printed copy in a locked drawer. Never email it.",
            wraplength=470, justify="left", anchor="w"
        ).pack(fill="x", padx=25, pady=(8, 10))

        grouped = "\n".join(
            " ".join(key[i:i + 8] for i in range(start, start + 32, 8))
            for start in (0, 32)
        )
        box = ctk.CTkTextbox(self, height=60, font=("Courier New", 14))
        box.pack(fill="x", padx=25)
        box.insert("1.0", grouped)
        box.configure(state="disabled")

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=20)
        self.copy_button = ctk.CTkButton(
            buttons, text="Copy to Clipboard", width=150, command=self.copy
        )
        self.copy_button.pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Close", width=100, fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(side="left")

    def copy(self):
        self.clipboard_clear()
        self.clipboard_append(self.key)
        self.copy_button.configure(text="Copied")


class BackupRestoreDialog(_ModalWindow):

    def __init__(self, master, current_user, on_restored):
        super().__init__(master, "Backup and Restore", 580, 640)

        self.current_user = current_user
        self.on_restored = on_restored

        self.build_widgets()
        self.refresh_status()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _heading(self, text):
        ctk.CTkLabel(
            self, text=text, font=("Arial", 17, "bold"), anchor="w"
        ).pack(fill="x", padx=25, pady=(20, 0))

    def _text(self, text, color=None):
        label = ctk.CTkLabel(
            self, text=text, wraplength=530, justify="left", anchor="w",
            text_color=color
        )
        label.pack(fill="x", padx=25, pady=(4, 0))
        return label

    def build_widgets(self):

        ctk.CTkLabel(
            self, text="Backup and Restore", font=("Arial", 24, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 0))

        self.status_label = self._text("", color="gray")
        self.status_label.configure(font=("Arial", 14, "bold"))

        self._heading("Back up")
        self._text(
            "Saves a complete copy of everything: donors, donations, "
            "receipts, user accounts and settings. The copy is encrypted. "
            "Save it on a USB drive or in a cloud-synced folder, not only "
            "on this computer, so it survives if this computer is lost."
        )
        self.backup_button = ctk.CTkButton(
            self, text="Create Backup...", width=200, height=36,
            command=self.create_backup
        )
        self.backup_button.pack(anchor="w", padx=25, pady=(10, 0))

        self._heading("Restore")
        self._text(
            "Replaces everything in the program with the contents of a "
            "backup. Anything entered after that backup was made is lost. "
            "A safety copy of the current data is saved first. Everyone "
            "is signed out afterwards.",
        )
        self.restore_button = ctk.CTkButton(
            self, text="Restore from Backup...", width=200, height=36,
            fg_color="#b33a3a", hover_color="#8f2e2e", command=self.restore
        )
        self.restore_button.pack(anchor="w", padx=25, pady=(10, 0))

        self._heading("Recovery key")
        self._text(
            "Backups can only be restored on a new computer with the "
            "recovery key. You will be asked for your password."
        )
        ctk.CTkButton(
            self, text="Show Recovery Key...", width=200, height=36,
            fg_color="gray", hover_color="dim gray", command=self.show_key
        ).pack(anchor="w", padx=25, pady=(10, 0))

        self.folder_label = self._text("", color="gray")
        self.folder_label.pack_configure(pady=(20, 0))

        ctk.CTkButton(
            self, text="Close", width=100, fg_color="gray",
            hover_color="dim gray", command=self.destroy
        ).pack(anchor="w", padx=25, pady=20)

    def refresh_status(self):

        try:
            status = get_backup_status(self.current_user)
        except Exception as exc:
            self.status_label.configure(
                text=f"Could not check the last backup: {exc}",
                text_color="#b33a3a"
            )
            return

        if status["last_backup"] is None:
            text = "No backup has been made yet."
        else:
            days = status["days_ago"]
            when = (
                "today" if days == 0
                else "yesterday" if days == 1 else f"{days} days ago"
            )
            text = (
                f"Last backup: {status['last_backup']} ({when}), "
                f"by {status['last_backup_by']}."
            )
            if status["stale"]:
                text += " It is time for a new one."

        self.status_label.configure(
            text=text, text_color="#b36b00" if status["stale"] else "#2e7d32"
        )
        self.folder_label.configure(
            text="Safety copies made before a restore are kept in:\n"
                 f"{status['safety_folder']}"
        )

    # ------------------------------------------------------------------
    # Backup
    # ------------------------------------------------------------------

    def create_backup(self):

        path = filedialog.asksaveasfilename(
            parent=self, title="Save the backup as",
            initialfile=default_backup_name(),
            defaultextension=BACKUP_EXTENSION, filetypes=BACKUP_FILE_TYPES,
        )
        if not path:
            return

        self.backup_button.configure(text="Creating backup...", state="disabled")
        self.update_idletasks()

        try:
            info = create_backup(self.current_user, path)
        except (BackupError, PermissionError) as exc:
            messagebox.showerror("Backup Failed", str(exc), parent=self)
            return
        except Exception as exc:
            messagebox.showerror(
                "Backup Failed", f"The backup could not be created:\n\n{exc}",
                parent=self
            )
            return
        finally:
            self.backup_button.configure(
                text="Create Backup...", state="normal"
            )

        messagebox.showinfo(
            "Backup Saved",
            f"Saved to:\n{info['path']}\n\n"
            f"It holds {describe(info['summary'])}.\n\n"
            "Keep it away from this computer. To restore it on a different "
            "computer you will also need the recovery key.",
            parent=self
        )
        self.refresh_status()

    # ------------------------------------------------------------------
    # Restore
    # ------------------------------------------------------------------

    def restore(self):

        path = filedialog.askopenfilename(
            parent=self, title="Choose the backup to restore",
            filetypes=BACKUP_FILE_TYPES,
        )
        if path:
            self.check_backup(path, key=None)

    def check_backup(self, path, key):
        """Look inside the backup, then ask for confirmation."""

        try:
            info = inspect_backup(self.current_user, path, key)
        except BackupKeyError as exc:
            self.ask_for_recovery_key(path, str(exc))
            return
        except (BackupError, PermissionError) as exc:
            messagebox.showerror("Cannot Restore", str(exc), parent=self)
            return
        except Exception as exc:
            messagebox.showerror(
                "Cannot Restore", f"The backup could not be checked:\n\n{exc}",
                parent=self
            )
            return

        self.confirm_restore(path, key, info)

    def ask_for_recovery_key(self, path, reason):

        if not messagebox.askyesno(
            "Different Encryption Key",
            f"{reason}\n\nDo you have the recovery key for this backup?",
            parent=self
        ):
            return

        PromptDialog(
            self, "Recovery Key",
            "Enter the recovery key that belongs to this backup (shown when "
            "the program was first set up on the computer that made it). "
            "Spaces are fine.",
            on_submit=lambda text: self.check_backup(path, text)
        )

    def confirm_restore(self, path, key, info):

        backup, current = info["backup"], info["current"]

        lines = [
            "Restore this backup?",
            "",
            f"Backup file: {path.replace(chr(92), '/').split('/')[-1]}",
            f"It holds: {describe(backup)}",
            f"Last change in it: {backup['last_activity'] or 'unknown'}",
            "",
        ]

        if current:
            lines += [
                f"The program now holds: {describe(current)}",
                f"Last change in it: {current['last_activity'] or 'unknown'}",
                "",
            ]
            if (
                backup["last_activity_raw"] and current["last_activity_raw"]
                and backup["last_activity_raw"] < current["last_activity_raw"]
            ):
                lines += [
                    "WARNING: this backup is OLDER than the current data, "
                    "so newer work will be lost.",
                    "",
                ]

        lines += [
            "Everything in the program will be replaced. A safety copy of "
            "the current data is saved first, and you will be signed out "
            "and must sign in with an account from the backup.",
        ]
        if key:
            lines += [
                "",
                "The recovery key you entered will become this computer's "
                "encryption key.",
            ]

        if not messagebox.askyesno(
            "Restore Backup", "\n".join(lines), icon="warning",
            default="no", parent=self
        ):
            return

        self.restore_button.configure(text="Restoring...", state="disabled")
        self.update_idletasks()

        try:
            result = restore_backup(self.current_user, path, key)
        except (BackupError, PermissionError) as exc:
            messagebox.showerror("Restore Failed", str(exc), parent=self)
            return
        except Exception as exc:
            messagebox.showerror(
                "Restore Failed",
                f"The backup could not be restored. Nothing was changed.\n\n"
                f"{exc}", parent=self
            )
            return
        finally:
            if self.winfo_exists():
                self.restore_button.configure(
                    text="Restore from Backup...", state="normal"
                )

        safety = result["safety_copy"]
        messagebox.showinfo(
            "Restore Complete",
            f"The backup was restored ({describe(result['summary'])}).\n\n"
            + (f"The previous data was saved as:\n{safety}\n\n"
               if safety else "")
            + "You will now be signed out. Sign in with an account that "
              "existed when the backup was made.",
            parent=self
        )

        self.destroy()
        self.on_restored()

    # ------------------------------------------------------------------
    # Recovery key
    # ------------------------------------------------------------------

    def show_key(self):
        PromptDialog(
            self, "Confirm Your Password",
            "Enter your administrator password to view the recovery key.",
            on_submit=self.reveal_key, secret=True
        )

    def reveal_key(self, password):

        try:
            key = reveal_recovery_key(self.current_user, password)
        except (PermissionError, BackupError) as exc:
            messagebox.showerror("Cannot Show Key", str(exc), parent=self)
            return
        except Exception as exc:
            messagebox.showerror(
                "Cannot Show Key", f"The key could not be read:\n\n{exc}",
                parent=self
            )
            return

        RecoveryKeyDialog(self, key)