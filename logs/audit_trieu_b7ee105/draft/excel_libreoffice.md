# Skill: `excel_libreoffice` — `.xlsx` (`openpyxl` Offline) & LibreOffice (Draft R2)

Tận dụng **`workbook_outline`** đã chụp sẵn ở Turn 0 và **`openpyxl`** đóng sẵn offline tại `/tmp/.vnpt_pylibs` (tự bật `PYTHONPATH`, cấm `pip install`/`apt-get`).

```python
import unicodedata
import openpyxl

def read_all_sheets(path: str) -> dict[str, list[list]]:
    """Đọc toàn bộ sheet trong 1 script (data_only=True để lấy giá trị đã tính)."""
    wb = openpyxl.load_workbook(path, data_only=True)
    try:
        return {name: [list(r) for r in wb[name].iter_rows(values_only=True)] for name in wb.sheetnames}
    finally:
        wb.close()

def norm_vi_key(val: object) -> str:
    """Chuẩn hóa chữ tiếng Việt (bỏ dấu cả 2 vế) để tránh lỗi 'thu' != 'Thử việc'."""
    s = unicodedata.normalize("NFD", str(val or "").strip()).replace("Đ", "D").replace("đ", "d")
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn").lower()
```

```bash
# Ép LibreOffice tính lại công thức & xuất CSV UTF-8 MỌI sheet (cấm dùng --convert-to csv thường):
libreoffice --headless --convert-to xlsx --outdir /tmp /app/output/result.xlsx
libreoffice --headless --convert-to 'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1' --outdir /tmp /tmp/result.xlsx
grep -E "#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)" /tmp/result-*.csv || echo "NO_FORMULA_ERRORS"
```

1. **Giữ nguyên cấu trúc nguồn & kiểu dữ liệu:** Mở bằng `openpyxl.load_workbook(src)` (tránh làm mất sheet/công thức gốc); ghi ô số đúng kiểu `int`/`float` (không ghi dạng chuỗi `"123"`).
2. **Chống sót nhánh tiếng Việt có dấu (bắt buộc):** Trước khi viết `if/elif` trên cột phân loại (*Loại hợp đồng, Chức danh, Trạng thái*), luôn in `sorted({norm_vi_key(r[col]) for r in rows})` và so khớp qua `norm_vi_key()` (TUYỆT ĐỐI CẤM viết `.lower().startswith('thu')` so trực tiếp với `'Thử việc'`). Tự kiểm chéo ít nhất 1 dòng đại diện cho **mọi nhóm** bằng `assert` trước khi chốt.
3. **Xác minh công thức trước khi nộp:** Công thức dùng `,` và `.` (`=SUM(B2:B10)`); chạy lệnh LibreOffice kiểm sạch lỗi công thức trên **mọi sheet** `/tmp/result-*.csv` rồi mới `cp /tmp/result.xlsx /app/output/result.xlsx`.
