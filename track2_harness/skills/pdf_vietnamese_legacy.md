# Skill: `pdf_vietnamese_legacy` — Đọc Hàng Loạt PDF/DOCX/TXT & Mã Việt Cũ

Viết **1 script Python** quét toàn thư mục + in 1 bảng tóm tắt (`pdftotext` `< 50` ký tự = PDF scan → `inspect_image(path, page=1)`).

```python
import os, subprocess, unicodedata, xml.etree.ElementTree as ET, zipfile

TCVN3_SRC = "µ¸¶·¹¨»¾¼½Æ©ÇÊÈÉË®ÌÐÎÏÑªÒÕÓÔÖ×ÝØÜÞßãáâä«åèæçé¬êíëìîïóñòô\xadõøö÷ùúýûüþ¡¢£¤¥¦§"
TCVN3_DST = "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵĂÂÊÔƠƯĐ"
TCVN3_MAP = str.maketrans(dict(zip(TCVN3_SRC, TCVN3_DST)))

def decode_legacy(raw: bytes, encoding: str = "tcvn3", hex_table: dict[int, str] | None = None) -> str:
    if hex_table:
        return unicodedata.normalize("NFC", "".join(hex_table.get(b, chr(b)) for b in raw))
    if encoding == "tcvn3":
        return unicodedata.normalize("NFC", raw.decode("latin-1").translate(TCVN3_MAP))
    if encoding in ("utf-8-sig", "utf-8", "cp1258"):
        return unicodedata.normalize("NFC", raw.decode(encoding))
    raise ValueError(f"Unsupported encoding: {encoding}")

def batch_extract_dir(root: str, out: str = "/tmp/extract") -> list[dict]:
    """Quét PDF/TXT/CSV/DOCX 1 lần, lưu text đầy đủ theo đường dẫn tương đối vào out."""
    rows = []
    os.makedirs(out, exist_ok=True)
    for dp, _, fns in os.walk(root):
        for fn in sorted(fns):
            p, ext = os.path.join(dp, fn), os.path.splitext(fn)[1].lower()
            if ext == ".pdf":
                txt = subprocess.run(["pdftotext", "-layout", p, "-"], capture_output=True, text=True).stdout or ""
            elif ext == ".docx":
                with zipfile.ZipFile(p) as z:
                    txt = " ".join(ET.fromstring(z.read("word/document.xml")).itertext())
            elif ext in (".txt", ".csv", ".json", ".md"):
                txt = open(p, encoding="utf-8-sig", errors="replace").read()
            else:
                continue
            tp = os.path.join(out, os.path.relpath(p, root).replace(os.sep, "__") + ".txt")
            open(tp, "w", encoding="utf-8").write(txt)
            rows.append({"path": p, "txt": tp, "chars": len(txt.strip()), "needs_vision": ext == ".pdf" and len(txt.strip()) < 50, "preview": " ".join(txt.split())[:120]})
    return rows
```

1. Chuẩn hóa **Unicode NFC**; chọn đúng bảng mã từng file (`tcvn3`/`cp1258`/`utf-8-sig`/`hex_table`), không sửa file gốc.
2. Lưu bảng kết quả vào `/tmp/work_notes.json`; kiểm thử công thức quy ước PDF trên 1–2 mẫu nhỏ trước khi chạy toàn bộ.
