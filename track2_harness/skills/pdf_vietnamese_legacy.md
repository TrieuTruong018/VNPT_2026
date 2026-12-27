# Skill: `pdf_vietnamese_legacy` — Đọc PDF & Chuyển Bảng Mã Việt Cũ (TCVN3/CP1258/Hex)

Thực tế có nhiều PDF chứa ảnh nhúng/scan: ưu tiên `pdftotext` trước, nếu rỗng hoặc thiếu nội dung ảnh thì chuyển ngay sang `inspect_image(path=..., page=P)`.

```bash
# 1) Đọc PDF text nhanh (giữ bố cục bảng bằng -layout)
pdftotext -layout /app/files/policy.pdf /tmp/policy.txt
wc -c /tmp/policy.txt  # Nếu < 50 byte => PDF scan ảnh -> gọi inspect_image(path=..., page=1)!
```

```python
# 2) Chuyển mã TCVN3 / CP1258 / UTF-8 (+ hex_table nếu đề cấp bảng VNI/VISCII) về UTF-8 NFC
import unicodedata

TCVN3_SRC = "µ¸¶·¹¨»¾¼½Æ©ÇÊÈÉË®ÌÐÎÏÑªÒÕÓÔÖ×ÝØÜÞßãáâä«åèæçé¬êíëìîïóñòô\xadõøö÷ùúýûüþ¡¢£¤¥¦§"
TCVN3_DST = "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵĂÂÊÔƠƯĐ"
TCVN3_MAP = str.maketrans(dict(zip(TCVN3_SRC, TCVN3_DST)))

def decode_legacy(raw: bytes, encoding: str = "tcvn3", hex_table: dict[int, str] | None = None) -> str:
    if hex_table:  # Ưu tiên bảng ánh xạ hex nếu đề bài cung cấp trực tiếp
        return unicodedata.normalize("NFC", "".join(hex_table.get(b, chr(b)) for b in raw))
    if encoding == "tcvn3":
        return unicodedata.normalize("NFC", raw.decode("latin-1").translate(TCVN3_MAP))
    if encoding in ("utf-8-sig", "utf-8", "cp1258"):
        return unicodedata.normalize("NFC", raw.decode(encoding))
    raise ValueError(f"Unsupported encoding: {encoding}")
```

Lưu ý an toàn:
1. Nhận diện nhanh: VNI-Windows có dấu số sau nguyên âm (`aù`, `oâ`, `ñ`); TCVN3 có ký tự lạ (`TiÕng ViÖt`); nếu đề kèm bảng mã hex/VISCII hãy nạp vào `hex_table` để chuyển chính xác 100%.
2. Luôn chuẩn hóa **Unicode NFC** (`unicodedata.normalize("NFC", text)`) và in thử 5 dòng đầu để kiểm tra dấu tiếng Việt.
3. Không sửa file nguồn gốc; ghi kết quả UTF-8 sạch vào `/app/output/`.
4. Gom đọc nhiều file PDF/text và lọc từ `/tmp/*.txt` trong **1 script Python** (hoặc `grep -n -i`) thay vì lặp lại `cat`/`head`/`tail` in toàn bộ ra stdout.
