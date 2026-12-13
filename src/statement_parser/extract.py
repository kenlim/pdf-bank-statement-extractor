"""The extraction engine: turn a PDF + extractor config into a Statement."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional

import pdfplumber

from .models import (
    ExtractorConfig,
    FieldConfig,
    Region,
    Statement,
    Transaction,
    TransactionConfig,
)
from .normalize import (
    normalize_amount,
    normalize_date,
    resolve_period_end,
    resolve_year_for_month_day,
)


class ExtractionError(Exception):
    """Raised when extraction fails after a bank has been matched."""


def read_full_text(pdf: pdfplumber.PDF) -> str:
    """Concatenated text of every page, used for bank auto-detection."""
    return "\n".join(page.extract_text() or "" for page in pdf.pages)


def _pages_for(pdf: pdfplumber.PDF, page: Optional[int]) -> list[Any]:
    if page is None:
        return list(pdf.pages)
    if page < 1 or page > len(pdf.pages):
        return []
    return [pdf.pages[page - 1]]


def _pages_for_region(pdf: pdfplumber.PDF, region: Region) -> list[Any]:
    nums = region.page_numbers(len(pdf.pages))
    if nums is None:
        return list(pdf.pages)
    return [pdf.pages[n - 1] for n in nums]


def _region_of(page: Any, region: Region) -> Any:
    if region.bbox is None:
        return page
    return page.crop(region.bbox)


def _extract_fields(pdf: pdfplumber.PDF, fields: list[FieldConfig], norm) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for fc in fields:
        value = _extract_one_field(pdf, fc)
        if value is None:
            result[fc.name] = None
            continue
        if fc.kind == "amount":
            result[fc.name] = normalize_amount(value, norm)
        elif fc.kind == "date":
            result[fc.name] = normalize_date(value, norm)
        else:
            result[fc.name] = value
    return result


def _extract_one_field(pdf: pdfplumber.PDF, fc: FieldConfig) -> Optional[str]:
    pattern = re.compile(fc.pattern, re.IGNORECASE | re.MULTILINE)
    for page in _pages_for(pdf, fc.page):
        target = page.crop(fc.bbox) if fc.bbox else page
        text = target.extract_text() or ""
        m = pattern.search(text)
        if m:
            # Use first capture group if present, else the whole match.
            return (m.group(1) if m.groups() else m.group(0)).strip()
    return None


def _is_header_row(row: list[Optional[str]], tcfg: TransactionConfig) -> bool:
    if not tcfg.header_labels:
        return False
    cells = {(c or "").strip().lower() for c in row}
    labels = {lbl.strip().lower() for lbl in tcfg.header_labels}
    # Treat as header if the row's cells are a subset of known header labels
    # (and it contains at least one).
    non_empty = {c for c in cells if c}
    if not non_empty:
        return False
    return non_empty.issubset(labels)


def _extract_transactions(pdf: pdfplumber.PDF, cfg: ExtractorConfig) -> list[Transaction]:
    if cfg.transactions.mode == "lines":
        return _extract_transactions_lines(pdf, cfg)
    if cfg.transactions.mode == "positional":
        return _extract_transactions_positional(pdf, cfg)
    return _extract_transactions_table(pdf, cfg)


def _row_to_transaction(raw: dict[str, str], norm) -> Transaction:
    return Transaction(
        date=normalize_date(raw.get("date"), norm) if "date" in raw else None,
        description=(raw.get("description") or "").strip() or None,
        amount=normalize_amount(raw.get("amount"), norm) if "amount" in raw else None,
        balance=normalize_amount(raw.get("balance"), norm) if "balance" in raw else None,
        raw=raw,
    )


def _extract_transactions_lines(pdf: pdfplumber.PDF, cfg: ExtractorConfig) -> list[Transaction]:
    tcfg = cfg.transactions
    norm = cfg.normalization
    pattern = re.compile(tcfg.row_pattern)  # type: ignore[arg-type]

    transactions: list[Transaction] = []
    for page in _pages_for_region(pdf, tcfg.region):
        region = _region_of(page, tcfg.region)
        text = region.extract_text() or ""
        for line in text.split("\n"):
            m = pattern.match(line.strip())
            if not m:
                continue
            raw = {k: (v or "") for k, v in m.groupdict().items()}
            transactions.append(_row_to_transaction(raw, norm))
    return transactions


def _group_words_into_rows(words: list[dict], y_tol: float) -> list[list[dict]]:
    """Group words into visual rows by vertical proximity (`top`)."""
    rows: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if rows and abs(w["top"] - rows[-1][0]["top"]) <= y_tol:
            rows[-1].append(w)
        else:
            rows.append([w])
    for r in rows:
        r.sort(key=lambda w: w["x0"])
    return rows


def _nearest_amount_owners(rows: list[Any], amount_indices: list[int]) -> dict[int, int]:
    """For `desc_attach: nearest`: map each description-only row index to the
    index of the amount row it belongs to.

    A row goes to the vertically closer of the nearest amount row above and
    below it. Only amount rows on the same page count, and a skip row between
    the description row and an amount row blocks that candidate. A tie goes to
    the amount row below (the usual wrap-above layout). Rows with no candidate
    are left unassigned and dropped.
    """
    amount_set = set(amount_indices)
    owners: dict[int, int] = {}
    for j, r in enumerate(rows):
        if j in amount_set or r.skip or not r.desc:
            continue
        up = down = None
        for k in range(j - 1, -1, -1):
            if rows[k].skip or rows[k].page_no != r.page_no:
                break
            if k in amount_set:
                up = k
                break
        for k in range(j + 1, len(rows)):
            if rows[k].skip or rows[k].page_no != r.page_no:
                break
            if k in amount_set:
                down = k
                break
        if up is None and down is None:
            continue
        if up is None:
            owners[j] = down  # type: ignore[assignment]
        elif down is None:
            owners[j] = up
        else:
            gap_up = r.top - rows[up].top
            gap_down = rows[down].top - r.top
            owners[j] = up if gap_up < gap_down else down
    return owners


def _extract_transactions_positional(pdf: pdfplumber.PDF, cfg: ExtractorConfig) -> list[Transaction]:
    """Classify words by x-position into columns, accumulating multi-line
    descriptions, and emit a transaction per amount row.

    Supports two column layouts, selected by which columns `column_bounds`
    defines:
      - two-column debit/credit: 'paid_out' + 'paid_in' columns. Signed
        amount = paid_in - paid_out.
      - single signed-amount column: an 'amount' column.
    A 'balance' column is optional in both. A number matching no amount-style
    column is ignored.

    An "amount row" is a visual row that carries a transaction amount. Because
    descriptions can wrap onto rows *above and below* the amount row, each
    amount row claims the description-column fragments from the surrounding
    non-amount rows (up to the neighbouring amount rows).
    """
    tcfg = cfg.transactions
    norm = cfg.normalization
    amt_re = re.compile(tcfg.amount_pattern)
    date_re = re.compile(tcfg.date_pattern)  # type: ignore[arg-type]
    skip_res = [re.compile(p) for p in tcfg.skip_rows_matching]
    bounds = tcfg.column_bounds
    single_col = "amount" in bounds
    date_col = bounds.get("date")
    desc_col = bounds.get("description")

    def classify_amount(text: str, x1: float):
        """Return (paid_out, paid_in, amount, balance) with one slot filled,
        or None if the number falls in no amount-style column (ignored, e.g.
        an Amex "Foreign Spend" sub-amount left of the amount column)."""
        if single_col:
            if bounds["amount"].matches_right_edge(x1):
                return (None, None, text, None)
            if "balance" in bounds and bounds["balance"].matches_right_edge(x1):
                return (None, None, None, text)
            return None
        if bounds["paid_out"].matches_right_edge(x1):
            return (text, None, None, None)
        if bounds["paid_in"].matches_right_edge(x1):
            return (None, text, None, None)
        if "balance" in bounds and bounds["balance"].matches_right_edge(x1):
            return (None, None, None, text)
        return None

    # First pass: parse every visual row into a structured record.
    @dataclass
    class _Row:
        date: Optional[str]
        desc: str
        paid_out: Optional[str]
        paid_in: Optional[str]
        amount: Optional[str]
        balance: Optional[str]
        credit: bool
        skip: bool
        page_no: int  # index of the page within the region, for same-page checks
        top: float  # vertical position of the row's top edge on its page

        @property
        def has_amount(self) -> bool:
            return any(v is not None for v in (self.paid_out, self.paid_in, self.amount))

    parsed: list[_Row] = []
    credit_markers = [m.upper() for m in tcfg.credit_markers]
    for page_no, page in enumerate(_pages_for_region(pdf, tcfg.region)):
        region = _region_of(page, tcfg.region)
        words = region.extract_words()
        for row in _group_words_into_rows(words, tcfg.row_y_tolerance):
            date_tokens: list[str] = []
            desc_tokens: list[str] = []
            paid_out = paid_in = amount = balance = None
            credit = False
            for w in row:
                text = w["text"]
                x0, x1 = w["x0"], w["x1"]
                if credit_markers and text.upper() in credit_markers:
                    credit = True
                    continue
                if amt_re.match(text):
                    classified = classify_amount(text, x1)
                    if classified is None:
                        continue  # ignored number (outside the amount band)
                    po, pi, am, ba = classified
                    paid_out = paid_out or po
                    paid_in = paid_in or pi
                    amount = amount or am
                    balance = balance or ba
                elif date_col is not None and date_col.matches_left_edge(x0):
                    date_tokens.append(text)
                elif desc_col is None or desc_col.matches_left_edge(x0):
                    desc_tokens.append(text)

            date_val: Optional[str] = None
            if date_tokens:
                maybe_date = " ".join(date_tokens)
                if date_re.match(maybe_date):
                    date_val = maybe_date
                else:
                    desc_tokens = date_tokens + desc_tokens

            row_text = " ".join(w["text"] for w in row)
            skip = any(r.search(row_text) for r in skip_res)
            parsed.append(
                _Row(
                    date=date_val,
                    desc=" ".join(desc_tokens).strip(),
                    paid_out=paid_out,
                    paid_in=paid_in,
                    amount=amount,
                    balance=balance,
                    credit=credit,
                    skip=skip,
                    page_no=page_no,
                    top=min(w["top"] for w in row),
                )
            )

    # Propagate standalone credit-marker rows (e.g. a lone "CR" sitting just
    # below its amount, outside row_y_tolerance) onto the nearest preceding
    # amount row. Such a row carries the credit flag but no amount of its own
    # (it may carry a wrapped description fragment that groups onto the same
    # visual line as the marker).
    if credit_markers:
        for i, r in enumerate(parsed):
            if r.credit and not r.has_amount:
                for j in range(i - 1, -1, -1):
                    if parsed[j].has_amount:
                        parsed[j].credit = True
                        break
                    if parsed[j].skip or parsed[j].date:
                        break  # don't reach past a skip/date boundary

    # Second pass: build transactions. Each amount row takes its OWN
    # description-column text, plus description fragments from immediately
    # adjacent non-amount rows (bounded by a tight vertical gap), without
    # sweeping in distant header/footer rows.
    amount_indices = [i for i, r in enumerate(parsed) if r.has_amount and not r.skip]
    amount_set = set(amount_indices)
    transactions: list[Transaction] = []
    current_date: Optional[str] = None
    # Rows already attached to a transaction as a below-the-amount (desc_below)
    # continuation, so the next amount row's above-scan doesn't claim them too.
    consumed_below: set[int] = set()
    nearest = tcfg.desc_attach == "nearest"
    owner = _nearest_amount_owners(parsed, amount_indices) if nearest else {}

    for pos, idx in enumerate(amount_indices):
        row = parsed[idx]
        prev_amt = amount_indices[pos - 1] if pos > 0 else -1
        next_amt = amount_indices[pos + 1] if pos + 1 < len(amount_indices) else len(parsed)

        # Description rows between the previous amount row and this one belong
        # to THIS transaction (descriptions wrap onto the lines above the
        # amount). Skip rows (boilerplate/headers) act as barriers. A small
        # tail of description below the amount row is also attached, up to the
        # next skip-row barrier or the next amount row. Rows already consumed
        # as a previous transaction's below-continuation are not reclaimed.
        desc_parts: list[str] = []
        for j in range(prev_amt + 1, idx):
            if j in consumed_below:
                continue
            if parsed[j].page_no != row.page_no:
                # Rows on an earlier page (its footer, the next page's header
                # before this row's page starts) never belong to this row.
                if parsed[j].date:
                    current_date = parsed[j].date
                continue
            if parsed[j].skip:
                desc_parts = []  # barrier: drop anything above the boilerplate
                continue
            if parsed[j].desc:
                desc_parts.append(parsed[j].desc)
            if parsed[j].date:
                current_date = parsed[j].date
        if row.date:
            current_date = row.date
        if nearest:
            # Rebuild the description from the rows this amount row owns,
            # above and below it, in reading order.
            above = [parsed[j].desc for j in range(prev_amt + 1, idx) if owner.get(j) == idx]
            below = [parsed[j].desc for j in range(idx + 1, next_amt) if owner.get(j) == idx]
            desc_parts = above + ([row.desc] if row.desc else []) + below
        elif row.desc:
            desc_parts.append(row.desc)
        for j in range(idx + 1, next_amt):
            if not tcfg.desc_below:
                break  # below-row attachment disabled for this extractor
            if parsed[j].page_no != row.page_no:
                break  # a description never wraps across a page break
            if parsed[j].skip:
                break  # barrier: footer/boilerplate starts here
            # Stop attaching below-rows once we hit one that carries a date
            # (that belongs to the next transaction group).
            if parsed[j].date:
                break
            if parsed[j].desc:
                desc_parts.append(parsed[j].desc)
                consumed_below.add(j)

        if row.skip:
            continue

        if single_col:
            signed = normalize_amount(row.amount, norm) if row.amount else None
            if signed is not None and row.credit:
                signed = -signed
        else:
            out_val = normalize_amount(row.paid_out, norm) if row.paid_out else None
            in_val = normalize_amount(row.paid_in, norm) if row.paid_in else None
            signed = (in_val or 0) - (out_val or 0)

        transactions.append(
            Transaction(
                date=normalize_date(current_date, norm) if current_date else None,
                description=" ".join(desc_parts).strip() or None,
                amount=signed,
                balance=normalize_amount(row.balance, norm) if row.balance else None,
                raw={
                    "date": current_date or "",
                    "description": " ".join(desc_parts).strip(),
                    "paid_out": row.paid_out or "",
                    "paid_in": row.paid_in or "",
                    "amount": row.amount or "",
                    "balance": row.balance or "",
                },
            )
        )

    return transactions


def _extract_transactions_table(pdf: pdfplumber.PDF, cfg: ExtractorConfig) -> list[Transaction]:
    tcfg = cfg.transactions
    norm = cfg.normalization
    rows: list[list[Optional[str]]] = []

    for page in _pages_for_region(pdf, tcfg.region):
        region = _region_of(page, tcfg.region)
        tables = region.extract_tables(tcfg.table_settings or None)
        for table in tables:
            page_rows = table[tcfg.header_rows :] if tcfg.header_rows else table
            for row in page_rows:
                if _is_header_row(row, tcfg):
                    continue
                if all((c or "").strip() == "" for c in row):
                    continue
                rows.append(row)

    transactions: list[Transaction] = []
    for row in rows:
        raw: dict[str, str] = {}
        for field_name, col_idx in tcfg.columns.items():
            raw[field_name] = (row[col_idx] if 0 <= col_idx < len(row) else "") or ""
        transactions.append(_row_to_transaction(raw, norm))
    return transactions


def _resolve_transaction_years(
    transactions: list[Transaction], fields: dict[str, Any], cfg: ExtractorConfig
) -> None:
    """Rewrite bare month-day transaction dates to full ISO dates using the
    statement period, when the extractor configures `year_from_period`.
    Mutates transactions in place."""
    spec = cfg.transactions.year_from_period
    if not spec:
        return
    period_field = spec.get("period_field")
    end_pattern = spec.get("period_end_pattern")
    input_formats = spec.get("date_formats") or []
    if not (period_field and end_pattern and input_formats):
        return
    period_text = fields.get(period_field)
    period_end = resolve_period_end(period_text, end_pattern)
    for t in transactions:
        raw_date = t.raw.get("date") if t.raw else None
        resolved = resolve_year_for_month_day(raw_date, period_end, input_formats)
        if resolved is not None:
            t.date = resolved


def extract(pdf: pdfplumber.PDF, cfg: ExtractorConfig) -> Statement:
    """Run a bank's extractor against an opened PDF."""
    fields = _extract_fields(pdf, cfg.fields, cfg.normalization)
    transactions = _extract_transactions(pdf, cfg)

    if not transactions:
        region = cfg.transactions.region
        if region.from_page:
            where = f"pages {region.from_page} onward"
        elif region.pages:
            where = f"pages {region.pages}"
        elif region.page:
            where = f"page {region.page}"
        else:
            where = "all pages"
        if region.bbox:
            where += f", bbox {region.bbox}"
        raise ExtractionError(
            f"matched bank '{cfg.name}' but extracted zero transactions "
            f"(searched {where}). The statement layout may have changed, or the "
            f"transaction region/table_settings in {cfg.source_path} may be wrong."
        )

    _resolve_transaction_years(transactions, fields, cfg)

    return Statement(
        bank=cfg.name,
        fields=fields,
        transactions=transactions,
        display_name=cfg.display_name,
    )
