"""Unit tests for positional-mode `column_bounds` config parsing/validation."""

import pytest

from statement_parser.models import ColumnBounds, ConfigError, TransactionConfig


def tcfg(column_bounds, **extra):
    data = {"mode": "positional", "date_pattern": r"^\d+$", "column_bounds": column_bounds}
    data.update(extra)
    return TransactionConfig.from_dict(data)


# --- ColumnBounds edge matching -------------------------------------------


def test_left_edge_bounds_inclusive():
    cb = ColumnBounds.from_dict("date", {"starts_after": 10, "starts_before": 50})
    assert cb.matches_left_edge(10) is True   # inclusive lower
    assert cb.matches_left_edge(50) is True   # inclusive upper
    assert cb.matches_left_edge(30) is True
    assert cb.matches_left_edge(9) is False
    assert cb.matches_left_edge(51) is False


def test_right_edge_bounds_inclusive():
    cb = ColumnBounds.from_dict("amount", {"ends_after": 480, "ends_before": 560})
    assert cb.matches_right_edge(480) is True
    assert cb.matches_right_edge(560) is True
    assert cb.matches_right_edge(479) is False
    assert cb.matches_right_edge(561) is False


def test_ends_between_sugar():
    cb = ColumnBounds.from_dict("amount", {"ends_between": [480, 560]})
    assert cb.right_edge_min == 480
    assert cb.right_edge_max == 560
    assert cb.matches_right_edge(500) is True
    assert cb.matches_right_edge(470) is False


def test_starts_between_sugar():
    cb = ColumnBounds.from_dict("description", {"starts_between": [100, 300]})
    assert cb.left_edge_min == 100
    assert cb.left_edge_max == 300
    assert cb.matches_left_edge(200) is True
    assert cb.matches_left_edge(350) is False


def test_open_ended_bounds():
    # Only an upper bound -> everything at/below matches.
    cb = ColumnBounds.from_dict("paid_out", {"ends_before": 410})
    assert cb.matches_right_edge(0) is True
    assert cb.matches_right_edge(410) is True
    assert cb.matches_right_edge(411) is False


# --- ColumnBounds validation errors ---------------------------------------


def test_unknown_bound_key_rejected():
    with pytest.raises(ConfigError, match="unknown bound"):
        ColumnBounds.from_dict("amount", {"ends_at": 500})


def test_between_cannot_combine_with_single_bounds():
    with pytest.raises(ConfigError, match="cannot be combined"):
        ColumnBounds.from_dict("amount", {"ends_between": [1, 2], "ends_after": 3})


def test_between_must_be_pair():
    with pytest.raises(ConfigError, match="must be \\[lo, hi\\]"):
        ColumnBounds.from_dict("amount", {"ends_between": [1, 2, 3]})


# --- TransactionConfig positional validation ------------------------------


def test_positional_requires_column_bounds():
    with pytest.raises(ConfigError, match="requires a 'column_bounds'"):
        TransactionConfig.from_dict({"mode": "positional", "date_pattern": r"^\d+$"})


def test_positional_single_amount_layout_ok():
    cfg = tcfg({"date": {"starts_before": 50}, "amount": {"ends_between": [480, 560]}})
    assert "amount" in cfg.column_bounds
    assert cfg.column_bounds["amount"].right_edge_min == 480


def test_positional_two_column_layout_ok():
    cfg = tcfg(
        {
            "paid_out": {"ends_before": 410},
            "paid_in": {"ends_before": 495},
            "balance": {"ends_after": 495},
        }
    )
    assert {"paid_out", "paid_in", "balance"} <= set(cfg.column_bounds)


def test_positional_needs_amount_or_paid_pair():
    with pytest.raises(ConfigError, match="must define either an 'amount'"):
        tcfg({"paid_out": {"ends_before": 410}})  # paid_in missing


def test_positional_cannot_mix_amount_and_paid():
    with pytest.raises(ConfigError, match="cannot mix 'amount'"):
        tcfg(
            {
                "amount": {"ends_before": 500},
                "paid_out": {"ends_before": 410},
                "paid_in": {"ends_before": 495},
            }
        )


def test_positional_unknown_column_rejected():
    with pytest.raises(ConfigError, match="unknown column"):
        tcfg({"amount": {"ends_before": 500}, "foreign_spend": {"ends_before": 418}})


