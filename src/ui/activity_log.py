"""System Activity window: shows the audit log (administrators only)."""
import customtkinter as ctk
from tkinter import ttk, messagebox

from db.audit import CATEGORY_LABELS, list_audit_log

MAX_ROWS = 1000
SEARCH_DELAY_MS = 250


class ActivityLogWindow(ctk.CTkToplevel):

    def __init__(self, master, current_user):
        super().__init__(master)

        self.current_user = current_user
        self.entries = {}
        self._search_job = None
        self.category_keys = {
            label: key for key, label in CATEGORY_LABELS.items()
        }

        self.title("System Activity")
        self.geometry("1050x680")
        self.minsize(820, 480)
        self.transient(master.winfo_toplevel())

        self.build_widgets()
        self.load_entries()

        self.after(100, self.focus_force)

    def build_widgets(self):

        ctk.CTkLabel(
            self,
            text="System Activity",
            font=("Arial", 26, "bold")
        ).pack(anchor="w", padx=25, pady=(20, 2))

        ctk.CTkLabel(
            self,
            text="A permanent record of sign-ins and changes. "
                 "Entries cannot be edited or deleted.",
            text_color="gray"
        ).pack(anchor="w", padx=25, pady=(0, 12))

        # Search and filter
        filter_frame = ctk.CTkFrame(self, fg_color="transparent")
        filter_frame.pack(fill="x", padx=25, pady=(0, 8))

        self.search_entry = ctk.CTkEntry(
            filter_frame,
            placeholder_text="Search by user, action or details...",
            height=36
        )
        self.search_entry.pack(
            side="left", fill="x", expand=True, padx=(0, 10)
        )
        self.search_entry.bind("<KeyRelease>", self.on_search_typed)

        self.category_menu = ctk.CTkOptionMenu(
            filter_frame,
            values=list(self.category_keys),
            width=190,
            command=lambda _choice: self.load_entries()
        )
        self.category_menu.set(CATEGORY_LABELS["all"])
        self.category_menu.pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            filter_frame,
            text="Refresh",
            width=90,
            height=36,
            command=self.load_entries
        ).pack(side="left")

        # Table
        table_frame = ctk.CTkFrame(self)
        table_frame.pack(fill="both", expand=True, padx=25, pady=(0, 8))

        columns = ("time", "user", "action", "details")

        self.table = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            selectmode="browse"
        )

        self.table.heading("time", text="Date and Time")
        self.table.heading("user", text="User")
        self.table.heading("action", text="Action")
        self.table.heading("details", text="Details")

        self.table.column("time", width=175, stretch=False)
        self.table.column("user", width=110, stretch=False)
        self.table.column("action", width=130, stretch=False)
        self.table.column("details", width=560)

        # Failed sign-ins stand out
        self.table.tag_configure("alert", foreground="#b33a3a")

        self.table.bind("<<TreeviewSelect>>", self.show_selected_details)

        scrollbar = ttk.Scrollbar(
            table_frame,
            orient="vertical",
            command=self.table.yview
        )
        self.table.configure(yscrollcommand=scrollbar.set)

        self.table.pack(
            side="left", fill="both", expand=True, padx=(10, 0), pady=10
        )
        scrollbar.pack(side="right", fill="y", padx=(0, 10), pady=10)

        # Full text of the selected entry (long details do not fit a row)
        self.detail_box = ctk.CTkTextbox(self, height=80, wrap="word")
        self.detail_box.pack(fill="x", padx=25, pady=(0, 8))
        self._set_detail_text("Select an entry to see its full details.")

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=25, pady=(0, 20))

        self.status_label = ctk.CTkLabel(
            footer, text="", text_color="gray"
        )
        self.status_label.pack(side="left")

        ctk.CTkButton(
            footer,
            text="Close",
            width=100,
            fg_color="gray",
            hover_color="dim gray",
            command=self.destroy
        ).pack(side="right")

    def _set_detail_text(self, text):
        self.detail_box.configure(state="normal")
        self.detail_box.delete("1.0", "end")
        self.detail_box.insert("1.0", text)
        self.detail_box.configure(state="disabled")

    def on_search_typed(self, event=None):
        """Wait for a short pause in typing before searching."""
        if self._search_job is not None:
            self.after_cancel(self._search_job)
        self._search_job = self.after(SEARCH_DELAY_MS, self.load_entries)

    def load_entries(self):
        """Reload entries using the current search text and filter."""

        self._search_job = None

        category = self.category_keys[self.category_menu.get()]

        try:
            # One extra row tells us whether the list was cut short.
            entries = list_audit_log(
                self.current_user,
                search=self.search_entry.get(),
                category=category,
                limit=MAX_ROWS + 1
            )
        except Exception as exc:
            messagebox.showerror(
                "Could Not Load Activity", str(exc), parent=self
            )
            return

        truncated = len(entries) > MAX_ROWS
        entries = entries[:MAX_ROWS]

        self.entries = {entry["id"]: entry for entry in entries}

        for item in self.table.get_children():
            self.table.delete(item)

        for entry in entries:
            self.table.insert(
                "",
                "end",
                iid=str(entry["id"]),
                values=(
                    entry["time"],
                    entry["user"],
                    entry["action_label"],
                    entry["details"]
                ),
                tags=("alert",) if entry["action"] == "login_failed" else ()
            )

        self._set_detail_text("Select an entry to see its full details.")

        if truncated:
            self.status_label.configure(
                text=f"Showing the newest {MAX_ROWS:,} matching entries. "
                     "Narrow the search to see older ones."
            )
        else:
            count = len(entries)
            self.status_label.configure(
                text=f"{count:,} {'entry' if count == 1 else 'entries'}"
            )

    def show_selected_details(self, event=None):

        selected = self.table.selection()
        if not selected:
            return

        entry = self.entries.get(int(selected[0]))
        if entry is None:
            return

        self._set_detail_text(
            f"{entry['time']}   |   {entry['user']}   |   "
            f"{entry['action_label']}\n\n{entry['details']}"
        )