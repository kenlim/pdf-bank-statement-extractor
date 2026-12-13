"""Generate a synthetic Monzo-style statement PDF for testing.

Mimics the Monzo layout: a single signed Amount column plus a running Balance,
DD/MM/YYYY dates, and the summary/metadata block. Entirely fake data. Exercises
the "positional" extraction mode with negative amounts (debits), and the
older (2019) wrapped-description layout where the amount row sits in the
vertical middle of its description lines (desc_attach: nearest).

Run: python -m statement_parser.synth_monzo out.pdf
"""

from __future__ import annotations

import sys
from decimal import Decimal

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

# Rows are listed newest-first (as Monzo does). Each: (date, description, amount).
# amount negative = debit. Balance is computed newest-first from CLOSING down.
# A description given as a tuple of lines wraps, centred on the amount row as
# in 2019 Monzo statements:
#   2 lines: one line above the amount row and one below; the amount row
#            itself carries no description text.
#   3 lines: one above, one on the amount row, one below.
CLOSING = Decimal("200.00")
ROWS_NEWEST_FIRST = [
    ("15/02/2099", "Coffee Shop", Decimal("-4.50")),
    ("12/02/2099", "Jane Doe (P2P Payment)", Decimal("50.00")),
    ("10/02/2099", "TFL Travel", Decimal("-12.80")),
    ("05/02/2099", "Salary ACME", Decimal("100.00")),
    ("03/02/2099", ("Fake Card Repayment (Faster", "Payments)"), Decimal("-25.00")),
    ("01/02/2099", ("FAKE MARKETPLACE", "1 FAKE PLACE, FAKETOWN", "FAKE.CO.UK GBR"), Decimal("-19.49")),
]

WRAP_LINE_STEP = 7  # points between wrapped description lines (2019 layout)
ROW_GAP = 14  # points between one transaction block and the next


def _wrap_layout(desc) -> tuple[list[tuple[int, str]], str, int]:
    """Return (offset, text) lines drawn off the amount row, the text drawn ON
    the amount row, and how far the block extends above/below that row."""
    if isinstance(desc, str):
        return [], desc, 0
    if len(desc) == 2:
        return [(-WRAP_LINE_STEP, desc[0]), (WRAP_LINE_STEP, desc[1])], "", WRAP_LINE_STEP
    if len(desc) == 3:
        step = 2 * WRAP_LINE_STEP
        return [(-step, desc[0]), (step, desc[2])], desc[1], step
    raise ValueError(f"unsupported wrapped description: {desc!r}")


def description_text(desc) -> str:
    """The description as the parser should read it: lines joined by spaces."""
    return desc if isinstance(desc, str) else " ".join(desc)


def _rows_with_balance():
    """Attach the running balance shown on each row (newest-first)."""
    out = []
    bal = CLOSING
    for date, desc, amt in ROWS_NEWEST_FIRST:
        out.append((date, desc, amt, bal))
        bal -= amt  # walking backwards in time
    return out


def generate(path: str) -> None:
    c = canvas.Canvas(path, pagesize=A4)
    width, height = A4
    pound = "\u00a3"

    c.setFont("Helvetica", 10)
    y = height - 60
    c.drawString(40, y, "Personal Account statement")
    y -= 14
    c.drawString(40, y, "01/02/2099 - 28/02/2099")
    y -= 14
    c.drawString(40, y, f"Jane Smith {pound}{CLOSING:,.2f}")
    y -= 12
    c.drawString(40, y, "Personal Account balance")
    y -= 16
    # Monzo detection + metadata strings.
    c.drawString(40, y, "Sort code: 12-34-56")
    y -= 12
    c.drawString(40, y, "Account number: 12345678")
    y -= 12
    c.drawString(40, y, "BIC: MONZGB2L")
    y -= 12
    c.drawString(40, y, "Monzo Bank Limited is a company registered in England.")
    y -= 20

    # Table header.
    c.setFont("Helvetica-Bold", 9)
    c.drawString(70, y, "Date")
    c.drawString(153, y, "Description")
    c.drawRightString(441, y, "Amount (GBP)")
    c.drawRightString(524, y, "Balance")
    y -= 16

    c.setFont("Helvetica", 9)
    prev_extent = 0
    first = True
    for date, desc, amt, bal in _rows_with_balance():
        off_lines, on_row, extent = _wrap_layout(desc)
        if not first:
            # Leave ROW_GAP between the previous block's last line and this
            # block's first line. Single-line rows stay 14pt apart as before.
            y -= prev_extent + ROW_GAP + extent
        first = False
        # PDF y grows upward, so a line "above" the row has a larger y.
        for offset, text in off_lines:
            c.drawString(153, y - offset, text)
        c.drawString(70, y, date)
        if on_row:
            c.drawString(153, y, on_row)
        c.drawRightString(441, y, f"{amt:,.2f}")
        c.drawRightString(524, y, f"{bal:,.2f}")
        prev_extent = extent

    c.showPage()
    c.save()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print("usage: python -m statement_parser.synth_monzo OUT.pdf", file=sys.stderr)
        return 1
    generate(argv[0])
    print(f"wrote {argv[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
