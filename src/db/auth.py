"""Authentication and user management for Central Donor."""

from db.encryption import get_connection
import sqlite3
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


def initialize_database():
    """Create the users table if it does not already exist."""
    with get_connection() as connection:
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


def user_has_permission(user, permission):
    """Central place to define which roles can perform each action."""

    permissions = {
        "view_records": {"administrator", "regular", "viewer"},
        "edit_records": {"administrator", "regular"},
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


def create_user(username, password, role):
    """Create a user account. Call only after checking admin permissions."""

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
        with get_connection() as connection:
            connection.execute(
                """
                INSERT INTO users (username, password_hash, role)
                VALUES (?, ?, ?)
                """,
                (username, password_hash, role),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("That username already exists.") from exc


def authenticate_user(username, password):
    """Return user details on success, or None on failure."""

    with get_connection() as connection:
        user = connection.execute(
            """
            SELECT id, username, password_hash, role
            FROM users
            WHERE username = ? COLLATE NOCASE
              AND active = 1
            """,
            (username.strip(),),
        ).fetchone()

    if user is None:
        return None

    try:
        password_hasher.verify(user["password_hash"], password)
    except (VerifyMismatchError, VerificationError, ValueError):
        return None

    # Upgrade older password hashes when Argon2 parameters change.
    if password_hasher.check_needs_rehash(user["password_hash"]):
        new_hash = password_hasher.hash(password)
        with get_connection() as connection:
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (new_hash, user["id"]),
            )

    return {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
    }


def list_users():
    """Return account details without password hashes."""
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, username, role, active, created_at
            FROM users
            ORDER BY username COLLATE NOCASE
            """
        ).fetchall()

    return [dict(row) for row in rows]


def change_password(user_id, new_password):
    """Change a password. Callers must check permissions first.

    For admin resets use reset_user_password(), which checks for you.
    """

    _validate_password(new_password)

    new_hash = password_hasher.hash(new_password)

    with get_connection() as connection:
        result = connection.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (new_hash, user_id),
        )

        if result.rowcount == 0:
            raise ValueError("User account not found.")


# ---------------------------------------------------------------------------
# Administrator actions
# ---------------------------------------------------------------------------

def _is_last_active_admin(connection, user_id):
    """True if this user is the only active administrator."""
    row = connection.execute(
        "SELECT role, active FROM users WHERE id = ?", (user_id,)
    ).fetchone()

    if row is None:
        raise ValueError("User account not found.")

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

    with get_connection() as connection:
        if not active and _is_last_active_admin(connection, target_user_id):
            raise ValueError(
                "At least one active administrator must remain."
            )

        result = connection.execute(
            "UPDATE users SET active = ? WHERE id = ?",
            (int(active), target_user_id),
        )

        if result.rowcount == 0:
            raise ValueError("User account not found.")


def update_user_role(current_user, target_user_id, new_role):
    """Change a user's role (administrators only)."""

    _require_admin(current_user)

    if new_role not in VALID_ROLES:
        raise ValueError("Invalid user role.")

    if current_user["id"] == target_user_id:
        raise ValueError("You cannot change your own role.")

    with get_connection() as connection:
        if (
            new_role != "administrator"
            and _is_last_active_admin(connection, target_user_id)
        ):
            raise ValueError(
                "At least one active administrator must remain."
            )

        result = connection.execute(
            "UPDATE users SET role = ? WHERE id = ?",
            (new_role, target_user_id),
        )

        if result.rowcount == 0:
            raise ValueError("User account not found.")


def reset_user_password(current_user, target_user_id, new_password):
    """Set a new password for any account (administrators only)."""

    _require_admin(current_user)
    change_password(target_user_id, new_password)


def delete_user(current_user, target_user_id):
    """Permanently delete an account (administrators only)."""

    _require_admin(current_user)

    if current_user["id"] == target_user_id:
        raise ValueError("You cannot delete your own account.")

    with get_connection() as connection:
        if _is_last_active_admin(connection, target_user_id):
            raise ValueError(
                "At least one active administrator must remain."
            )

        result = connection.execute(
            "DELETE FROM users WHERE id = ?", (target_user_id,)
        )

        if result.rowcount == 0:
            raise ValueError("User account not found.")
