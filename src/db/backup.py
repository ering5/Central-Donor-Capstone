"""Backup and restore of the encrypted database (administrators only).

A backup is a complete, consistent copy of the database file, encrypted with
the same key as the live database. It holds everything: donors, donations,
receipts and their PDF copies, user accounts, charity details and the
activity log. It does not contain the encryption key itself, so restoring on
a different computer also needs the recovery key.

Safety measures:
  * a backup is written to a temporary file, checked, and only then given its
    final name, so a half-written backup never looks like a good one
  * before a restore the current database is copied to data/backups
  * a backup is checked (right key, not damaged, has an administrator)
    before anything is replaced
  * if the restore cannot finish, the previous encryption key is put back
"""

import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from db.audit import ensure_audit_table, log_event, to_local_time
from db.auth import initialize_database, password_hasher, user_has_permission
from db.encryption import (
    DATA_DIR,
    DB_PATH,
    DatabaseError,
    connect_to,
    database_session,
    get_connection,
    get_database_key,
    notify_database_replaced,
    restore_database_key,
)

from argon2.exceptions import VerificationError, VerifyMismatchError

BACKUP_EXTENSION = ".cdbackup"
SAFETY_DIR = DATA_DIR / "backups"
SAFETY_PREFIX = "pre-restore-"
SAFETY_COPIES_KEPT = 5
STALE_AFTER_DAYS = 30

_SQLITE_HEADER = b"SQLite format 3"


class BackupError(Exception):
    """A backup or restore problem. The message is meant for the user."""


