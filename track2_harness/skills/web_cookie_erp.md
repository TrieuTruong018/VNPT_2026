# Skill: `web_cookie_erp` — Cookie, HTML & Phân Trang (Stdlib)

Container offline (không `requests`/`bs4`): dùng stdlib, cấm `pip install`/`apt-get`, không in HTML thô.

```python
from html.parser import HTMLParser
import urllib.parse, urllib.request

COOKIE = open("/app/.session", encoding="utf-8").read().strip()
BASE = "http://shop.local:8080"  # đổi mail.local / erp.local

def get_html(path):
    with urllib.request.urlopen(urllib.request.Request(BASE + path, headers={"Cookie": COOKIE}), timeout=15) as r:
        return r.read().decode("utf-8", errors="replace")

def post_form(path, data):
    req = urllib.request.Request(BASE + path, data=urllib.parse.urlencode(data).encode(), method="POST",
        headers={"Cookie": COOKIE, "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=15) as r: return r.status

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.links, self.forms, self._r, self._c = [], [], [], None, None
    def handle_starttag(self, t, a):
        d = dict(a)
        if t == "a" and d.get("href"): self.links.append(d["href"])
        elif t == "form": self.forms.append((d.get("method", "GET").upper(), d.get("action", "")))
        elif t == "tr": self._r = []
        elif t in ("td", "th") and self._r is not None: self._c = []
    def handle_data(self, d):
        if self._c is not None: self._c.append(d)
    def handle_endtag(self, t):
        if t in ("td", "th") and self._c is not None:
            self._r.append(" ".join("".join(self._c).split())); self._c = None
        elif t == "tr" and self._r: self.rows.append(self._r); self._r = None

def crawl_unique(path_tpl, key_col=0, max_pages=50):
    seen_ids, out = set(), []
    for p in range(1, max_pages + 1):
        pp, add = PageParser(), 0; pp.feed(get_html(path_tpl.format(page=p)))
        for row in pp.rows:
            if len(row) <= key_col or not row[key_col] or row[key_col] in seen_ids: continue
            seen_ids.add(row[key_col]); out.append(row); add += 1
        if not add: break  # dừng khi không còn ID mới
    return out
```

1. **Không đoán URL:** bóc `<a href>`/`<form action>` (`pp.links`, `pp.forms`) trước khi `GET`/`POST`.
2. **Parse theo `<tr>` bằng `html.parser`:** cấm `re.findall` rời cột rồi `zip()`, cấm hardcode `<table>`.
3. **Dedup theo ID (`seen_ids`)** khi phân trang; dừng khi trang mới không có ID mới.
4. Lưu `/tmp/` lọc Python; mail giữ `in_reply_to`, `to`/`cc`, `Re: ...`; read-only cấm `POST`.
