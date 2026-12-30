"""Offline unit, adversarial & parity tests for vnparse and doctext facade (Issue #62 Wave 2)."""

from __future__ import annotations

import inspect
import types
from datetime import date, datetime
from decimal import Decimal

import pytest

from track2_harness.tools import doctext, vnparse, workbook, workbook_outline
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


# 1. Dates (strings, date/datetime, Excel serial 1900 & 1904)
@pytest.mark.parametrize(
    "raw,kwargs,expected",
    [
        ("31/12/2026", {}, date(2026, 12, 31)),
        ("2026-12-31", {}, date(2026, 12, 31)),
        ("2026/05/09", {}, date(2026, 5, 9)),
        ("5-3-2026", {}, date(2026, 3, 5)),
        ("05.03.2026", {}, date(2026, 3, 5)),
        ("2026-12-31T09:15:00Z", {}, date(2026, 12, 31)),
        ("31/12/2026 14:30:00", {}, date(2026, 12, 31)),
        ("Ngày 31 tháng 12 năm 2026", {}, date(2026, 12, 31)),
        ("5 tháng 3 năm 2026", {}, date(2026, 3, 5)),
        (datetime(2026, 12, 31, 8, 45), {}, date(2026, 12, 31)),
        (date(2026, 12, 31), {}, date(2026, 12, 31)),
        # Excel serial dates (1900 & 1904 epochs)
        (1, {}, date(1900, 1, 1)),
        (59, {}, date(1900, 2, 28)),
        (61, {}, date(1900, 3, 1)),
        (46022, {}, date(2025, 12, 31)),
        (46022.75, {}, date(2025, 12, 31)),
        (0, {"excel_epoch": 1904}, date(1904, 1, 1)),
        (60, {"excel_epoch": 1904}, date(1904, 3, 1)),
        (46022, {"excel_epoch": 1904}, date(2030, 1, 1)),
    ],
)
def test_parse_date_valid(raw, kwargs, expected):
    assert parse_date(raw, **kwargs) == expected


@pytest.mark.parametrize(
    "bad,kwargs",
    [
        ("", {}),
        ("   ", {}),
        (None, {}),
        (True, {}),
        (0, {}),  # invalid in 1900 epoch
        (60, {}),  # Lotus 1-2-3 non-existent 1900-02-29 bug
        (-1, {"excel_epoch": 1904}),
        (20261231, {}),  # out of Excel serial range
        (float("nan"), {}),
        (46022, {"excel_epoch": 1901}),
        ("12/31/2026", {}),  # swapped month/day must fail under dayfirst=True
        ("31/02/2026", {}),  # non-existent calendar date
        ("2026-31-12", {}),  # swapped ISO month/day
        ("31/12/26", {}),  # ambiguous 2-digit year rejected
        ("chữ sai", {}),
        ("N/A", {}),
    ],
)
def test_parse_date_invalid_raises_with_value(bad, kwargs):
    with pytest.raises(ValueError) as exc_info:
        parse_date(bad, **kwargs)
    if kwargs.get("excel_epoch", 1900) in (1900, 1904):
        assert repr(bad) in str(exc_info.value)


# 2. Money (numeric + Vietnamese units via Decimal)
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
        (Decimal("1979000.00"), 1_979_000),
        # Vietnamese unit words (exact Decimal)
        ("1,5 triệu", 1_500_000),
        ("1.5 triệu", 1_500_000),
        ("150 nghìn", 150_000),
        ("150 ngàn", 150_000),
        ("1 tỷ 200 triệu", 1_200_000_000),
        ("1 tỉ 250 triệu 500 nghìn", 1_250_500_000),
        ("(1,5 triệu)", -1_500_000),
        ("-2,5 tỷ đồng", -2_500_000_000),
        ("0,15 triệu", 150_000),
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
        "1,5 triệu abc",
        "200 triệu 1 tỷ",
        "1 triệu 2 triệu",
    ],
)
def test_parse_money_invalid_raises_with_value(bad):
    with pytest.raises(ValueError) as exc_info:
        parse_money(bad)
    assert repr(bad) in str(exc_info.value)


# 3. Periods (including Excel serial dates)
@pytest.mark.parametrize(
    "raw,kwargs,expected",
    [
        ("31/12/2026", {}, "2026-12"),
        ("2026-05-01", {}, "2026-05"),
        (datetime(2026, 3, 15, 10, 0), {}, "2026-03"),
        (46022, {}, "2025-12"),
        (46022, {"cutoff_day": 25}, "2026-01"),
        (46022, {"excel_epoch": 1904}, "2030-01"),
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
    assert period_key(46022) == (2025, 12)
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
        (60, {}),
        ("chữ sai", {}),
    ],
)
def test_period_of_invalid_raises(bad, kwargs):
    with pytest.raises(ValueError):
        period_of(bad, **kwargs)