class BackupKeyError(BackupError):
    """The file could not be opened with the encryption key in use."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_admin(current_user):
    if not user_has_permission(current_user, "admin_tools"):
        raise PermissionError("Administrator access is required.")


def default_backup_name():
    return f"CentralDonor-backup-{datetime.now():%Y-%m-%d-%H%M}{BACKUP_EXTENSION}"


def _normalise_key(key):
    """Accept a recovery key typed with spaces or dashes."""
    cleaned = "".join(
        character for character in str(key or "")
        if character not in " \t\r\n-"
    )
    if len(cleaned) != 64 or any(c not in "0123456789abcdefABCDEF" for c in cleaned):
        raise BackupError(
            "A recovery key is 64 letters and digits (0-9 and a-f). "
            "Please check it and try again."
        )
    return cleaned.lower()


def _table_exists(connection, name):
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone() is not None


def _count(connection, table, where=""):
    if not _table_exists(connection, table):
        return 0
    return connection.execute(
        f"SELECT COUNT(*) FROM {table} {where}"
    ).fetchone()[0]


def _summarize(connection, require_admin):
    """Describe a database, and check that it is a usable Central Donor one."""

    if not _table_exists(connection, "users"):
        raise BackupError(
            "This file is not a Central Donor backup (it has no user "
            "accounts)."
        )

    if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise BackupError(
            "This file is damaged: the database failed its integrity check."
        )

    administrators = _count(
        connection, "users", "WHERE role = 'administrator' AND active = 1"
    )
    if require_admin and administrators == 0:
        raise BackupError(
            "This backup has no active administrator account, so nobody "
            "could sign in after restoring it."
        )

    last_activity = None
    if _table_exists(connection, "audit_log"):
        last_activity = connection.execute(
            "SELECT MAX(created_at) FROM audit_log"
        ).fetchone()[0]

    return {
        "donors": _count(connection, "donors"),
        "donations": _count(connection, "donations"),
        "receipts": _count(connection, "receipts"),
        "users": _count(connection, "users"),
        "administrators": administrators,
        "last_activity_raw": last_activity,
        "last_activity": to_local_time(last_activity) if last_activity else None,
    }


def describe(summary):
    """One-line description of what a database holds."""

    def plural(count, word):
        return f"{count:,} {word}{'' if count == 1 else 's'}"

    return ", ".join((
        plural(summary["donors"], "donor"),
        plural(summary["donations"], "donation"),
        plural(summary["receipts"], "receipt"),
        plural(summary["users"], "user account"),
    ))


def inspect_database(path, key, require_admin=True):
    """Open a database file read-only and summarize it.

    Raises BackupKeyError if the key does not open it, BackupError if it is
    not a usable Central Donor database.
    """
    path = Path(path)

    if not path.is_file():
        raise BackupError(f"The file {path.name} could not be found.")

    if path.stat().st_size == 0:
        raise BackupError("That file is empty.")

    with open(path, "rb") as handle:
        if handle.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER:
            raise BackupError(
                "That is an unencrypted database file, not a Central Donor "
                "backup."
            )

    try:
        connection = connect_to(path, key, read_only=True)
    except DatabaseError:
        raise BackupKeyError(
            "This file cannot be opened with this program's encryption "
            "key. It was probably made on another computer, or it is "
            "damaged or not a Central Donor backup."
        ) from None
    except OSError as exc:
        raise BackupError(f"The file could not be read: {exc}") from exc

    try:
        return _summarize(connection, require_admin)
    except DatabaseError as exc:
        raise BackupError(f"The file could not be read: {exc}") from exc
    finally:
        connection.close()


def _copy_database(key, target_path):
    """Write a consistent copy of the live database to target_path."""
    source = get_connection()
    target = connect_to(target_path, key)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


# ---------------------------------------------------------------------------
# Creating a backup
# ---------------------------------------------------------------------------

def create_backup(current_user, destination):
    """Save a backup of the database to `destination`.

    Returns a dict describing it: path, size and the database summary.
    """
    _require_admin(current_user)

    destination = Path(destination)

    if destination.resolve() == DB_PATH.resolve():
        raise BackupError(
            "Choose a different file: a backup cannot replace the live "
            "database."
        )

    if destination.suffix.lower() != BACKUP_EXTENSION:
        destination = destination.with_name(destination.name + BACKUP_EXTENSION)

    if not destination.parent.is_dir():
        raise BackupError(f"The folder {destination.parent} does not exist.")

    key = get_database_key()
    partial = destination.with_name(destination.name + ".partial")

    try:
        if partial.exists():
            partial.unlink()

        _copy_database(key, partial)
        summary = inspect_database(partial, key, require_admin=False)

        os.replace(partial, destination)

    except OSError as exc:
        raise BackupError(
            f"The backup could not be saved to {destination.parent}: "
            f"{exc.strerror or exc}. Check that the drive is connected and "
            "has free space."
        ) from exc
    except DatabaseError as exc:
        raise BackupError(f"The backup could not be created: {exc}") from exc
    finally:
        try:
            if partial.exists():
                partial.unlink()
        except OSError:
            pass

    size = destination.stat().st_size

    with database_session() as connection:
        log_event(
            connection, current_user, "database_backup_created", "backup",
            None,
            f"Created backup '{destination.name}' "
            f"({describe(summary)}; {size / 1_048_576:.1f} MB).",
        )

    return {"path": destination, "size": size, "summary": summary}


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def get_backup_status(current_user):
    """When the last backup was made, and where safety copies are kept."""
    _require_admin(current_user)

    with database_session() as connection:
        ensure_audit_table(connection)
        row = connection.execute(
            """
            SELECT created_at, username FROM audit_log
            WHERE action = 'database_backup_created'
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()

    status = {
        "last_backup": None,
        "last_backup_by": None,
        "days_ago": None,
        "stale": True,
        "safety_folder": str(SAFETY_DIR),
    }

    if row:
        moment = datetime.strptime(
            row["created_at"], "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=timezone.utc)
        days = (datetime.now(timezone.utc) - moment).days
        status.update({
            "last_backup": to_local_time(row["created_at"]),
            "last_backup_by": row["username"],
            "days_ago": days,
            "stale": days > STALE_AFTER_DAYS,
        })

    return status


# ---------------------------------------------------------------------------
# Restoring
# ---------------------------------------------------------------------------

def _current_key():
    try:
        return get_database_key()
    except RuntimeError:
        return None


def inspect_backup(current_user, path, key=None):
    """Check a backup before restoring it.

    key is a recovery key typed by the user, for a backup made with a
    different key (for example on another computer). Returns
    {"backup": summary, "current": summary or None}.
    """
    _require_admin(current_user)

    current_key = _current_key()
    use_key = _normalise_key(key) if key else current_key

    if use_key is None:
        raise BackupKeyError(
            "This computer has no encryption key for the database. "
            "Enter the recovery key."
        )

    backup = inspect_database(path, use_key, require_admin=True)

    current = None
    if current_key and DB_PATH.exists():
        try:
            current = inspect_database(DB_PATH, current_key, require_admin=False)
        except BackupError:
            current = None

    return {"backup": backup, "current": current}


def _remove_sidecar_files():
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            Path(str(DB_PATH) + suffix).unlink()
        except OSError:
            pass


def _make_safety_copy(current_key):
    """Copy the current database aside before it is replaced."""
    if not DB_PATH.exists():
        return None

    SAFETY_DIR.mkdir(parents=True, exist_ok=True)
    target = SAFETY_DIR / (
        f"{SAFETY_PREFIX}{datetime.now():%Y%m%d-%H%M%S}{BACKUP_EXTENSION}"
    )

    try:
        if current_key is None:
            raise DatabaseError("no key")
        _copy_database(current_key, target)
    except Exception:
        # The current database cannot be read normally (damaged, or its key
        # is missing): keep the raw file so nothing is lost.
        if target.exists():
            target.unlink()
        shutil.copyfile(DB_PATH, target)

    return target


def _prune_safety_copies():
    if not SAFETY_DIR.is_dir():
        return

    copies = sorted(SAFETY_DIR.glob(f"{SAFETY_PREFIX}*{BACKUP_EXTENSION}"))
    for old in copies[:-SAFETY_COPIES_KEPT]:
        try:
            old.unlink()
        except OSError:
            pass


def _replace_database(partial):
    """Swap the new database file in. Windows can briefly hold the old file
    (antivirus, search indexer), so retry a few times."""
    _remove_sidecar_files()

    for attempt in range(6):
        try:
            os.replace(partial, DB_PATH)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.5)


