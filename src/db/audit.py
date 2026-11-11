"""Audit log: a permanent record of who did what, and when.

Entries are written inside the same database transaction as the change they
describe, so a change is never saved without its log entry and a rolled-back
change never leaves one behind. The table is append-only: database triggers
reject any attempt to edit or delete an entry.

Never put passwords or password hashes in an entry.
"""

from datetime import datetime, timezone

from db.encryption import database_session

ACTION_LABELS = {
    "login": "Signed in",
    "login_failed": "Failed sign-in",
    "user_created": "User created",
    "user_deleted": "User deleted",
    "user_role_changed": "Role changed",
    "user_deactivated": "User deactivated",
    "user_reactivated": "User reactivated",
    "password_reset": "Password reset",
    "password_changed": "Password changed",
    "donor_created": "Donor added",
    "donor_edited": "Donor edited",
    "donation_added": "Donation added",
    "donation_edited": "Donation edited",
    "donations_imported": "Donations imported",
    "receipt_issued": "Receipt issued",
    "receipt_voided": "Receipt voided",
    "charity_settings_changed": "Charity details changed",
    "database_backup_created": "Backup created",
    "database_restored": "Database restored",
    "recovery_key_viewed": "Recovery key viewed",
    "recovery_key_denied": "Recovery key request denied",
    "donations_exported": "Donations exported",
}

CATEGORY_LABELS = {
    "all": "All activity",
    "logins": "Sign-ins",
    "users": "User accounts",
    "donations": "Donations and donors",
    "receipts": "Receipts and settings",
    "system": "Backups and security",
}

CATEGORY_ACTIONS = {
    "all": None,
    "logins": ("login", "login_failed"),
    "users": (
        "user_created",
        "user_deleted",
        "user_role_changed",
        "user_deactivated",
        "user_reactivated",
        "password_reset",
        "password_changed",
    ),
    "donations": (
        "donor_created",
        "donor_edited",
        "donation_added",
        "donation_edited",
        "donations_imported",
    ),
    "receipts": (
        "receipt_issued",
        "receipt_voided",
        "charity_settings_changed",
    ),
    "system": (
        "database_backup_created",
        "database_restored",
        "recovery_key_viewed",
        "recovery_key_denied",
        "donations_exported",
    ),
}

MAX_DETAILS_LENGTH = 2000


def ensure_audit_table(connection):
    """Create the audit table and its protection triggers if missing."""

    connection.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            user_id INTEGER,
            username TEXT,
            action TEXT NOT NULL,
            target_type TEXT,
            target_id INTEGER,
            details TEXT NOT NULL DEFAULT ''
        )
    """)

    # No foreign key on user_id on purpose: entries must survive the
    # deletion of the account that made them (username is kept as text).
    connection.execute("""
        CREATE TRIGGER IF NOT EXISTS audit_log_no_update
        BEFORE UPDATE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'Audit log entries cannot be changed.');
        END
    """)
    connection.execute("""
        CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
        BEFORE DELETE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'Audit log entries cannot be deleted.');
        END
    """)


def log_event(
    connection,
    actor,
    action,
    target_type=None,
    target_id=None,
    details="",
):
    """Add one entry using the caller's open connection/transaction.

    actor is the user dict ({"id": ..., "username": ...}) or None for
    changes made by the system itself (shown as "System").
    """
    ensure_audit_table(connection)

    actor = actor or {}

    connection.execute(
        """
        INSERT INTO audit_log
            (user_id, username, action, target_type, target_id, details)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            actor.get("id"),
            actor.get("username"),
            action,
            target_type,
            target_id,
            str(details)[:MAX_DETAILS_LENGTH],
        ),
    )


def clip(text, length=100):
    """Shorten long values so log details stay readable."""
    text = str(text)
    return text if len(text) <= length else text[: length - 1] + "\u2026"


def to_local_time(timestamp):
    """Convert a stored UTC timestamp to the computer's local time."""
    try:
        moment = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(timestamp)

    return (
        moment.replace(tzinfo=timezone.utc)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M:%S")
    )


def list_audit_log(current_user, search="", category="all", limit=1000):
    """Return log entries, newest first (administrators only).

    search matches the user, the action name and the details text.
    category is one of the keys of CATEGORY_LABELS.
    """
    # Imported here because db.auth imports this module.
    from db.auth import user_has_permission

    if not user_has_permission(current_user, "admin_tools"):
        raise PermissionError(
            "Administrator access is required to view the activity log."
        )

    if category not in CATEGORY_ACTIONS:
        raise ValueError("Unknown activity category.")

    clauses = []
    params = []

    actions = CATEGORY_ACTIONS[category]
    if actions:
        clauses.append(f"action IN ({','.join('?' * len(actions))})")
        params.extend(actions)

    text = (search or "").strip().lower()
    if text:
        escaped = (
            text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        like = f"%{escaped}%"

        search_sql = [
            "COALESCE(username, 'System') LIKE ? ESCAPE '\\'",
            "details LIKE ? ESCAPE '\\'",
        ]
        params.extend([like, like])

        label_matches = [
            action for action, label in ACTION_LABELS.items()
            if text in label.lower()
        ]
        if label_matches:
            search_sql.append(
                f"action IN ({','.join('?' * len(label_matches))})"
            )
            params.extend(label_matches)

        clauses.append("(" + " OR ".join(search_sql) + ")")

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with database_session() as connection:
        ensure_audit_table(connection)
        rows = connection.execute(
            f"""
            SELECT id, created_at, user_id, username, action,
                   target_type, target_id, details
            FROM audit_log
            {where}
            ORDER BY id DESC
            LIMIT ?
            """,
            (*params, int(limit)),
        ).fetchall()

    return [
        {
            "id": row["id"],
            "time": to_local_time(row["created_at"]),
            "user": row["username"] or "System",
            "action": row["action"],
            "action_label": ACTION_LABELS.get(row["action"], row["action"]),
            "target_type": row["target_type"],
            "target_id": row["target_id"],
            "details": row["details"],
        }
        for row in rows
    ]