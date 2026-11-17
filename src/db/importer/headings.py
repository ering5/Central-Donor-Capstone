"""Finding the heading row of a sheet and detecting its layout."""

import re

from .constants import DIRECT_COLUMNS, FORMATS, HEADER_SCAN_ROWS
from .readers import cell_text


def normalise_heading(value):
    """Lower-case, with punctuation turned into single spaces."""
    text = re.sub(r"[^a-z0-9#]+", " ", cell_text(value).lower())
    return text.strip()


def find_header(rows):
    """Find the heading row and its layout.

    Returns (row index, {field: column}, FileFormat) or (None, {}, None).
    """

    for index, (_, cells) in enumerate(rows[:HEADER_SCAN_ROWS]):
        headings = [normalise_heading(value) for value in cells]

        for layout in FORMATS:
            columns = {}
            for column, heading in enumerate(headings):
                field_name = layout.columns.get(heading)
                if field_name and field_name not in columns:
                    columns[field_name] = column
            if all(name in columns for name in layout.required):
                return index, columns, layout

    return None, {}, None


def closest_headings(tables):
    """Recognised direct-list fields of the best-matching row in any sheet."""

    best = set()
    for _, rows in tables:
        for _, cells in rows[:HEADER_SCAN_ROWS]:
            found = {
                DIRECT_COLUMNS[normalise_heading(value)]
                for value in cells
                if normalise_heading(value) in DIRECT_COLUMNS
            }
            if len(found) > len(best):
                best = found
    return best
