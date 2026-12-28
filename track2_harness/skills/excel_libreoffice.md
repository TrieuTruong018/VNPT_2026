# Skill: `excel_libreoffice` — Đọc/Ghi `.xlsx` & Tính Công Thức (LibreOffice)

Offline: dùng `openpyxl` nếu có, không thì stdlib (`zipfile` + `xml.etree`).

```python
import xml.etree.ElementTree as ET, zipfile

def read_xlsx_sheet(path: str, sheet_index: int = 1) -> list[list[str]]:
    S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns = {"s": S}
    with zipfile.ZipFile(path) as z:
        nm = set(z.namelist())
        if "xl/workbook.xml" in nm and "xl/_rels/workbook.xml.rels" in nm:
            sh = ET.fromstring(z.read("xl/workbook.xml")).findall(".//s:sheets/s:sheet", ns)
            if not (1 <= sheet_index <= len(sh)): raise IndexError(sheet_index)
            rid = sh[sheet_index - 1].attrib.get(f"{{{R}}}id")
            rel = next((e for e in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")) if e.attrib.get("Id") == rid), None)
            if rel is None or rel.attrib.get("TargetMode") == "External": raise ValueError(rid)
            t = rel.attrib["Target"].lstrip("/")
            sxml = t if t.startswith("xl/") else f"xl/{t}"
        else:
            sxml = f"xl/worksheets/sheet{sheet_index}.xml"
        ss = ["".join(t.text or "" for t in si.findall(".//s:t", ns))
              for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("s:si", ns)] if "xl/sharedStrings.xml" in nm else []
        out = []
        for row in ET.fromstring(z.read(sxml)).findall(".//s:row", ns):
            vals = []
            for c in row.findall("s:c", ns):
                ct = c.attrib.get("t")
                if ct == "inlineStr": vals.append("".join(el.text or "" for el in c.findall(".//s:t", ns)))
                else:
                    v = c.find("s:v", ns); txt = v.text if v is not None else ""
                    vals.append(ss[int(txt)] if ct == "s" and txt else txt)
            out.append(vals)
        return out
```

```bash
# Ép tính lại công thức & kiểm lỗi MỌI sheet (csv thường chỉ xuất sheet đầu, hỏng tiếng Việt):
libreoffice --headless --convert-to xlsx --outdir /tmp /app/output/result.xlsx
libreoffice --headless --convert-to 'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1' --outdir /tmp /tmp/result.xlsx
grep -E "#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)" /tmp/result-*.csv || echo "NO_FORMULA_ERRORS"
```

1. Gom đọc nhiều sheet vào **1 script Python**; sửa **đúng ô, đúng sheet**; công thức dùng `,` và `.` (`=SUM(B2:B10)`).
2. Sạch lỗi mới `cp /tmp/result.xlsx /app/output/result.xlsx`.
