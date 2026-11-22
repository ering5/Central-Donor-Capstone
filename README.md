# Central Donor

Central Donor is a desktop donation management system for recording, reviewing,
importing, exporting, and reporting donor contributions. It provides role-based
accounts, an encrypted SQLCipher database, donation receipt generation, audit
logging, and encrypted backup and restore tools.

## Features

- Create and manage administrator, regular-user, and viewer accounts
- View, add, edit, and void donation records
- Import donations from CSV, XLS, and XLSX files
- Import supported Benevity and CanadaHelps exports
- Preview imports and identify duplicates or incomplete records
- Export donation records to formatted Excel workbooks
- Generate and retain donation receipt PDFs
- Record administrator and system activity in an audit log
- Back up and restore encrypted database files
- Store the database encryption key securely with Windows Credential Manager

## Requirements

- Windows 10 or later
- Python 3.10 or later
- Windows Credential Manager support
- A PDF viewer for opening generated receipts

## Installation

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install customtkinter argon2-cffi keyring Pillow pypdf reportlab openpyxl sqlcipher3 pyinstaller
```

If PowerShell blocks virtual-environment activation, run it with:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## Run the Application

From the repository root:

```powershell
python .\src\main.py
```

On the first run, the application asks you to create an administrator account.
It also displays a database recovery key. Save this key somewhere secure and
separate from the computer, such as a password manager or a locked physical
location.

## First-Time Setup

1. Start the application.
2. Create the first administrator account.
3. Save the recovery key exactly as shown.
4. Sign in with the new account.
5. Use **Administrative Tools** to add regular or viewer accounts, configure
   charity details, view activity, and manage backups.

Password rules:

- First administrator and newly created accounts require at least 12 characters.
- Password changes require at least 8 characters.

## User Roles

| Role | Record access | Imports and exports | Receipts | Administration |
|---|---|---|---|---|
| Administrator | View, add, edit, and void | Allowed | Allowed | Full |
| Regular user | View, add, and edit | Allowed | Allowed | Not allowed |
| Viewer | View only | Not allowed | Not allowed | Not allowed |

Permissions are also enforced by the database layer, not only by the interface.

## Importing Donation Data

Open **Upload Files** from the dashboard and select a CSV or Excel file.

The importer accepts:

- `.csv` files
- `.xls` files
- `.xlsx` files
- Benevity exports
- CanadaHelps exports
- Custom files using `#`, `Date`, `Name`, `Address`, `Amount`, and `Method`
  columns

The preview identifies duplicate, incomplete, ready, and skipped records before
the import is confirmed. Personal information may leave the database when an
Excel export is created, so only export it to trusted locations.

## Data and Backups

The encrypted database is stored in the per-user data directory:

```text
%LOCALAPPDATA%\CentralDonor\donor.db
```

The database key is stored in the signed-in Windows user's Credential Manager.
The key is not stored next to the database.

To use a different data directory, set `CENTRAL_DONOR_DATA` before starting the
application:

```powershell
$env:CENTRAL_DONOR_DATA = "D:\CentralDonorData"
python .\src\main.py
```

Administrators can create and restore backups from **Administrative Tools >
Backup and Restore**. Keep both the backup file and the recovery key:

- The recovery key is required to restore a backup on another Windows account
  or computer.
- Do not keep the recovery key beside the backup file.
- Test restore procedures periodically and store backups in a trusted location.

## Building a Windows Executable

The repository includes a PyInstaller specification:

```powershell
pyinstaller .\DonorManagementSystem.spec
```

The executable is written to the `dist` directory. Rebuild after source or
dependency changes. The executable keeps runtime data in
`%LOCALAPPDATA%\CentralDonor`, rather than beside the temporary application
files created by PyInstaller.

## Project Structure

```text
src/
  main.py                Application entry point
  db/                    Database, authentication, imports, exports, and backups
  tax_receipts/          Receipt settings, generation, and storage
  ui/                    Login, dashboard, record, user, and admin screens
  pyproject.toml         Package metadata
dist/
  DonorManagementSystem.exe
DonorManagementSystem.spec
LICENSE
```

## Development in VS Code

Open the repository in VS Code, activate the virtual environment, and use the
**Run Donor Management System** debug configuration. It launches
`src/main.py` from the repository workspace.

There is no automated test suite in the repository currently. Before submitting
changes, at least run the application and exercise the affected login, record,
import, export, receipt, and backup workflows.

## License

This project is licensed under the [MIT License](LICENSE).
