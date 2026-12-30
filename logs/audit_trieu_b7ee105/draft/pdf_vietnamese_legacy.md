# Skill: `pdf_vietnamese_legacy` — PDF/DOCX/TXT & Mã Việt Cũ (Draft R2)

Đọc **`PageReader`** trước; chỉ `inspect_image(path, page=N)` cho trang scan `< 50` ký tự/vùng rủi ro.

```python
import os, subprocess, unicodedata as ud, xml.etree.ElementTree as ET, zipfile

TCVN3_SRC = "µ¸¶·¹¨»¾¼½Æ©ÇÊÈÉË®ÌÐÎÏÑªÒÕÓÔÖ×ÝØÜÞßãáâä«åèæçé¬êíëìîïóñòô\xadõøö÷ùúýûüþ¡¢£¤¥¦§"
TCVN3_DST = "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵĂÂÊÔƠƯĐ"
TCVN3_MAP = str.maketrans(dict(zip(TCVN3_SRC, TCVN3_DST)))

def strip_vi(s: str) -> str:
    n = ud.normalize("NFD", str(s or "").strip()).replace("Đ", "D").replace("đ", "d")
    return "".join(c for c in n if ud.category(c) != "Mn").lower()

def decode_legacy(raw: bytes, encoding: str = "tcvn3", hex_table: dict[int, str] | None = None) -> str:
    if hex_table: return ud.normalize("NFC", "".join(hex_table.get(b, chr(b)) for b in raw))
    if encoding == "tcvn3": return ud.normalize("NFC", raw.decode("latin-1").translate(TCVN3_MAP))
    if encoding in ("utf-8-sig", "utf-8", "cp1258"): return ud.normalize("NFC", raw.decode(encoding))
    raise ValueError(f"Unsupported encoding: {encoding}")

def batch_extract_dir(root: str, out: str = "/tmp/extract", timeout: int = 20) -> list[dict]:
    rows = []
    for dp, _, fns in os.walk(root):
        for fn in sorted(fns):
            p, ext = os.path.join(dp, fn), os.path.splitext(fn)[1].lower()
            if ext not in (".pdf", ".docx", ".txt", ".csv", ".json", ".md"): continue
            tp = os.path.join(out, os.path.relpath(p, root) + ".txt")
            os.makedirs(os.path.dirname(tp), exist_ok=True)
            txt, rc, err = "", 0, ""
            try:
                if ext == ".pdf":
                    r = subprocess.run(["pdftotext", "-layout", p, "-"], capture_output=True, text=True, timeout=timeout)
                    txt, rc = r.stdout or "", r.returncode
                elif ext == ".docx":
                    with zipfile.ZipFile(p) as z: txt = " ".join(ET.fromstring(z.read("word/document.xml")).itertext())
                else: txt = open(p, encoding="utf-8-sig", errors="replace").read()
                open(tp, "w", encoding="utf-8").write(txt)
            except Exception as e: rc, err = -1, f"{type(e).__name__}: {e}"
            rows.append({"path": p, "txt": tp, "rc": rc, "err": err, "chars": len(txt.strip()), "needs_vision": ext == ".pdf" and (rc != 0 or len(txt.strip()) < 50)})
    return rows
```

Chuẩn **NFC**; so khớp không dấu dùng `strip_vi()` cả 2 vế. Đã có `PageReader` → lọc + `assert` + ghi `/app/output/` trong **1 script**.