# 4. Vietnamese normalization, huỷ/hủy, accent-insensitive & adversarial negation
def test_norm_vn_and_fold_vn_tone_placement():
    assert norm_vn("Huỷ phiếu") == norm_vn("Hủy phiếu") == "Hủy phiếu"
    assert norm_vn("HUỶ PHIẾU") == norm_vn("HỦY PHIẾU") == "HỦY PHIẾU"
    assert norm_vn("Hoà đồng  khoá   thuỷ   qúy") == "Hòa đồng khóa thủy quý"
    assert norm_vn("hoàn thành") == "hoàn thành"
    assert norm_vn("người lập") == "người lập"
    assert fold_vn("Huỷ phiếu") == fold_vn("hủy phiếu") == fold_vn("HUY PHIEU") == "huy phieu"
    assert fold_vn("Đơn đặt hàng") == "don dat hang"


def test_negation_adversarial_and_homograph_guards():
    # Basic & accented imperative negation
    assert is_negated("Không hủy phiếu", "hủy phiếu") is True
    assert has_term("Không hủy phiếu", "hủy phiếu") is False
    assert has_term("Không huỷ phiếu", "huy phieu") is False
    assert has_term("Phiếu chưa bị hủy", "hủy") is False
    assert has_term("Hủy phiếu: Không", "hủy phiếu") is False
    assert has_term("Đơn hợp lệ, không phải chi hộ", "chi hộ") is False
    assert is_negated("Đừng hủy phiếu", "hủy phiếu") is True
    assert has_term("Đừng hủy phiếu", "hủy phiếu") is False

    # P0 #2 Trap 1: "còn" must NOT split "Không còn hiệu lực"
    assert is_negated("Không còn hiệu lực", "hiệu lực") is True
    assert has_term("Không còn hiệu lực", "hiệu lực") is False

    # P0 #2 Trap 1: "sống" must NOT split "Đang sống tại Hà Nội"
    assert match_clause("Đang sống tại Hà Nội", ["đang", "Hà Nội"]) is True
    assert has_term("Đang sống tại Hà Nội", "Hà Nội") is True

    # P0 #2 Trap 2: "đúng" (folded -> "dung") must NOT trigger negation!
    assert is_negated("Hồ sơ đúng quy định, còn hiệu lực", "quy định") is False
    assert has_term("Hồ sơ đúng quy định, còn hiệu lực", "quy định") is True
    assert is_negated("Hồ sơ đúng quy định, còn hiệu lực", "hiệu lực") is False
    assert has_term("Hồ sơ đúng quy định, còn hiệu lực", "hiệu lực") is True

    # P0 #2 Trap 3: Negation must NOT bleed across coordinating "và"
    text_va = "Không có biên bản và số tiền đã được xác nhận"
    assert is_negated(text_va, "biên bản") is True
    assert has_term(text_va, "biên bản") is False
    assert is_negated(text_va, "đã được xác nhận") is False
    assert has_term(text_va, "đã được xác nhận") is True
    assert has_term(text_va, "xác nhận") is True

    # Counter-cases: contrast clause & non-negating homographs ("miền", "trụ sở", "huyện")
    assert has_term("Chưa đối soát, nhưng đã hủy phiếu", "hủy phiếu") is True
    assert is_negated("Chưa đối soát, nhưng đã hủy phiếu", "hủy phiếu") is False
    assert has_term("Hủy phiếu - không hoàn tiền", "hủy phiếu") is True
    assert has_term("Hủy phiếu - không hoàn tiền", "hoàn tiền") is False
    assert has_term("Chi nhánh miền Bắc hoạt động bình thường", "hoạt động") is True
    assert has_term("Chi nhánh huyện Bình Chánh", "hủy") is False

    # Reversed word order in same clause
    assert match_clause("Phiếu đã bị huỷ theo yêu cầu", ["hủy", "phiếu"]) is True
    assert match_clause("Phiếu không bị huỷ theo yêu cầu", ["hủy", "phiếu"]) is False
    assert match_clause("Chưa kiểm kho, nhưng phiếu đã bị hủy", ["phiếu", "hủy"]) is True


# 5. Prefix-missing codes & audit table escaping
def test_normalize_code_validation_and_prefix_trim():
    assert normalize_code("12", "SM-", width=4) == "SM-0012"
    assert normalize_code("12", "  SM-  ", width=4) == "SM-0012"
    assert normalize_code("sm 012", "SM-", width=4) == "SM-0012"
    assert normalize_code("SM–0012", "SM-") == "SM-0012"
    assert normalize_code("007", width=5) == "00007"

    for bad_width in (0, -2, True, "4", 2.5):
        with pytest.raises(ValueError):
            normalize_code("12", "SM-", width=bad_width)  # type: ignore[arg-type]

    for bad_raw in ("KH-0012", "", None):
        with pytest.raises(ValueError):
            normalize_code(bad_raw, "SM-")


