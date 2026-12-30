import random
import re

import pytest

from track2_harness.page_reader import Page, PageReader
from track2_harness.page_series import Line, SeriesShortener, series_labels, write_pages_checked


def series(*files):
    labels = [f"{n:02}" for n in range(1, len(files) + 1)]
    lines = [[Line(page, text) for page, texts in enumerate(pages, 1) for text in texts] for pages in files]
    return SeriesShortener(labels, lines)


def shown(shortener, number):
    return [line.text for line in shortener.own_lines(number)]


def form(n, code=None, person="Trần An", mark="✗", *more):
    code = code or f"DV-{n:02}"
    return [
        [f"PHIẾU #{n:02} · Hồ sơ", f"Mã phiếu: {code}", "Đọc đủ các trang trước khi kết luận."],
        [f"PHIẾU #{n:02} · Kỹ thuật", f"Người xác nhận: {person}", f"Đơn vị vận hành ghi nhận {code} vào danh mục.", *more],
        ["Mã | Người xác nhận | Hiệu lực", f"{code} | {person} | {mark}"],
    ]


def test_each_fact_of_a_file_is_written_once():
    shortener = series(*(form(n, person=f"Người {'ABCDEFGH'[n]}", mark="✓" if n == 3 else "✗") for n in range(8)))
    assert shown(shortener, 3) == ["PHIẾU #03 · Hồ sơ", "PHIẾU #03 · Kỹ thuật", "DV-03 | Người D | ✓"]
    shortener = series(*(form(n, mark="✓" if n == 3 else "✗") for n in range(1, 9)))
    assert [shown(shortener, n) for n in range(8)] == [[f"DV-{n:02} | Trần An | {'✓' if n == 3 else '✗'}"] for n in range(1, 9)]


def test_a_sentence_that_some_files_lack_is_never_hidden():
    files = [form(n) for n in range(1, 11)]
    for pages in files[:6]:
        pages[0].append("Phiếu này đã bị hủy theo quyết định của trưởng phòng.")
    shortener = series(*files)
    assert ["Phiếu này đã bị hủy" in " ".join(shown(shortener, n)) for n in range(10)] == [True] * 6 + [False] * 4
    for pages in files[6:9]:
        pages[0].append("Phiếu này đã bị hủy theo quyết định của trưởng phòng.")
    shortener = series(*files)
    assert [bool(shortener.missing(n)) for n in range(10)] == [False] * 9 + [True]


def test_marks_are_always_written():
    files = [form(n, None, "Trần An", "✗", "Đủ chữ ký | ✓" if n != 7 else "Đủ chữ ký | ✗") for n in range(1, 21)]
    shortener = series(*files)
    assert all(any(text.startswith("Đủ chữ ký | ") for text in shown(shortener, n)) for n in range(20))
    assert "Đủ chữ ký | ✗" in shown(shortener, 6)


@pytest.mark.parametrize(
    "odd",
    [
        ["Số lượng: 5", "Đơn giá: 5"],
        ["Ngày duyệt: 14/02/2031", "Ngày hết hạn: 14/02/2031"],
        ["Người lập: Trần An"],
        ["Đơn vị vận hành ghi nhận DV-77 vào danh mục."],
        ["Đạt"],
        ["Không áp dụng"],
        ["Thay cho phiếu #09"],
    ],
    ids=["same-number", "same-date", "other-role", "other-code", "short-verdict", "exception", "other-form"],
)
def test_what_only_looks_repeated_stays(odd):
    files = [form(n, None, "Trần An", "✗", f"Số lượng: {n + 40}", f"Đơn giá: {n + 70}", f"Ngày duyệt: {n:02}/07/2026") for n in range(1, 9)]
    files[4] = form(5, None, "Trần An", "✗", *odd, "Kết quả: Không đạt yêu cầu của phòng")
    assert set(odd) <= set(shown(series(*files), 4))


def test_a_file_that_names_two_codes_keeps_both_lines():
    files = [form(n) for n in range(1, 9)]
    files[2][1][2] = "Đơn vị vận hành ghi nhận DV-04 vào danh mục."
    own = shown(series(*files), 2)
    assert "Đơn vị vận hành ghi nhận DV-04 vào danh mục." in own and any("DV-03" in text for text in own)


