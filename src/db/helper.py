"""db/helper.py
This module contains helper functions for database operations."""
import secrets
from pathlib import Path
import keyring

SERVICE_NAME = "CentralDonor.Database"
KEY_NAME = "encryption-key"
DB_PATH = Path(__file__).resolve().parent / "database.db"


def get_database_key():
    key = keyring.get_password(SERVICE_NAME, KEY_NAME)

    if key is not None:
        return key

    # Never silently create a new key for an existing database.
    if DB_PATH.exists():
        raise RuntimeError(
            "The database key is missing. Restore the original key "
            "through the recovery procedure."
        )

    # Generate a random 256-bit key for a new database.
    key = secrets.token_hex(32)

    keyring.set_password(SERVICE_NAME, KEY_NAME, key)

    # Confirm that the key was actually saved.
    if keyring.get_password(SERVICE_NAME, KEY_NAME) != key:
        raise RuntimeError("Could not securely store the database key.")

    return key
