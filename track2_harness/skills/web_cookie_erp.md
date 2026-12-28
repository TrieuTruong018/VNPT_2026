# Skill: `web_cookie_erp` — `webdoc` & Diệt `http_404`

Dùng **`webdoc`** (`/tmp/.vnpt_web`: tự gửi `Cookie`, phân trang `rows()`, xác nhận 2 bước & chống trùng `send()`).

```python
from webdoc import get, rows, send

# home = get("http://shop.local:8080/")  # xem home.links, list(home.forms)
# items = list(rows("http://shop.local:8080/orders"))  # đủ mọi trang

def crawl_json(url: str, limit: int = 50, max_pages: int = 50) -> list[dict]:
    out, off, seen, cur = [], 0, set(), url
    for _ in range(max_pages):
        q = cur if (cur != url or "offset=" in cur) else f"{url}{'&' if '?' in url else '?'}offset={off}&limit={limit}"
        if q in seen: break
        seen.add(q)
        r = get(q)
        if r.status == 404: break
        d = r.json
        if isinstance(d, list): return out + d
        it = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else []
        if not it: break
        out.extend(it)
        nx = d.get("nextOffset"); mv = nx is not None and nx != off
        off = nx if mv else off + len(it)
        cur = d.get("next") or (url if (mv or d.get("hasMore") or len(out) < int(d.get("total") or 0)) else "")
        if not cur: break
    return out
```

1. **Diệt lặp `http_404`:** URL `404` chỉ thử 1 lần; lấy link thật từ `home.links`, `forms`, `[API thật]`, hoặc `get(".../assets/app.js")`. `401/403` là lỗi `Cookie` (dùng `webdoc` đúng origin), không phải sai URL.
2. **Đủ dữ liệu & chống trùng (`g=0`):** Đảm bảo khớp 100% `total`, thiếu trả `KHONG_DU_DU_LIEU`; ghi bằng `send(url, data, method="POST")`; mail đúng `recipient`/`in_reply_to`.
