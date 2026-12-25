# Skill: `excel_libreoffice` — Đọc/Ghi `.xlsx` & Tính Lại Công Thức Bằng LibreOffice

Verifier chấm Excel qua **LibreOffice**. Container offline (cấm `pip install`/`apt-get`): chỉ dùng `openpyxl` nếu có sẵn, không thì dùng stdlib (`zipfile` + `xml.etree`), tránh làm hỏng công thức/sheet.

```python
# 1) Đọc nhanh bảng tính bằng Python stdlib (không cần openpyxl)
import xml.etree.ElementTree as ET, zipfile

def read_xlsx_sheet1(path: str) -> list[list[str]]:
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.findall(".//s:t", ns)) for si in root.findall("s:si", ns)]
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        rows = []
        for row in sheet.findall(".//s:row", ns):
            vals = []
            for c in row.findall("s:c", ns):
                t = c.attrib.get("t")
                if t == "inlineStr":
                    vals.append("".join(el.text or "" for el in c.findall(".//s:t", ns)))
                else:
                    v = c.find("s:v", ns)
                    txt = v.text if v is not None else ""
                    vals.append(shared[int(txt)] if t == "s" and txt else txt)
            rows.append(vals)
        return rows
```

```bash
# 2) Ghi .xlsx offline: chỉ dùng openpyxl nếu có sẵn (`python3 -c "import openpyxl"`), không thì sửa XML bằng stdlib.
# Ép LibreOffice tính lại công thức và kiểm lỗi:
libreoffice --headless --convert-to xlsx --outdir /tmp /app/output/result.xlsx
# --convert-to csv chỉ xuất sheet 1; nhiều sheet đọc /tmp/result.xlsx bằng openpyxl hoặc zipfile+xml.etree
libreoffice --headless --convert-to csv --outdir /tmp /tmp/result.xlsx
grep -E "#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)" /tmp/result.csv || echo "NO_FORMULA_ERRORS"
# Sạch lỗi rồi mới cp /tmp/result.xlsx /app/output/result.xlsx
```

Lưu ý:
1. Chỉ sửa **đúng ô, đúng sheet**; không xóa tiêu đề hay đổi tên sheet.
2. Công thức chuẩn (dấu `,` ngăn đối số, `.` thập phân: `=SUM(B2:B10)`).
3. Cần *cached value* thì luôn chạy `libreoffice --headless` kiểm sạch `#REF!/#VALUE!`.
4. Kiểm đường dẫn `/app/output/` trước khi gọi `finish_task`.
