"""--account-info: bank + account rendered as Bank(sort-code)_account."""

from pathlib import Path

import pytest

from statement_parser.cli import main
from statement_parser.models import Statement
from statement_parser.output import AccountInfoError, to_account_info

FIXTURES = Path(__file__).parent / "fixtures"


def test_format_with_sort_code():
    stmt = Statement(
        bank="monzo",
        display_name="Monzo",
        fields={"sort_code": "12-34-56", "account_number": "12345678"},
    )
    assert to_account_info(stmt) == "Monzo(12-34-56)_12345678"


def test_format_without_sort_code():
    stmt = Statement(bank="acme-bank", fields={"account_number": "12-3456-7890123-00"})
    assert to_account_info(stmt) == "acme-bank_12-3456-7890123-00"


def test_missing_account_number_raises():
    with pytest.raises(AccountInfoError):
        to_account_info(Statement(bank="monzo", fields={"sort_code": "12-34-56"}))


@pytest.mark.parametrize(
    "fixture, expected",
    [
        ("monzo", "Monzo(12-34-56)_12345678"),
        ("chase-uk", "Chase(65-43-21)_87654321"),
        ("hsbc-advance", "HSBC(40-47-84)_11223344"),
        ("acme-bank", "Acme_12-3456-7890123-00"),
    ],
)
def test_cli_account_info(fixture, expected, capsys):
    code = main([str(FIXTURES / f"{fixture}.pdf"), "--account-info"])
    assert code == 0
    assert capsys.readouterr().out == expected + "\n"