def test_format_audit_table_escapes_pipes_and_newlines():
    out = format_audit_table(
        [("SM-0001", "HOP_LE", "đủ | chứng từ\nđã duyệt"), ("SM-0002", "HUY", "đã hủy phiếu")],
        excluded=[("SM-0003", "ngày trống\r\nlỗi | cột")],
    )
    lines = out.splitlines()
    assert lines[0] == "ID | Nhãn | Lý do"
    assert len(lines) == 5  # header + 2 records + separator + 1 excluded (no broken lines!)
    assert r"đủ \| chứng từ đã duyệt" in lines[1]
    assert r"ngày trống lỗi \| cột" in lines[4]


# 6. P0 #1: 100% Parity test between vnparse, doctext, and simulated standalone container doctext
def test_doctext_facade_matches_vnparse_and_runs_standalone_in_container():
    # Simulate bootstrap.py:load_readers() executing doctext.py in a container WITHOUT vnparse.py
    ns: dict[str, object] = {}
    wb_mod = types.ModuleType("workbook")
    exec(inspect.getsource(workbook).replace("from track2_harness.tools.", "from "), wb_mod.__dict__)
    wbo_mod = types.ModuleType("workbook_outline")
    wbo_mod.__dict__["Workbook"] = wb_mod.__dict__["Workbook"]
    exec(
        inspect.getsource(workbook_outline)
        .replace("from track2_harness.tools.workbook import Workbook", ""),
        wbo_mod.__dict__,
    )
    doc_src = (
        inspect.getsource(doctext)
        .replace("from track2_harness.tools.workbook import Workbook", "")
        .replace("from track2_harness.tools.workbook_outline import show_value", "")
    )
    ns["Workbook"] = wb_mod.__dict__["Workbook"]
    ns["show_value"] = wbo_mod.__dict__["show_value"]
    exec(doc_src, ns)
    standalone = types.SimpleNamespace(**ns)

    targets = [doctext, standalone]
    calls = [
        ("norm_vn", ("Huỷ phiếu  Hoà  qúy",), {}),
        ("fold_vn", ("Đơn huỷ phiếu",), {}),
        ("parse_date", ("31/12/2026",), {}),
        ("parse_date", (46022,), {}),
        ("parse_date", (46022,), {"excel_epoch": 1904}),
        ("parse_money", ("1.979.000",), {}),
        ("parse_money", ("(500.000)",), {}),
        ("parse_money", ("1 tỷ 200 triệu",), {}),
        ("parse_money", ("1,5 triệu",), {}),
        ("parse_money", ("150 nghìn",), {}),
        ("period_of", ("26/03/2026",), {"cutoff_day": 25}),
        ("period_of", (46022,), {"excel_epoch": 1900}),
        ("period_key", ("05/2031",), {}),
        ("is_negated", ("Không còn hiệu lực", "hiệu lực"), {}),
        ("is_negated", ("Hồ sơ đúng quy định, còn hiệu lực", "quy định"), {}),
        ("has_term", ("Không có biên bản và số tiền đã được xác nhận", "đã được xác nhận"), {}),
        ("has_term", ("Không có biên bản và số tiền đã được xác nhận", "biên bản"), {}),
        ("match_clause", ("Đang sống tại Hà Nội", ["đang", "Hà Nội"]), {}),
        ("normalize_code", ("12", "  SM- "), {"width": 4}),
        ("format_audit_table", ([("A|1", "OK", "line1\nline2")],), {"excluded": [("B", "err|x")]}),
    ]
    for fn_name, args, kwargs in calls:
        expected = getattr(vnparse, fn_name)(*args, **kwargs)
        for mod in targets:
            assert getattr(mod, fn_name)(*args, **kwargs) == expected, f"Mismatch on {fn_name}{args}{kwargs}"

    error_calls = [
        ("parse_date", (60,), {}),
        ("parse_date", ("31/12/26",), {}),
        ("parse_money", ("chữ sai",), {}),
        ("parse_money", ("200 triệu 1 tỷ",), {}),
        ("period_of", ("",), {}),
        ("normalize_code", ("KH-1", "SM-"), {}),
        ("normalize_code", ("12", "SM-"), {"width": 0}),
    ]
    for fn_name, args, kwargs in error_calls:
        with pytest.raises(ValueError):
            getattr(vnparse, fn_name)(*args, **kwargs)
        for mod in targets:
            with pytest.raises(ValueError):
                getattr(mod, fn_name)(*args, **kwargs)
