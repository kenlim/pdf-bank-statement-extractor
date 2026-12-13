# pdf-statement-parser

A command-line tool that extracts transaction data from machine-generated bank
statement PDFs. Each bank's layout is described by a declarative YAML
**extractor**, so adding support for a new bank is a no-code task.

Built on [`pdfplumber`](https://github.com/jsvine/pdfplumber). Works on digital
(text-layer) PDFs — not scanned images (no OCR).

> **Work in progress.** This project is under active development. Extractor
> configs, CLI options and output formats may change, and it has only been
> tried on a small set of bank layouts. Expect rough edges.

## Install

Clone the repo and install it in editable mode (keep the clone in place; the
built-in extractors are read from its `extractors/` directory):

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e .
```

This installs only the runtime dependencies. To run the tests (below) you also
need `pytest`, which the `dev` extra provides: `pip install -e ".[dev]"`.

## Usage

```sh
# Auto-detect the bank and print the transaction ledger as CSV
statement-parser statement.pdf

# Full statement (fields + transactions) as JSON
statement-parser statement.pdf --format json

# Force a specific extractor instead of auto-detecting
statement-parser statement.pdf --bank acme-bank

# Write to a file
statement-parser statement.pdf -o out.csv

# Fail (exit 3) if opening + transactions != closing balance
statement-parser statement.pdf --strict

# Print only the bank and account, e.g. Monzo(12-34-56)_12345678
# (sort code omitted if the statement has none; exit 1 if no account number).
# Credit cards print the card number masked to its last 4 digits,
# e.g. Tesco_xxxxxxxxxxxx5678
statement-parser statement.pdf --account-info

# List known extractors
statement-parser --list-banks

# When no extractor matches, dump the raw text to help author a new config
statement-parser mystery.pdf --debug
```

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | General error (bad file, malformed config, zero rows after a match) |
| 2 | No extractor matched the PDF |
| 3 | Balance reconciliation failed under `--strict` |

## Writing an extractor

Extractors are YAML files loaded from:

1. the repo's `extractors/` directory,
2. `$STATEMENT_PARSER_CONFIG_DIR`, if set,
3. any `--config-dir DIR` (repeatable).

See [`extractors/acme-bank.yaml`](extractors/acme-bank.yaml) for a fully
annotated reference. The schema:

```yaml
name: my-bank                 # unique extractor name
display_name: MyBank          # optional; bank name shown by --account-info
display_name: MyBank          # optional; bank name shown by --account-info

match:                        # regexes; any match identifies this bank
  - "MY BANK PLC"

normalization:                # per-bank date/amount rules
  date_formats: ["%d/%m/%Y"]  # strptime formats, tried in order
  decimal_separator: "."
  thousands_separator: ","
  parentheses_negative: true  # (4.50) -> -4.50
  credit_suffixes: ["CR"]
  debit_suffixes: ["DR"]

fields:                       # scalar statement-level fields (all optional)
  account_number:
    pattern: "Account Number:\\s*([0-9-]+)"  # 1st capture group is the value
  opening_balance:
    pattern: "Opening Balance:\\s*([0-9.,]+)"
    kind: amount              # string (default) | amount | date
    # page: 1                 # optional: restrict to one page (1-indexed)
    # bbox: [x0, top, x1, bottom]   # optional: restrict to a region

transactions:
  table_settings:             # passed straight to pdfplumber extract_tables
    vertical_strategy: lines  # lines | lines_strict | text | explicit
    horizontal_strategy: lines
  region:                     # optional: restrict the table search area
    # Set at most one of page / pages / from_page (default: every page).
    # page: 1                 # a single page (1-indexed)
    # pages: [4, 5]           # a fixed list of pages
    # from_page: 3            # page 3 to the last page, however many there are
    # bbox: [x0, top, x1, bottom]
  header_rows: 1              # leading rows per table treated as the header
  header_labels: ["Date", "Description", "Amount", "Balance"]  # repeated-header rows to drop
  columns:                    # map output field -> column index in the table
    date: 0
    description: 1
    amount: 2
    balance: 3
```

Recognized transaction output fields: `date`, `description`, `amount`,
`balance`. `date` is normalized to ISO 8601; `amount` and `balance` to signed
decimals.

### Transaction extraction modes

The `transactions` block has two modes, chosen per bank:

**`mode: table`** (default) — uses pdfplumber's table extraction. Best for
statements with a ruled grid (visible cell borders). Requires `columns`
(field → column index). See [`extractors/acme-bank.yaml`](extractors/acme-bank.yaml).

**`mode: lines`** — applies a regex (`row_pattern`) to each text line across all
pages. Best for whitespace-aligned statements with no usable grid lines (many
real bank PDFs). Lines that don't match (headers, footers, wrapped description
sub-labels) are skipped automatically. The regex must use named groups
`date`, `description`, `amount`, `balance`. See
[`extractors/chase-uk.yaml`](extractors/chase-uk.yaml):

```yaml
transactions:
  mode: lines
  row_pattern: "^(?P<date>\\d{2} \\w{3} \\d{4})\\s+(?P<description>.+?)\\s+(?P<amount>[+-]?£[\\d,]+\\.\\d{2})\\s+(?P<balance>£[\\d,]+\\.\\d{2})$"
```

**`mode: positional`** — classifies words into columns by their x-position.
Best for statements with **separate debit/credit columns** (`Paid out` /
`Paid in` / `Balance`) and no grid lines — common in UK banking (HSBC,
Barclays, Lloyds, NatWest) — and also for single signed-amount card statements
(Amex). Handles multi-line descriptions and emits a transaction whenever a row
carries an amount. The signed amount is `paid_in - paid_out` (credits positive,
debits negative) in the two-column layout. See
[`extractors/hsbc-advance.yaml`](extractors/hsbc-advance.yaml):

```yaml
transactions:
  mode: positional
  # Each column's footprint in PDF x-coordinates (points). Text columns match
  # where a word STARTS (left edge, x0); amount columns match where a number
  # ENDS (right edge, x1), since those are right-aligned. Bounds are inclusive
  # ("before"/"after" = "at or before/after"); amount columns are tested in
  # order (paid_out, paid_in, balance). A number in no column is ignored.
  # Available bounds per column: starts_before, starts_after, ends_before,
  # ends_after, starts_between: [lo, hi], ends_between: [lo, hi].
  column_bounds:
    date:     { starts_before: 100 }  # date words start at/before x0=100
    paid_out: { ends_before: 410 }    # number ends at/before x1=410 -> debit
    paid_in:  { ends_before: 495 }    # else ends at/before x1=495   -> credit
    balance:  { ends_after: 495 }     # else ends at/after  x1=495   -> balance
  date_pattern: "^\\d{2} \\w{3} \\d{2}$"
  skip_rows_matching:        # non-transaction marker rows
    - "BALANCE *BROUGHT *FORWARD"
    - "BALANCE *CARRIED *FORWARD"
```

Wrapped descriptions: by default a transaction takes the description lines
*above* its amount row (`desc_attach: above`). Add `desc_below: true` to also
take the lines below it, up to the next dated row (Amex, Tesco). For layouts
that centre the amount row within its wrapped description, with lines both
above and below it, set `desc_attach: nearest`: each line goes to the
vertically closer amount row on the same page (Monzo). `desc_attach: nearest`
cannot be combined with `desc_below`.

Tip: `statement-parser mystery.pdf --debug` dumps the extracted text so you can
see each line and craft the `row_pattern`. For positional mode, inspect word
x-positions with pdfplumber to find each column's edge coordinates for
`column_bounds`.

### Authoring workflow

1. Put a real statement in `samples/` (gitignored — never committed).
2. Run `statement-parser samples/mine.pdf --debug` to dump the extracted text
   and find anchor strings for `match` and `fields`.
3. Write the YAML, iterate until the CSV/JSON looks right.
4. Generate a synthetic fixture with the same layout and commit it under
   `tests/fixtures/` with golden output files (see below). Real PDFs stay local.

## Testing

```sh
python -m pytest
```

Tests run against **synthetic** fixture PDFs (fake data, safe to commit),
generated by `statement_parser.synth_acme` (table mode),
`statement_parser.synth_chase` (lines mode), `statement_parser.synth_monzo`
(positional single-column with centred wrapped descriptions), `statement_parser.synth_hsbc` (positional
debit/credit), `statement_parser.synth_amex` (positional single-column with
credit markers and an ignored foreign-spend column), `statement_parser.synth_tesco`
(positional single-column with a foreign transaction + separate fee and an
OCR decimal-collapse), and `statement_parser.synth_john_lewis` (positional
single-column across a multi-page region). Real statements never enter the
repo — `samples/` and `*.real.pdf` are gitignored.

To regenerate the Acme fixture and its golden files:

```sh
python -m statement_parser.synth_acme tests/fixtures/acme-bank.pdf
statement-parser tests/fixtures/acme-bank.pdf -o tests/fixtures/acme-bank.golden.csv
statement-parser tests/fixtures/acme-bank.pdf --format json -o tests/fixtures/acme-bank.golden.json
```
