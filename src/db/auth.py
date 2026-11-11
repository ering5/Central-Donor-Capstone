"""Authentication and user management for Central Donor."""

from db.audit import ensure_audit_table, log_event
from db.encryption import IntegrityError, database_session
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError


# Store the database in the project's data folder.
PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "donor.db"

password_hasher = PasswordHasher()

VALID_ROLES = {"administrator", "regular", "viewer"}

# Friendly names used in audit-log entries.
ROLE_LABELS = {
    "administrator": "Administrator",
    "regular": "Regular User",
    "viewer": "Viewer",
}

MAX_LOGGED_USERNAME = 50


def initialize_database():
    """Create the users and audit tables if they do not already exist."""
    with database_session() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL
                    CHECK(role IN ('administrator', 'regular', 'viewer')),
                active INTEGER NOT NULL DEFAULT 1
                    CHECK(active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        ensure_audit_table(connection)


def user_has_permission(user, permission):
    """Central place to define which roles can perform each action."""

    permissions = {
        "view_records": {"administrator", "regular", "viewer"},
        "edit_records": {"administrator", "regular"},
        "export_records": {"administrator", "regular"},
        "upload_files": {"administrator", "regular"},
        "generate_receipts": {"administrator", "regular"},
        "manage_users": {"administrator"},
        "admin_tools": {"administrator"},
    }

    return (
        user is not None
        and user.get("role") in permissions.get(permission, set())
    )


def _require_admin(current_user):
    if not user_has_permission(current_user, "manage_users"):
        raise PermissionError("Administrator access is required.")


def _validate_password(password):
    if len(password) < 12:
        raise ValueError("Password must be at least 12 characters long.")


def _get_user_row(connection, user_id):
    row = connection.execute(
        "SELECT id, username, role, active FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()

    if row is None:
        raise ValueError("User account not found.")

    return row


def create_user(username, password, role, actor=None):
    """Create a user account. Call only after checking admin permissions.

    actor is the administrator creating the account (for the audit log).
    Leave it out only for system actions such as first-time setup.
    """

    username = username.strip()

    if len(username) < 3 or len(username) > 50:
        raise ValueError("Username must be 3–50 characters long.")

    if not username.replace("_", "").replace("-", "").isalnum():
        raise ValueError(
            "Use only letters, numbers, underscores, and hyphens."
        )

    _validate_password(password)

    if role not in VALID_ROLES:
        raise ValueError("Invalid user role.")

    password_hash = password_hasher.hash(password)

    try:
        with database_session() as connection:
            cursor = connection.execute(
                """
                INSERT INTO users (username, password_hash, role)
                VALUES (?, ?, ?)
                """,
                (username, password_hash, role),
            )
            log_event(
                connection, actor, "user_created", "user", cursor.lastrowid,
                f"Created account '{username}' with role "
                f"{ROLE_LABELS[role]}.",
            )
    except IntegrityError as exc:
        raise ValueError("That username already exists.") from exc


def _log_failed_login(known_username, reason):
    """Record a failed sign-in.

    Only usernames that match a real account are stored. Anything else is
    recorded as an unknown username without the text, because people
    sometimes type their password into the username box by mistake.
    """
    actor = None
    if known_username:
        actor = {"id": None, "username": known_username[:MAX_LOGGED_USERNAME]}

    with database_session() as connection:
        log_event(connection, actor, "login_failed", "user", None, reason)


def authenticate_user(username, password):
    """Return user details on success, or None on failure."""

    with database_session() as connection:
        user = connection.execute(
            """
            SELECT id, username, password_hash, role, active
            FROM users
            WHERE username = ? COLLATE NOCASE
            """,
            (username.strip(),),
        ).fetchone()

    if user is None:
        _log_failed_login(None, "Failed sign-in: unknown username.")
        return None

    if not user["active"]:
        _log_failed_login(
            user["username"], "Failed sign-in: the account is deactivated."
        )
        return None

    try:
        password_hasher.verify(user["password_hash"], password)
    except (VerifyMismatchError, VerificationError, ValueError):
        _log_failed_login(
            user["username"], "Failed sign-in: incorrect password."
        )
        return None

    # Upgrade older password hashes when Argon2 parameters change.
    if password_hasher.check_needs_rehash(user["password_hash"]):
        new_hash = password_hasher.hash(password)
        with database_session() as connection:
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (new_hash, user["id"]),
            )

    result = {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
    }

    with database_session() as connection:
        log_event(
            connection, result, "login", "user", result["id"], "Signed in."
        )

    return result


def list_users():
    """Return account details without password hashes."""
    with database_session() as connection:
        rows = connection.execute(
            """
            SELECT id, username, role, active, created_at
            FROM users
            ORDER BY username COLLATE NOCASE
            """
        ).fetchall()

    return [dict(row) for row in rows]


def _store_password(connection, user_id, new_hash, actor, action):
    user = _get_user_row(connection, user_id)

    connection.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (new_hash, user_id),
    )

    if action == "password_reset":
        details = f"Password reset for '{user['username']}'."
    else:
        details = f"Password changed for '{user['username']}'."

    log_event(connection, actor, action, "user", user_id, details)


