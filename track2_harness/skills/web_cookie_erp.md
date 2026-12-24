# Skill: `web_cookie_erp` — HTTP Session Cookie, Pagination & Webmail (Stdlib-First)

`track2-env-base` thường **không cài sẵn `requests`/`bs4`**. Dùng Python stdlib để không mất lượt `pip install` và **không bao giờ in toàn bộ HTML thô ra stdout**.

```python
import html.parser, json, re, urllib.parse, urllib.request

COOKIE = open("/app/.session", encoding="utf-8").read().strip()
BASE = "http://shop.local:8080"  # đổi sang mail.local / erp.local theo đề bài

def get_html(path: str) -> str:
    req = urllib.request.Request(BASE + path, headers={"Cookie": COOKIE})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8", errors="replace")

def post_form(path: str, data: dict[str, str]) -> int:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=body, method="POST",
        headers={"Cookie": COOKIE, "Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status

def fetch_all_pages(path_tpl: str, max_pages: int = 20) -> list[str]:
    pages = []
    for p in range(1, max_pages + 1):
        html = get_html(path_tpl.format(page=p))
        if not html.strip() or (pages and html == pages[-1]):
            break
        pages.append(html)
    return pages
```

Lưu ý an toàn:
1. Chỉ in tóm tắt (số dòng, bảng cột cần xem), **không** `print(html)`; lưu HTML/JSON tạm vào `/tmp/` rồi lọc bằng Python.
2. Luôn kiểm tra **phân trang (`pagination`)** (ví dụ `?page=2`, nút *Next*) để không bỏ sót đơn hàng/email.
3. Khi trả lời email trên **`mail.local`**: giữ đúng `in_reply_to` (mã luồng thư), đúng người nhận (`to`/`cc`) và đúng tiêu đề `Re: ...`.
4. Với bài **tra cứu (read-only)** hoặc đề cấm sửa DB: tuyệt đối không gọi `POST`; với bài duyệt/xử lý, chỉ `POST` cho bản ghi hợp lệ theo quy chế.