def test_labels_of_a_series():
    assert series_labels(["hs_300_01.pdf", "hs_300_02.pdf", "hs_300_10.pdf"]) == ["01", "02", "10"]
    assert series_labels(["a_1.png", "a_12.png"]) == ["1", "12"]
    assert series_labels(["IMG_20250111_2201.png", "IMG_20250112_2230.png"]) == ["20250111_2201", "20250112_2230"]


@pytest.mark.parametrize("seed", range(6))
def test_every_line_can_be_found_again(seed):
    rnd = random.Random(seed)
    words = "phiếu kiểm tra hồ sơ đơn vị xác nhận ngày duyệt mã số nội dung hiệu lực áp dụng cấu hình".split()
    common = [" ".join(rnd.sample(words, 6)) for _ in range(4)]
    reader = PageReader(None, None, None)
    for n in range(1, 13):
        for page in range(1, 4):
            lines = [line for line in common if rnd.random() < 0.93]
            lines += [f"{rnd.choice(words)} {rnd.choice(words)}: {rnd.randint(1, 30)}", f"Mã HS-{100 + n}", f"trang {page}/3 của HS-{100 + n}"]
            lines += [f"{rnd.choice(words)} | {rnd.choice(words)}", f"HS-{100 + n} | {rnd.choice('✓✗')}"]
            rnd.shuffle(lines)
            reader.texts[Page(f"/app/files/phieu_{n:02}.pdf", page)] = "\n".join(lines)
    block = reader.render()
    rows = {row[6:8]: row for row in block.splitlines() if re.match(r"phieu_\d\d\.pdf: ", row)}
    assert len(rows) == 12
    sample = max(rows.values(), key=len)
    for page, text in reader.texts.items():
        row = rows[page.path[-6:-4]]
        for line in text.splitlines():
            code = f"HS-{100 + int(page.path[-6:-4])}"
            assert line in row or line in common and line in block or code in line and code in row and ("trang" in sample or "Mã" in sample), (page, line)


def test_write_pages_never_cuts_mid_line_and_prioritizes_marks_codes_and_verdicts():
    lines = [
        Line(1, "Ghi chú mô tả chung của hồ sơ thử nghiệm số thứ nhất rất dài để chiếm chỗ hiển thị trong bảng"),
        Line(1, "Mục kiểm tra trạng thái | ✗"),
        Line(1, "Mã chứng từ KT-9081 ngày 15/03/2026 số tiền 1.250.000"),
        Line(1, "Trạng thái hồ sơ này đã bị hủy và không áp dụng"),
        Line(1, "Đoạn mô tả nền chung chung bổ sung không chứa mã số hay kết luận quan trọng nào cả"),
        Line(1, "Mục xác nhận chữ ký đại diện | ✓"),
    ]
    text, omitted = write_pages_checked(lines, cap=230, many=False, folded=False, is_saved=True)
    assert omitted == 2
    assert "còn 2 dòng chưa hiện, đọc bằng docs()" in text
    # High-priority lines (marks, code/number/date, verdict/negation without digits) MUST stay intact
    assert "Mục kiểm tra trạng thái | ✗" in text
    assert "Mã chứng từ KT-9081 ngày 15/03/2026 số tiền 1.250.000" in text
    assert "Trạng thái hồ sơ này đã bị hủy và không áp dụng" in text
    assert "Mục xác nhận chữ ký đại diện | ✓" in text
    # Generic prose lines dropped cleanly as whole lines (zero mid-line glue)
    assert "Ghi chú mô tả chung" not in text
    assert "Đoạn mô tả nền chung chung" not in text
    assert "…" not in text


def test_write_pages_preserves_duplicate_independent_records_within_cap():
    lines = [
        Line(1, "Mặt hàng A | 100.000"),
        Line(1, "Mặt hàng A | 100.000"),
        Line(1, "Mặt hàng B | 250.000"),
    ]
    text, omitted = write_pages_checked(lines, cap=400, many=False, folded=False, is_saved=True)
    assert omitted == 0
    assert text.count("Mặt hàng A | 100.000") == 2


def test_write_pages_respects_is_saved_false_notice():
    lines = [Line(1, f"Mô tả dòng thứ {i} dài thêm để vượt giới hạn hiển thị hiện tại") for i in range(10)]
    text, omitted = write_pages_checked(lines, cap=180, many=False, folded=False, is_saved=False)
    assert omitted > 0
    assert f"còn {omitted} dòng chưa hiện" in text
    assert "docs()" not in text