def change_password(user_id, new_password, actor=None):
    """Change a password. Callers must check permissions first.

    For admin resets use reset_user_password(), which checks for you.
    """

    _validate_password(new_password)
    new_hash = password_hasher.hash(new_password)

    with database_session() as connection:
        _store_password(
            connection, user_id, new_hash, actor, "password_changed"
        )


# ---------------------------------------------------------------------------
# Administrator actions
# ---------------------------------------------------------------------------

def _is_last_active_admin(connection, user_id):
    """True if this user is the only active administrator."""
    row = _get_user_row(connection, user_id)

    if row["role"] != "administrator" or not row["active"]:
        return False

    others = connection.execute(
        """
        SELECT COUNT(*) FROM users
        WHERE role = 'administrator' AND active = 1 AND id != ?
        """,
        (user_id,),
    ).fetchone()[0]

    return others == 0


def set_user_active(current_user, target_user_id, active):
    """Allow administrators to deactivate or reactivate accounts."""

    _require_admin(current_user)

    if current_user["id"] == target_user_id and not active:
        raise ValueError("You cannot deactivate your own account.")

    with database_session() as connection:
        target = _get_user_row(connection, target_user_id)

        if not active and _is_last_active_admin(connection, target_user_id):
            raise ValueError(
                "At least one active administrator must remain."
            )

        connection.execute(
            "UPDATE users SET active = ? WHERE id = ?",
            (int(active), target_user_id),
        )

        log_event(
            connection, current_user,
            "user_reactivated" if active else "user_deactivated",
            "user", target_user_id,
            f"{'Reactivated' if active else 'Deactivated'} account "
            f"'{target['username']}'.",
        )


def update_user_role(current_user, target_user_id, new_role):
    """Change a user's role (administrators only)."""

    _require_admin(current_user)

    if new_role not in VALID_ROLES:
        raise ValueError("Invalid user role.")

    if current_user["id"] == target_user_id:
        raise ValueError("You cannot change your own role.")

    with database_session() as connection:
        target = _get_user_row(connection, target_user_id)

        if (
            new_role != "administrator"
            and _is_last_active_admin(connection, target_user_id)
        ):
            raise ValueError(
                "At least one active administrator must remain."
            )

        if target["role"] == new_role:
            return

        connection.execute(
            "UPDATE users SET role = ? WHERE id = ?",
            (new_role, target_user_id),
        )

        log_event(
            connection, current_user, "user_role_changed",
            "user", target_user_id,
            f"Changed role of '{target['username']}' from "
            f"{ROLE_LABELS[target['role']]} to {ROLE_LABELS[new_role]}.",
        )


def reset_user_password(current_user, target_user_id, new_password):
    """Set a new password for any account (administrators only)."""

    _require_admin(current_user)
    _validate_password(new_password)
    new_hash = password_hasher.hash(new_password)

    with database_session() as connection:
        _store_password(
            connection, target_user_id, new_hash, current_user,
            "password_reset",
        )


def delete_user(current_user, target_user_id):
    """Permanently delete an account (administrators only)."""

    _require_admin(current_user)

    if current_user["id"] == target_user_id:
        raise ValueError("You cannot delete your own account.")

    with database_session() as connection:
        target = _get_user_row(connection, target_user_id)

        if _is_last_active_admin(connection, target_user_id):
            raise ValueError(
                "At least one active administrator must remain."
            )

        connection.execute(
            "DELETE FROM users WHERE id = ?", (target_user_id,)
        )

        log_event(
            connection, current_user, "user_deleted", "user", target_user_id,
            f"Deleted account '{target['username']}' "
            f"({ROLE_LABELS[target['role']]}).",
        )