# Skill: `excel_libreoffice` — Đọc/Ghi `.xlsx` & Tính Lại Công Thức Bằng LibreOffice

Verifier chấm bài Excel bằng cách mở lại file qua **LibreOffice**. Tránh ghi đè làm mất công thức, sheet khác hoặc định dạng; nếu container chưa cài `openpyxl`, đọc nhanh bằng `zipfile` + `xml.etree`.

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
# 2) Khi cần ghi .xlsx: ưu tiên openpyxl (giữ nguyên sheet/style), sau đó ép LibreOffice tính lại công thức
python3 -c "import openpyxl" 2>/dev/null || python3 -m pip install -q openpyxl
libreoffice --headless --convert-to xlsx --outdir /tmp /app/output/result.xlsx
# Lưu ý: --convert-to csv chỉ xuất sheet 1; nhiều sheet hãy dùng openpyxl(data_only=True) trên /tmp/result.xlsx
libreoffice --headless --convert-to csv --outdir /tmp /tmp/result.xlsx
grep -E "#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)" /tmp/result.csv || echo "NO_FORMULA_ERRORS"
# Nếu cần lưu cached value đã tính, kiểm tra sạch rồi mới cp /tmp/result.xlsx /app/output/result.xlsx
```

Lưu ý an toàn:
1. Chỉ sửa **đúng ô và đúng sheet** đề bài yêu cầu; không xóa hàng/cột tiêu đề hay đổi tên sheet.
2. Lưu công thức Excel chuẩn (dùng dấu `,` ngăn đối số, dấu `.` thập phân: `=SUM(B2:B10)`).
3. Nếu phải giữ giá trị đã tính (*cached value*), luôn chạy `libreoffice --headless` kiểm tra không có `#REF!/#VALUE!`.
4. Kiểm tra kỹ đường dẫn file kết quả trong `/app/output/` trước khi gọi `finish_task`.