def test_positional_requires_date_pattern():
    with pytest.raises(ConfigError, match="date_pattern is required"):
        TransactionConfig.from_dict(
            {"mode": "positional", "column_bounds": {"amount": {"ends_before": 500}}}
        )


# --- Region page / pages ---------------------------------------------------

from statement_parser.models import Region


def test_region_single_page():
    r = Region.from_dict({"page": 3})
    assert r.page_numbers(5) == [3]
    assert r.page_numbers(2) == []           # out of range -> empty


def test_region_pages_list():
    r = Region.from_dict({"pages": [4, 5]})
    assert r.page_numbers(6) == [4, 5]
    assert r.page_numbers(4) == [4]          # clamp to available pages


def test_region_no_page_means_all():
    assert Region.from_dict({}).page_numbers(3) is None


def test_region_page_and_pages_mutually_exclusive():
    with pytest.raises(ConfigError, match="only one of"):
        Region.from_dict({"page": 1, "pages": [2, 3]})


def test_region_from_page_runs_to_last_page():
    r = Region.from_dict({"from_page": 3})
    assert r.page_numbers(3) == [3]
    assert r.page_numbers(6) == [3, 4, 5, 6]
    assert r.page_numbers(2) == []           # starts past the end -> empty


@pytest.mark.parametrize(
    "data",
    [
        {"from_page": 3, "page": 3},
        {"from_page": 3, "pages": [3, 4]},
    ],
)
def test_region_from_page_mutually_exclusive(data):
    with pytest.raises(ConfigError, match="only one of"):
        Region.from_dict(data)


@pytest.mark.parametrize("value", [0, -1, "3", True])
def test_region_from_page_must_be_positive_int(value):
    with pytest.raises(ConfigError, match="from_page"):
        Region.from_dict({"from_page": value})


def test_region_pages_must_be_nonempty_list():
    with pytest.raises(ConfigError, match="non-empty list"):
        Region.from_dict({"pages": []})


# --- desc_attach ------------------------------------------------------------

SINGLE_COL = {"amount": {"ends_before": 460}}


def test_desc_attach_defaults_to_above():
    assert tcfg(SINGLE_COL).desc_attach == "above"


def test_desc_attach_nearest_accepted():
    assert tcfg(SINGLE_COL, desc_attach="nearest").desc_attach == "nearest"


def test_desc_attach_rejects_unknown_value():
    with pytest.raises(ConfigError, match="desc_attach"):
        tcfg(SINGLE_COL, desc_attach="below")


def test_desc_attach_nearest_excludes_desc_below():
    with pytest.raises(ConfigError, match="desc_below"):
        tcfg(SINGLE_COL, desc_attach="nearest", desc_below=True)


# --- nearest-row assignment ---------------------------------------------------

from types import SimpleNamespace

from statement_parser.extract import _nearest_amount_owners


def _row(top, desc="", page_no=0, skip=False):
    return SimpleNamespace(top=top, desc=desc, page_no=page_no, skip=skip)


def test_nearest_owner_by_vertical_distance():
    rows = [
        _row(473, "Card (Faster"),  # 0: 7 above amount 1
        _row(480),                  # 1: amount
        _row(487, "Payments)"),     # 2: 7 below amount 1, 29 above amount 4
        _row(509, "AMZN"),          # 3: 7 above amount 4
        _row(516),                  # 4: amount
    ]
    owners = _nearest_amount_owners(rows, [1, 4])
    assert owners == {0: 1, 2: 1, 3: 4}


def test_nearest_owner_tie_goes_to_row_below():
    rows = [_row(100), _row(107, "middle"), _row(114)]
    assert _nearest_amount_owners(rows, [0, 2]) == {1: 2}


def test_nearest_owner_ignores_other_pages_and_skip_barriers():
    rows = [
        _row(700),                           # 0: amount, page 0
        _row(710, "footer", skip=True),      # 1: boilerplate barrier
        _row(720, "after footer"),           # 2: only reachable past the barrier
        _row(60, "next page top", page_no=1),  # 3: amount 0 is on another page
        _row(67, page_no=1),                 # 4: amount, page 1
    ]
    owners = _nearest_amount_owners(rows, [0, 4])
    assert owners == {3: 4}  # row 2 has no reachable amount row and is dropped
