"""Integration test: parse the synthetic Tesco Clubcard fixture vs goldens.

Exercises positional single-amount-column extraction with: leading-minus
payments/refunds, a foreign transaction with a separate fee line, the
"£1.182.62" OCR decimal-collapse, year resolution from the statement period
(Dec -> previous year), and a transaction table that runs from page 3 onto
page 4 with a repeated card header and page footers in between.
"""

from decimal import Decimal
from pathlib import Path

import pdfplumber

from statement_parser.config import detect_bank, load_extractors
from statement_parser.extract import extract, read_full_text
from statement_parser.output import to_csv, to_json
from statement_parser.reconcile import reconcile

FIXTURES = Path(__file__).parent / "fixtures"
EXTRACTORS = Path(__file__).parents[1] / "extractors"
PDF = FIXTURES / "tesco.pdf"


def _extract_statement():
    extractors = load_extractors([EXTRACTORS])
    with pdfplumber.open(PDF) as pdf:
        cfg = detect_bank(read_full_text(pdf), extractors)
        assert cfg is not None and cfg.name == "tesco"
        return extract(pdf, cfg)


def test_tesco_auto_detect_and_extract():
    stmt = _extract_statement()
    assert stmt.bank == "tesco"
    # 6 purchases/payments + the foreign purchase + its separate fee = 8 rows;
    # BALANCE FROM PREVIOUS / NEW BALANCE markers are skipped.
    assert len(stmt.transactions) == 8


def test_tesco_payment_and_refund_negative():
    stmt = _extract_statement()
    by_desc = {t.description: t.amount for t in stmt.transactions}
    assert by_desc["FASTERPAYMENT-THANKYOU"] == Decimal("-791.02")
    assert by_desc["FAKE STORE REFUND FAKETOWN GB"] == Decimal("-5.40")


def test_tesco_foreign_amount_and_fee():
    stmt = _extract_statement()
    amounts = {t.description: t.amount for t in stmt.transactions}
    # Converted sterling amount parsed despite the "£1.182.62" OCR double-dot.
    foreign = next(a for d, a in amounts.items() if d.startswith("FAKE TUITION"))
    assert foreign == Decimal("1182.62")
    # The non-sterling fee is captured as its own charge.
    fee = next(a for d, a in amounts.items() if "FOREIGNEXCHANGEFEE" in d)
    assert fee == Decimal("32.52")


def test_tesco_dates_resolved_across_year_boundary():
    stmt = _extract_statement()
    by_desc = {t.description: t.date for t in stmt.transactions}
    # Statement period "17December 2021 - 16January 2022": December -> 2021,
    # January -> 2022.
    assert by_desc["FAKE GROCER STORE FAKETOWN"] == "2021-12-15"
    assert by_desc["FASTERPAYMENT-THANKYOU"] == "2022-01-03"


def test_tesco_csv_matches_golden():
    stmt = _extract_statement()
    assert to_csv(stmt) == (FIXTURES / "tesco.golden.csv").read_text()


def test_tesco_json_matches_golden():
    stmt = _extract_statement()
    assert to_json(stmt) == (FIXTURES / "tesco.golden.json").read_text()


def test_tesco_reconciles():
    r = reconcile(_extract_statement())
    assert r is not None and r.ok


PAGE_FURNITURE = ("of 2", "Payeasily", "MasterCardnumber", "Cardholder", "17December")


def test_tesco_page_break_does_not_leak_into_descriptions():
    # The table runs from page 3 onto page 4. The last page-3 transaction must
    # not absorb the page footer or the page-4 card header (which carries the
    # card number) through desc_below.
    stmt = _extract_statement()
    by_desc = {t.description: t for t in stmt.transactions}
    assert "FAKE CLINIC FAKECITY E1" in by_desc  # last row on page 3
    for t in stmt.transactions:
        assert not any(s in (t.description or "") for s in PAGE_FURNITURE), t.description


def test_tesco_page_boundary_stops_desc_below_without_footer_skip():
    # The footer skip pattern and the page-boundary stop each block the leak
    # on their own. Drop the footer skip to prove the page-boundary stop does.
    extractors = load_extractors([EXTRACTORS])
    cfg = next(c for c in extractors if c.name == "tesco")
    footer_skip = r"^\d+ *of *\d+$"
    assert footer_skip in cfg.transactions.skip_rows_matching
    cfg.transactions.skip_rows_matching.remove(footer_skip)
    with pdfplumber.open(PDF) as pdf:
        stmt = extract(pdf, cfg)
    clinic = next(t for t in stmt.transactions if t.description.startswith("FAKE CLINIC"))
    # The page-3 footer is on the same page, so it still attaches without its
    # skip pattern; nothing from page 4 does.
    assert clinic.description == "FAKE CLINIC FAKECITY E1 1of 2"