def restore_backup(current_user, path, key=None):
    """Replace the database with the contents of a backup.

    Everyone must sign in again afterwards. Returns a dict with the
    safety-copy path and the summary of what was restored.
    """
    _require_admin(current_user)

    path = Path(path)
    current_key = _current_key()
    use_key = _normalise_key(key) if key else current_key

    if use_key is None:
        raise BackupKeyError(
            "This computer has no encryption key for the database. "
            "Enter the recovery key."
        )

    # 1. Check the backup before touching anything.
    summary = inspect_database(path, use_key, require_admin=True)

    # 2. Work on a copy next to the live database, and check that too.
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    partial = DATA_DIR / "restore.partial"

    try:
        shutil.copyfile(path, partial)
        inspect_database(partial, use_key, require_admin=True)

        # 3. Keep the current database, just in case.
        safety = _make_safety_copy(current_key)

        # 4. Switch to the backup's key if it differs, then the file.
        key_changed = use_key != current_key
        if key_changed:
            restore_database_key(use_key)

        try:
            _replace_database(partial)
        except OSError as exc:
            if key_changed and current_key:
                restore_database_key(current_key)
            raise BackupError(
                "The database file is in use, so it could not be replaced. "
                "Close any other copies of the program and try again. "
                f"({exc.strerror or exc})"
            ) from exc
    except OSError as exc:
        raise BackupError(
            f"The backup could not be copied into place: "
            f"{exc.strerror or exc}."
        ) from exc
    finally:
        try:
            if partial.exists():
                partial.unlink()
        except OSError:
            pass

    # 5. The program now has a different database: re-check its tables.
    notify_database_replaced()
    initialize_database()

    with database_session() as connection:
        log_event(
            connection, current_user, "database_restored", "backup", None,
            f"Restored the database from '{path.name}' "
            f"({describe(summary)}). "
            + (f"The previous database was saved as '{safety.name}'."
               if safety else "There was no previous database to save.")
            + (" The encryption key was replaced with the recovery key "
               "that was entered." if key_changed else ""),
        )

    _prune_safety_copies()

    return {"safety_copy": safety, "summary": summary, "key_changed": key_changed}


# ---------------------------------------------------------------------------
# Recovery key
# ---------------------------------------------------------------------------

def reveal_recovery_key(current_user, password):
    """Return the database key after the administrator re-enters their
    password. Both successes and refusals are recorded."""
    _require_admin(current_user)

    allowed = False

    with database_session() as connection:
        row = connection.execute(
            "SELECT password_hash FROM users WHERE id = ? AND active = 1",
            (current_user["id"],),
        ).fetchone()

        if row is not None:
            try:
                password_hasher.verify(row["password_hash"], password)
                allowed = True
            except (VerifyMismatchError, VerificationError, ValueError):
                pass

        log_event(
            connection, current_user,
            "recovery_key_viewed" if allowed else "recovery_key_denied",
            "security", None,
            "Viewed the database recovery key." if allowed
            else "Wrong password when asking to view the recovery key.",
        )

    if not allowed:
        raise PermissionError("That password is not correct.")

    return get_database_key()