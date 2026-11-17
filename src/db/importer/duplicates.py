"""Duplicate and receipt-number checks against the database and the file.

This module works on any object with the ImportRow attributes and does not
import models.py, so models.py can use it without a circular import.
"""


def load_existing(connection):
    """Existing donors and donations, for duplicate detection."""

    donors_by_key = {}
    addresses_by_name = {}

    for donor in connection.execute(
        "SELECT id, name, address FROM donors ORDER BY id"
    ).fetchall():
        name = " ".join(donor["name"].split())
        address = " ".join(donor["address"].split())
        key = (name.lower(), address.lower())
        donors_by_key.setdefault(key, []).append(donor["id"])
        addresses_by_name.setdefault(name.lower(), set()).add(address.lower())

    donations = set()
    external_keys = set()
    receipts = {}

    for row in connection.execute(
        "SELECT donor_id, donation_date, amount_cents, method, source, "
        "external_id, receipt_ref FROM donations"
    ).fetchall():
        details = (
            row["donor_id"], row["donation_date"], row["amount_cents"],
            row["method"],
        )
        donations.add(details)
        if row["external_id"]:
            external_keys.add((row["source"], row["external_id"]))
        if row["source"] == "direct" and row["receipt_ref"]:
            receipts.setdefault(
                (row["source"], row["receipt_ref"]), set()
            ).add(details)

    return donors_by_key, addresses_by_name, donations, external_keys, receipts


def flag_duplicates_and_donors(rows, existing):
    donors_by_key, addresses_by_name, donations, external_keys, receipts = (
        existing
    )
    addresses_by_name = {k: set(v) for k, v in addresses_by_name.items()}
    first_seen = {}
    first_seen_external = {}
    first_seen_receipt = {}

    for row in rows:
        if row.status in ("error", "skipped"):
            continue

        key = row.donor_key
        external_key = row.external_key

        if external_key:
            # Platform transactions are matched by their transaction ID.
            if external_key in external_keys:
                row.skip_note = (
                    f"Already imported (transaction {row.external_id})."
                )
            elif external_key in first_seen_external:
                row.skip_note = (
                    f"Same transaction ID as "
                    f"{first_seen_external[external_key]} in this file."
                )
            else:
                first_seen_external[external_key] = row.location
        else:
            receipt_key = row.receipt_key

            if receipt_key:
                # Receipt numbers must never be used twice.
                owners = receipts.get(receipt_key)
                if owners is not None:
                    if any(
                        (donor_id, row.donation_date, row.amount_cents,
                         row.method) in owners
                        for donor_id in donors_by_key.get(key, ())
                    ):
                        row.skip_note = (
                            f"Already imported (receipt {row.receipt_ref})."
                        )
                    else:
                        row.errors.append(
                            f"Receipt number {row.receipt_ref} is already "
                            "used by a different donation."
                        )
                elif receipt_key in first_seen_receipt:
                    earlier_row, earlier_signature = (
                        first_seen_receipt[receipt_key]
                    )
                    if earlier_signature == row.signature:
                        row.skip_note = (
                            f"Same receipt number and details as "
                            f"{earlier_row} in this file."
                        )
                    else:
                        row.errors.append(
                            f"Receipt number {row.receipt_ref} is also "
                            f"used by {earlier_row} in this file."
                        )
                else:
                    first_seen_receipt[receipt_key] = (
                        row.location, row.signature
                    )

                if row.status in ("error", "skipped"):
                    continue

            for donor_id in donors_by_key.get(key, ()):
                if (donor_id, row.donation_date, row.amount_cents,
                        row.method) in donations:
                    row.duplicate_note = "Already in the database."
                    break

            if not row.duplicate_note:
                earlier = first_seen.get(row.signature)
                if earlier:
                    row.duplicate_note = f"Same as {earlier} in this file."
                else:
                    first_seen[row.signature] = row.location

        if row.status == "skipped":
            continue

        # Same name as a known donor but a different address
        known = addresses_by_name.setdefault(key[0], set())
        if known and key[1] not in known and row.name != "Anonymous":
            warning = (
                "A donor with this name but a different address already "
                "exists; a separate donor record will be created."
            )
            if warning not in row.warnings:
                row.warnings.append(warning)
        known.add(key[1])
