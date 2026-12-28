# Skill: `excel_libreoffice` — `.xlsx` & LibreOffice

Offline: `openpyxl` (`/tmp/.vnpt_pylibs`) hoặc stdlib (`zipfile`+`xml.etree`).

```python
import xml.etree.ElementTree as ET, zipfile

def _col_idx(ref: str) -> int:
  n = 0
  for ch in ref:
    if ch.isalpha(): n = n * 26 + ord(ch.upper()) - 64
    else: break
  return max(0, n - 1)

def read_xlsx_sheet(path: str, sheet_index: int = 1) -> list[list[str]]:
  S, R = "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
  ns = {"s": S}
  with zipfile.ZipFile(path) as z:
    nm = set(z.namelist())
    if "xl/workbook.xml" in nm and "xl/_rels/workbook.xml.rels" in nm:
      sh = ET.fromstring(z.read("xl/workbook.xml")).findall(".//s:sheets/s:sheet", ns)
      if not (1 <= sheet_index <= len(sh)): raise IndexError(sheet_index)
      rid = sh[sheet_index - 1].attrib.get(f"{{{R}}}id")
      rel = next((e for e in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")) if e.attrib.get("Id") == rid), None)
      if rel is None or rel.attrib.get("TargetMode") == "External": raise ValueError(rid)
      t = rel.attrib["Target"].lstrip("/"); sxml = t if t.startswith("xl/") else f"xl/{t}"
    else: sxml = f"xl/worksheets/sheet{sheet_index}.xml"
    ss = ["".join(t.text or "" for t in si.findall(".//s:t", ns)) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("s:si", ns)] if "xl/sharedStrings.xml" in nm else []
    out = []
    for row in ET.fromstring(z.read(sxml)).findall(".//s:row", ns):
      rn = int(row.attrib["r"]) if row.attrib.get("r", "").isdigit() else len(out) + 1
      while len(out) < rn - 1: out.append([])
      vals = []
      for c in row.findall("s:c", ns):
        ci = _col_idx(c.attrib["r"]) if c.attrib.get("r") else len(vals)
        if ci >= len(vals): vals.extend([""] * (ci - len(vals) + 1))
        ct = c.attrib.get("t")
        if ct == "inlineStr": vals[ci] = "".join(el.text or "" for el in c.findall(".//s:t", ns))
        else: v = c.find("s:v", ns); tx = v.text if v is not None else ""; vals[ci] = ss[int(tx)] if ct == "s" and tx else tx
      out.append(vals)
    return out
```

```bash
libreoffice --headless --convert-to xlsx --outdir /tmp /app/output/result.xlsx
libreoffice --headless --convert-to 'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1' --outdir /tmp /tmp/result.xlsx
grep -E "#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)" /tmp/result-*.csv || echo "NO_FORMULA_ERRORS"
```
1. Giữ sheet/công thức gốc, ghi số `int`/`float`; sạch lỗi mới `cp`.
