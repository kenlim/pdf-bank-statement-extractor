"""Render a Statement as CSV or JSON."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from .models import Statement


def to_csv(statement: Statement) -> str:
    """Render the transaction ledger as CSV (one row per transaction)."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["date", "description", "amount", "balance"])
    for t in statement.transactions:
        writer.writerow(
            [
                t.date or "",
                t.description or "",
                "" if t.amount is None else str(t.amount),
                "" if t.balance is None else str(t.balance),
            ]
        )
    return out.getvalue()


class AccountInfoError(Exception):
    """Raised when the account number needed for --account-info is missing."""


def mask_card_number(card_number: str) -> str:
    """Hide every digit except the last four and drop whitespace.

    ``"1234 5678 9012 3456"`` -> ``"xxxxxxxxxxxx3456"``. Non-digit characters
    (such as Amex's ``xxxx-xxxxxx-12345`` -> ``xxxx-xxxxxx-x2345``) are kept.
    """
    compact = "".join(card_number.split())
    positions = [i for i, ch in enumerate(compact) if ch.isdigit()]
    hidden = set(positions[:-4])
    return "".join("x" if i in hidden else ch for i, ch in enumerate(compact))


def to_account_info(statement: Statement) -> str:
    """Render bank + account as e.g. ``Monzo(12-34-56)_12345678``.

    The sort code part is omitted when the statement has none
    (``Acme_12-3456-7890123-00``). Credit card statements have no account
    number, so their ``card_number`` is used instead, masked to the last four
    digits (``Tesco_xxxxxxxxxxxx5678``). One of the two is required.
    """
    bank = statement.display_name or statement.bank
    account = statement.fields.get("account_number")
    if not account and statement.fields.get("card_number"):
        account = mask_card_number(statement.fields["card_number"])
    if not account:
        raise AccountInfoError(
            f"no account or card number found on this {bank} statement "
            f"(the extractor needs an 'account_number' or 'card_number' field)"
        )
    sort_code = statement.fields.get("sort_code")
    sort_part = f"({sort_code})" if sort_code else ""
    return f"{bank}{sort_part}_{account}"


def to_json(statement: Statement) -> str:
    """Render the full statement (fields + transactions) as pretty JSON."""
    def default(o: Any) -> Any:
        raise TypeError(f"not JSON serializable: {type(o)}")

    return json.dumps(statement.as_dict(), indent=2, default=default)
