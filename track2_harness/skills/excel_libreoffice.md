# Skill: `excel_libreoffice` — `.xlsx` (`openpyxl` Offline) & LibreOffice

Tận dụng **`workbook_outline`** (Turn 0) và **`openpyxl`** offline tại `/tmp/.vnpt_pylibs` (cấm `pip install`/`apt-get`). Chuẩn hóa ngày/tiền/kỳ qua `vnparse` (fallback `doctext`), không so chuỗi tháng `"11/2030" > "05/2031"`.

```python
import openpyxl

def read_all_sheets(path: str) -> dict[str, list[list]]:
    wb = openpyxl.load_workbook(path, data_only=True)
    try:
        return {name: [list(r) for r in wb[name].iter_rows(values_only=True)] for name in wb.sheetnames}
    finally:
        wb.close()
```

```bash
# Bước 1: Ép LibreOffice tính lại công thức ra /tmp/result.xlsx TRƯỚC khi đọc cache bằng openpyxl(..., data_only=True)
libreoffice --headless --convert-to xlsx --outdir /tmp /app/output/result.xlsx
# Bước 2: Xuất CSV UTF-8 MỌI sheet (cấm --convert-to csv thường) & quét lỗi toàn bộ sheet không bỏ sót:
libreoffice --headless --convert-to 'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1' --outdir /tmp /tmp/result.xlsx
grep -E "#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)" /tmp/result-*.csv || echo "NO_FORMULA_ERRORS"
```

1. **Giữ cấu trúc nguồn:** Mở bằng `openpyxl.load_workbook(src)` (không tạo workbook mới làm mất sheet/công thức gốc); ghi số đúng kiểu `int`/`float`.
2. **Tính lại rồi mới kiểm:** Công thức dùng `,` và `.` (`=SUM(B2:B10)`); chạy LibreOffice tính lại trước khi kiểm giá trị cache bằng `data_only=True` và quét lỗi công thức trên **mọi sheet**, rồi mới `cp /tmp/result.xlsx /app/output/result.xlsx`.
