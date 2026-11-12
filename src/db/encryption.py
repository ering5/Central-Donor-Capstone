"""Shared SQLCipher database connection layer.

The database key is a random 256-bit value generated on first run and kept in
Windows Credential Manager (through the `keyring` package), so it is tied to
the signed-in Windows account and is never stored beside the database.

The database lives in a per-user folder (on Windows,
%LOCALAPPDATA%\\CentralDonor), never next to the program files. A packaged
.exe unpacks itself into a temporary folder that is deleted when the program
closes, so anything stored beside the code would be lost on every restart.
"""

import os
import re
import secrets
import sqlite3
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

import keyring
from keyring.errors import KeyringError
from sqlcipher3 import dbapi2 as sqlite

# Older versions kept the database in <project>/data.
LEGACY_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _default_data_dir():
    """The folder for the database and backups.

    Set the CENTRAL_DONOR_DATA environment variable to use another folder
    (for testing, or to keep the data on a different drive).
    """
    override = os.environ.get("CENTRAL_DONOR_DATA")
    if override:
        return Path(override)

    if sys.platform == "win32":
        base = Path(
            os.environ.get("LOCALAPPDATA")
            or (Path.home() / "AppData" / "Local")
        )
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(
            os.environ.get("XDG_DATA_HOME")
            or (Path.home() / ".local" / "share")
        )

    return base / "CentralDonor"


DATA_DIR = _default_data_dir()
DB_PATH = DATA_DIR / "donor.db"

# Re-exported so other modules catch the SQLCipher exception class. It is NOT
# a subclass of sqlite3.IntegrityError, so `except sqlite3.IntegrityError`
# would never catch errors raised by these connections.
# Some SQLCipher stubs do not expose these names as static attributes, so guard
# them with getattr() and fall back to the stdlib equivalents.
IntegrityError = getattr(sqlite, "IntegrityError", sqlite3.IntegrityError)
DatabaseError = getattr(sqlite, "DatabaseError", sqlite3.DatabaseError)

KEYRING_SERVICE = "CentralDonor"
KEYRING_ACCOUNT = "database-key"

# 32 random bytes written as 64 hex characters.
_KEY_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


def _validate_key(key):
    if not isinstance(key, str) or not _KEY_PATTERN.fullmatch(key):
        raise ValueError(
            "Database key must be 64 hexadecimal characters."
        )
    return key.lower()


def get_database_key():
    """Return the key from Credential Manager, creating it on first run.

    A new key is only created when no database file exists yet. If the
    database exists but the key is missing (new PC, new Windows account),
    generating a fresh key would never open it, so we stop with a clear
    message and the key must be restored from the recovery copy.
    """
    try:
        key = keyring.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT)

        if key:
            return _validate_key(key)

        if DB_PATH.exists():
            raise RuntimeError(
                "The database exists but its encryption key was not found "
                "on this computer or Windows account. Restore the key from "
                "your recovery copy."
            )

        key = secrets.token_hex(32)
        keyring.set_password(KEYRING_SERVICE, KEYRING_ACCOUNT, key)
        return key

    except KeyringError as exc:
        raise RuntimeError(
            "Could not access Windows Credential Manager."
        ) from exc


def export_recovery_key():
    """Return the key so an administrator can store a recovery copy.

    Call this on first run (when the database file does not exist yet) and
    show it once, e.g. in a "Save your recovery key" dialog.
    """
    return get_database_key()


def restore_database_key(key):
    """Store a recovery key on a new computer or Windows account."""
    key = _validate_key(key.strip())
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_ACCOUNT, key)
    except KeyringError as exc:
        raise RuntimeError(
            "Could not access Windows Credential Manager."
        ) from exc


def connect_to(path, key, read_only=False):
    """Open the encrypted database file at `path` with `key`.

    Raises DatabaseError if the key does not open it. With read_only=True
    the file can neither be changed nor created.
    """
    key = _validate_key(key)

    if read_only:
        connection = getattr(sqlite, "connect")(
            Path(path).resolve().as_uri() + "?mode=ro", uri=True
        )
    else:
        connection = getattr(sqlite, "connect")(str(path))

    try:
        # Raw-key form: SQLCipher uses these 32 bytes directly instead of
        # stretching a passphrase. The key is validated hex, so it is safe
        # to place in the statement.
        connection.execute(f"PRAGMA key = \"x'{key}'\"")

        # Force SQLCipher to verify that the key opens the database.
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()

        connection.row_factory = getattr(sqlite, "Row", sqlite3.Row)
        if not read_only:
            connection.execute("PRAGMA foreign_keys = ON")

        return connection

    except Exception:
        connection.close()
        raise


_legacy_checked = False


def prepare_data_dir():
    """Create the data folder, and once copy a database left in the old
    location (<project>/data) into it so existing data is not stranded."""
    global _legacy_checked

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if _legacy_checked:
        return
    _legacy_checked = True

    legacy = LEGACY_DATA_DIR / "donor.db"
    if (
        not getattr(sys, "frozen", False)
        and legacy.is_file()
        and not DB_PATH.exists()
        and legacy.resolve() != DB_PATH.resolve()
    ):
        try:
            shutil.copy2(legacy, DB_PATH)
        except OSError:
            pass  # the program then starts with an empty database


def get_connection():
    prepare_data_dir()

    return connect_to(DB_PATH, get_database_key())


# Modules that remember "my tables exist" register a reset here, so that
# restoring a backup (which can be older, with fewer tables or columns) makes
# them check the database again.
_reset_callbacks = []


def register_database_reset(callback):
    _reset_callbacks.append(callback)


def notify_database_replaced():
    for callback in list(_reset_callbacks):
        callback()


@contextmanager
def database_session():
    """Open a connection for one unit of work.

    Commits if the block finishes, rolls everything back if it raises, and
    always closes the connection (a plain `with connection:` does not close
    it). Changes and their audit-log entries made inside one session are
    saved together or not at all.
    """
    connection = get_connection()
    try:
        with connection:
            yield connection
    finally:
        connection.close()