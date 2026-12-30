# Skill: `web_cookie_erp` — `webdoc` & Diệt `http_404`

Dùng **`webdoc`** (`/tmp/.vnpt_web`: tự gửi `Cookie`, KHÔNG `cat /app/.session`; `rows()`, xác nhận 2 bước & chống trùng `send()`).

```python
from webdoc import get, rows, send

# Đọc hộp thư/bảng + tải đính kèm xuống /tmp/ trong 1 script:
# for r in rows("http://mail.local:8080/"):
#     t = get(r["link"])
#     for _, u in t.links.items():
#         if u.lower().endswith((".pdf",".png",".jpg",".csv",".xlsx",".docx")):
#             open(f"/tmp/{u.rsplit('/',1)[-1]}", "wb").write(get(u).body)

def crawl_json(url: str, limit: int = 50, max_pages: int = 50, items_key: str | None = None) -> list[dict]:
    out, off, seen, cur = [], 0, set(), url
    for _ in range(max_pages):
        q = cur if (cur != url or "offset=" in cur) else f"{url}{'&' if '?' in url else '?'}offset={off}&limit={limit}"
        if q in seen: break
        seen.add(q)
        r = get(q)
        if r.status == 404: break
        if r.status >= 400: raise RuntimeError(f"HTTP {r.status}: {q}")
        d = r.json
        if isinstance(d, list): return out + d
        if not isinstance(d, dict): break
        it = d.get(items_key, []) if items_key else next((v for k, v in d.items() if isinstance(v, list) and k.lower() not in ("warnings", "errors")), [])
        if not isinstance(it, list) or not it: break
        out.extend(it)
        nx = d.get("nextOffset"); mv = nx is not None and nx != off
        off = nx if mv else off + len(it)
        cur = d.get("next") or (url if (mv or d.get("hasMore") or len(out) < int(d.get("total") or 0)) else "")
        if not cur: break
    return out
```

1. **Diệt `404` & `POST`:** `GET` `404` thử 1 lần, lấy link thật từ `t.links`/`t.forms`/`[API thật]`/`/assets/app.js`; `401/403` là lỗi `Cookie`. **`404` khi `POST` là thiếu ô ẩn** — gửi đủ `{**form, ...}` từ `t.forms`. Gửi **1 bản ghi thật** xác nhận `ĐÃ LƯU` rồi mới lặp (`g=0`).
2. **Thư & ảnh:** `"thư gốc"` là thư mở đầu (`recipient`/`in_reply_to`). Lưu ảnh/PDF xuống `/tmp/` trước `inspect_image`; khớp 100% `total`, thiếu trả `KHONG_DU_DU_LIEU`.
