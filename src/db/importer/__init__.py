"""Import donation records from Excel or CSV files.

Three layouts are recognised automatically from the heading row:

  * The charity's own list:  #  Date  Name  Address  Amount  Method
    (only Date, Name, Amount and Method are required)
  * Benevity donation/disbursement report (Causes Portal CSV)
  * CanadaHelps "Data Download" CSV

Reading a file never changes the database: parse_donation_file() builds a
preview that the user reviews, and import_rows() then saves the approved
rows in one transaction (all of them or none) with a single audit-log entry.

Donations from Benevity and CanadaHelps are recorded as already receipted:
those platforms issue the tax receipt themselves, so the program must never
issue a second one. Their transaction IDs are stored so that importing the
same report twice cannot create duplicates.

Module layout (everything the rest of the program needs is re-exported
here, so `from db.importer import ...` works as it always has):

  errors.py      ImportFileError
  constants.py   limits, file layouts, payment-method aliases
  readers.py     reading .csv / .xlsx / .xls files into plain rows
  headings.py    finding the heading row and detecting the layout
  values.py      parsing dates, amounts and payment methods
  models.py      ImportRow, ImportPreview, ImportResult
  duplicates.py  duplicate and receipt-number checks against the database
  rows.py        turning spreadsheet rows into ImportRow objects
  service.py     the public functions (parse, import, quick fix)
"""

from .errors import ImportFileError
from .models import ImportPreview, ImportResult, ImportRow
from .service import (
    confirm_unknown_method,
    import_rows,
    parse_donation_file,
)

__all__ = [
    "ImportFileError",
    "ImportPreview",
    "ImportResult",
    "ImportRow",
    "confirm_unknown_method",
    "import_rows",
    "parse_donation_file",
]
