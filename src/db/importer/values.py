"""Parsing dates, amounts and payment methods from spreadsheet cells."""

from datetime import date, datetime
from decimal import Decimal

from db.audit import clip
from db.donations import PAYMENT_METHODS, parse_amount_to_cents

from .constants import (
    DATE_FORMATS,
    METHOD_ALIASES,
    MIN_YEAR,
    NUMERIC_DATE,
    TIME_SUFFIX,
    UNKNOWN_METHOD_PREFIX,
)
from .readers import cell_text, is_blank


def parse_import_date(value, order=None):
    """Return (ISO date, assumed).

    order ("dmy" or "mdy") says how to read slash dates that could go
    either way, such as 03/04/2026; without it those are rejected. assumed
    is True when that choice had to be applied.
    """
    assumed = False

    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    else:
        text = TIME_SUFFIX.sub("", cell_text(value))
        if not text:
            raise ValueError("The date is missing.")

        parsed = None
        match = NUMERIC_DATE.match(text)

        if match:
            first, second, year = (int(part) for part in match.groups())

            if first > 12 and second <= 12:
                day, month = first, second
            elif second > 12 and first <= 12:
                month, day = first, second
            elif first <= 12 and second <= 12 and first == second:
                month = day = first
            elif first <= 12 and second <= 12:
                if order == "dmy":
                    day, month = first, second
                elif order == "mdy":
                    month, day = first, second
                else:
                    raise ValueError(
                        f"The date '{text}' could mean day/month or "
                        "month/day. Please write it as YYYY-MM-DD."
                    )
                assumed = True
            else:
                raise ValueError(f"The date '{text}' is not valid.")

            try:
                parsed = date(year, month, day)
            except ValueError:
                raise ValueError(f"The date '{text}' is not valid.") from None
        else:
            for pattern in DATE_FORMATS:
                try:
                    parsed = datetime.strptime(text, pattern).date()
                    break
                except ValueError:
                    continue

        if parsed is None:
            raise ValueError(
                f"The date '{clip(text, 30)}' was not recognized. "
                "Use YYYY-MM-DD."
            )

    if parsed > date.today():
        raise ValueError("The date is in the future.")

    if parsed.year < MIN_YEAR:
        raise ValueError(f"The date is before {MIN_YEAR}. Please check it.")

    return parsed.isoformat(), assumed


def infer_date_order(layout, body, columns):
    """Work out day/month order from the file's own unambiguous dates.

    Returns (order, inferred). When nothing in the file settles it, the
    layout's usual order is returned with inferred=False.
    """
    if not layout.infer_date_order:
        return None, False

    column = columns["date"]
    day_first = month_first = False

    for _, cells in body:
        if column >= len(cells) or isinstance(cells[column], (datetime, date)):
            continue
        match = NUMERIC_DATE.match(
            TIME_SUFFIX.sub("", cell_text(cells[column]))
        )
        if match:
            first, second = int(match.group(1)), int(match.group(2))
            if first > 12 and second <= 12:
                day_first = True
            elif second > 12 and first <= 12:
                month_first = True

    if day_first and not month_first:
        return "dmy", True
    if month_first and not day_first:
        return "mdy", True

    return layout.default_date_order, False


def amount_text(value):
    if isinstance(value, float):
        rounded = round(value, 2)
        if abs(value - rounded) > 1e-6:
            raise ValueError("The amount has more than two decimal places.")
        return f"{rounded:.2f}"
    if isinstance(value, Decimal):
        return str(value)
    return cell_text(value)


def is_zero_or_blank(value):
    if is_blank(value):
        return True
    try:
        text = amount_text(value).replace("$", "").replace(",", "")
        return Decimal(text) == 0
    except (ValueError, ArithmeticError):
        return False


def parse_import_amount(value):
    if isinstance(value, bool):
        raise ValueError("The amount is not a number.")

    if is_blank(value):
        raise ValueError("The amount is missing.")

    return parse_amount_to_cents(amount_text(value))


def parse_import_method(value):
    text = cell_text(value)

    if not text:
        raise ValueError("The payment method is missing.")

    method = METHOD_ALIASES.get(text.lower())

    if method is None:
        raise ValueError(
            f"{UNKNOWN_METHOD_PREFIX}{clip(text, 30)}' (expected: "
            f"{', '.join(PAYMENT_METHODS)})."
        )

    return method
