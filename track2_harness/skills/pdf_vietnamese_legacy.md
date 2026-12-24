# Skill: `pdf_vietnamese_legacy` — Đọc PDF & Chuyển Bảng Mã Việt Cũ (TCVN3/VNI/VISCII/CP1258)

Thực tế có nhiều PDF chứa ảnh nhúng/scan: ưu tiên `pdftotext` trước, nếu rỗng hoặc thiếu nội dung ảnh thì chuyển ngay sang `inspect_image(path=..., page=P)`.

```bash
# 1) Đọc PDF text nhanh (giữ bố cục bảng bằng -layout)
pdftotext -layout /app/files/policy.pdf /tmp/policy.txt
wc -c /tmp/policy.txt  # Nếu < 50 byte => PDF scan ảnh -> gọi inspect_image(path=..., page=1)!
```

```python
# 2) Chuyển mã UTF-8 / TCVN3 / CP1258 / hex_table về UTF-8 NFC (KHÔNG để cp1258 nuốt TCVN3!)
import unicodedata

TCVN3_SRC = "µ¸¶·¹¨»¾¼½Æ©ÇÊÈÉË®ÌÐÎÏÑªÒÕÓÔÖ×ÝØÜÞßãáâä«åèæçé¬êíëìîïóñòô­õøö÷ùúýûüþ¡¢£¤¥¦§"
TCVN3_DST = "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵĂÂÊÔƠƯĐ"
TCVN3_MAP = str.maketrans(dict(zip(TCVN3_SRC, TCVN3_DST)))

def decode_legacy(raw: bytes, encoding: str = "tcvn3", hex_table: dict[int, str] | None = None) -> str:
    if hex_table:  # Ưu tiên bảng ánh xạ hex nếu đề bài cung cấp trực tiếp
        return unicodedata.normalize("NFC", "".join(hex_table.get(b, chr(b)) for b in raw))
    if encoding in ("auto", "utf-8"):
        try:
            return unicodedata.normalize("NFC", raw.decode("utf-8-sig"))
        except UnicodeDecodeError:
            if encoding == "utf-8":
                raise
    if encoding == "cp1258":  # Chọn tường minh vì cp1258 decode được gần mọi byte 1-byte
        return unicodedata.normalize("NFC", raw.decode("cp1258"))
    return unicodedata.normalize("NFC", raw.decode("latin-1").translate(TCVN3_MAP))
```

Lưu ý an toàn:
1. **Cảnh báo `cp1258`:** KHÔNG thử `cp1258` trước `TCVN3_MAP` vì `cp1258` giải mã được hầu hết byte `0x00..0xFF` mà không báo lỗi, làm `TCVN3_MAP` thành dead code. Luôn chọn rõ `encoding="tcvn3"` hoặc `"cp1258"` sau khi kiểm 5 dòng đầu!
2. Nhận diện: VNI-Windows có dấu số sau nguyên âm (`aù`, `oâ`, `ñ`); TCVN3 có ký tự lạ (`TiÕng ViÖt`); nếu đề kèm bảng hex/VISCII thì nạp vào `hex_table`.
3. Luôn chuẩn hóa **Unicode NFC** (`unicodedata.normalize("NFC", text)`), không sửa file gốc, ghi kết quả sạch vào `/app/output/`.
4. Với PDF dài, dùng `grep -n -i` tìm điều khoản trong `/tmp/policy.txt` thay vì in toàn bộ ra stdout.
