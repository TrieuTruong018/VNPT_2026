"""Offline unit & regression tests for track2_harness.tools.vnparse (Issue #62 Wave 2)."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from track2_harness.tools.vnparse import (
    fold_vn,
    format_audit_table,
    has_term,
    is_negated,
    match_clause,
    norm_vn,
    normalize_code,
    parse_date,
    parse_money,
    period_key,
    period_of,
)


# 1. Dates
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("31/12/2026", date(2026, 12, 31)),
        ("2026-12-31", date(2026, 12, 31)),
        ("2026/05/09", date(2026, 5, 9)),
        ("5-3-2026", date(2026, 3, 5)),
        ("05.03.2026", date(2026, 3, 5)),
        ("2026-12-31T09:15:00Z", date(2026, 12, 31)),
        ("31/12/2026 14:30:00", date(2026, 12, 31)),
        ("Ngày 31 tháng 12 năm 2026", date(2026, 12, 31)),
        ("5 tháng 3 năm 2026", date(2026, 3, 5)),
        (datetime(2026, 12, 31, 8, 45), date(2026, 12, 31)),
        (date(2026, 12, 31), date(2026, 12, 31)),
    ],
)
def test_parse_date_valid(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        None,
        True,
        20261231,
        "12/31/2026",  # swapped month/day must fail under dayfirst=True
        "31/02/2026",  # non-existent calendar date
        "2026-31-12",  # swapped ISO month/day
        "31/12/26",  # ambiguous 2-digit year
        "chữ sai",
        "N/A",
    ],
)
def test_parse_date_invalid_raises_with_value(bad):
    with pytest.raises(ValueError) as exc_info:
        parse_date(bad)
    assert repr(bad) in str(exc_info.value)


# 2. Money
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1.979.000", 1_979_000),
        ("1,979,000", 1_979_000),
        ("(500.000)", -500_000),
        ("(1,250,000)", -1_250_000),
        ("-500.000 đ", -500_000),
        ("1.979.000 VNĐ", 1_979_000),
        ("1.979.000 đồng", 1_979_000),
        ("1.979.000₫", 1_979_000),
        ("1.979.000,00", 1_979_000),
        ("1,979,000.00", 1_979_000),
        ("1 979 000", 1_979_000),
        ("500.000", 500_000),
        ("500,000", 500_000),
        ("0", 0),
        ("(0)", 0),
        (1_979_000, 1_979_000),
        (1_979_000.0, 1_979_000),
    ],
)
def test_parse_money_valid_int(raw, expected):
    val = parse_money(raw)
    assert val == expected and isinstance(val, int)


def test_parse_money_fractional_requires_opt_in():
    with pytest.raises(ValueError):
        parse_money("125.50")
    assert parse_money("125.50", allow_float=True) == 125.5
    assert parse_money("1.250,75", allow_float=True) == 1250.75
    assert parse_money("(12,50)", allow_float=True) == -12.5


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        None,
        False,
        float("nan"),
        float("inf"),
        "(500.000",
        "(-500.000)",
        "1.2.3",
        "1,23,456",
        "1.23,45",
        "1.2345",
        "chữ sai",
        "15 triệu",
    ],
)
def test_parse_money_invalid_raises_with_value(bad):
    with pytest.raises(ValueError) as exc_info:
        parse_money(bad)
    assert repr(bad) in str(exc_info.value)


# 3. Periods
@pytest.mark.parametrize(
    "raw,kwargs,expected",
    [
        ("31/12/2026", {}, "2026-12"),
        ("2026-05-01", {}, "2026-05"),
        (datetime(2026, 3, 15, 10, 0), {}, "2026-03"),
        ("05/2026", {}, "2026-05"),
        ("T05/2026", {}, "2026-05"),
        ("Tháng 5/2026", {}, "2026-05"),
        ("tháng 11 năm 2030", {}, "2030-11"),
        ("2031-05", {}, "2031-05"),
        ("25/03/2026", {"cutoff_day": 25}, "2026-03"),
        ("26/03/2026", {"cutoff_day": 25}, "2026-04"),
        ("26/12/2026", {"cutoff_day": 25}, "2027-01"),
        ("10/01/2026", {"start_day": 10}, "2026-01"),
        ("09/01/2026", {"start_day": 10}, "2025-12"),
    ],
)
def test_period_of_valid(raw, kwargs, expected):
    assert period_of(raw, **kwargs) == expected


def test_period_key_and_chronological_sort():
    assert period_key("05/2031") == (2031, 5)
    assert period_of("11/2030") < period_of("05/2031")


@pytest.mark.parametrize(
    "bad,kwargs",
    [
        ("", {}),
        (None, {}),
        ("13/2026", {}),
        ("05/2026", {"cutoff_day": 25}),
        ("05/2026", {"start_day": 10}),
        ("2026-05-10", {"cutoff_day": 25, "start_day": 10}),
        ("chữ sai", {}),
    ],
)
def test_period_of_invalid_raises(bad, kwargs):
    with pytest.raises(ValueError):
        period_of(bad, **kwargs)


# 4. Vietnamese normalization, huỷ/hủy, accent-insensitive & negation-aware note matching
def test_norm_vn_and_fold_vn_tone_placement():
    assert norm_vn("Huỷ phiếu") == norm_vn("Hủy phiếu") == "Hủy phiếu"
    assert norm_vn("HUỶ PHIẾU") == norm_vn("HỦY PHIẾU") == "HỦY PHIẾU"
    assert norm_vn("Hoà đồng  khoá   thuỷ   qúy") == "Hòa đồng khóa thủy quý"
    assert norm_vn("hoàn thành") == "hoàn thành"
    assert norm_vn("người lập") == "người lập"
    assert fold_vn("Huỷ phiếu") == fold_vn("hủy phiếu") == fold_vn("HUY PHIEU") == "huy phieu"
    assert fold_vn("Đơn đặt hàng") == "don dat hang"


def test_negation_accent_and_reversed_order():
    # Negated notes must NOT trigger positive match
    assert is_negated("Không hủy phiếu", "hủy phiếu") is True
    assert has_term("Không hủy phiếu", "hủy phiếu") is False
    assert has_term("Không huỷ phiếu", "huy phieu") is False
    assert has_term("Phiếu chưa bị hủy", "hủy") is False
    assert has_term("Hủy phiếu: Không", "hủy phiếu") is False
    assert has_term("Đơn hợp lệ, không phải chi hộ", "chi hộ") is False

    # Counter-cases: negation in another clause must NOT suppress positive match
    assert has_term("Chưa đối soát, nhưng đã hủy phiếu", "hủy phiếu") is True
    assert is_negated("Chưa đối soát, nhưng đã hủy phiếu", "hủy phiếu") is False
    assert has_term("Hủy phiếu - không hoàn tiền", "hủy phiếu") is True
    assert has_term("Hủy phiếu - không hoàn tiền", "hoàn tiền") is False

    # Word boundary guard: "hủy" must not match inside "huyện"
    assert has_term("Chi nhánh huyện Bình Chánh", "hủy") is False

    # Reversed word order in same clause
    assert match_clause("Phiếu đã bị huỷ theo yêu cầu", ["hủy", "phiếu"]) is True
    assert match_clause("Phiếu không bị huỷ theo yêu cầu", ["hủy", "phiếu"]) is False
    assert match_clause("Chưa kiểm kho, nhưng phiếu đã bị hủy", ["phiếu", "hủy"]) is True


# 5. Prefix-missing codes & audit table
def test_normalize_code_repairs_missing_prefix_and_rejects_wrong_prefix():
    assert normalize_code("12", "SM-", width=4) == "SM-0012"
    assert normalize_code("sm 012", "SM-", width=4) == "SM-0012"
    assert normalize_code("SM–0012", "SM-") == "SM-0012"
    assert normalize_code("007", width=5) == "00007"

    with pytest.raises(ValueError):
        normalize_code("KH-0012", "SM-")
    with pytest.raises(ValueError):
        normalize_code("", "SM-")
    with pytest.raises(ValueError):
        normalize_code(None, "SM-")


def test_format_audit_table_shows_id_label_reason_and_excluded():
    out = format_audit_table(
        [("SM-0001", "HOP_LE", "đủ chứng từ"), ("SM-0002", "HUY", "đã hủy phiếu")],
        excluded=[("SM-0003", "ngày trống")],
    )
    assert "ID | Nhãn | Lý do" in out
    assert "SM-0001 | HOP_LE | đủ chứng từ" in out
    assert "Bị loại / không đọc được" in out
    assert "SM-0003 | LOẠI | ngày trống" in out
