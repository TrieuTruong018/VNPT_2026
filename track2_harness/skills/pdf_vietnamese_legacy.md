# Skill: `pdf_vietnamese_legacy` — Đọc Hàng Loạt PDF/DOCX/TXT & Mã Việt Cũ

Nhiều tài liệu: viết **1 script Python duy nhất** quét toàn thư mục + xử lý + in **1 bảng tóm tắt** (chỉ gọi `inspect_image` cho PDF scan `< 50` byte).

```bash
pdftotext -layout /app/files/policy.pdf /tmp/policy.txt
wc -c /tmp/policy.txt  # < 50 byte => PDF scan ảnh -> inspect_image(path=..., page=1)
```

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

def batch_extract_dir(root: str) -> list[dict]:
    """1 script quét toàn bộ PDF/TXT/CSV/DOCX, gắn cờ needs_vision cho PDF scan."""
    rows = []
    for dp, _, fns in os.walk(root):
        for fn in sorted(fns):
            p, ext = os.path.join(dp, fn), os.path.splitext(fn)[1].lower()
            txt = ""
            if ext == ".pdf":
                r = subprocess.run(["pdftotext", "-layout", p, "-"], capture_output=True, text=True)
                txt = r.stdout or ""
            elif ext == ".docx":
                with zipfile.ZipFile(p) as z:
                    txt = " ".join(ET.fromstring(z.read("word/document.xml")).itertext())
            elif ext in (".txt", ".csv", ".json", ".md"):
                txt = open(p, encoding="utf-8-sig", errors="replace").read()
            else:
                continue
            rows.append({"path": p, "chars": len(txt.strip()), "needs_vision": ext == ".pdf" and len(txt.strip()) < 50, "preview": " ".join(txt.split())[:120]})
    return rows
```

1. Chuẩn hóa **Unicode NFC**; khi xử lý batch chọn đúng bảng mã từng file (`tcvn3`/`cp1258`/`utf-8-sig`/`hex_table`), không sửa file gốc.
2. Lưu kết quả `batch_extract_dir` vào `/tmp/work_notes.json` rồi in bảng tóm tắt 1 lần; **kiểm chứng công thức quy ước PDF trên 1–2 mẫu nhỏ** trước khi tính toàn bộ.
