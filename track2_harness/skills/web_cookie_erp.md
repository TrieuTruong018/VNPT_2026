# Skill: `web_cookie_erp` — Cookie & HTML

Offline (cấm `pip install`/`apt-get`): stdlib, không in HTML thô.

```python
from html.parser import HTMLParser
from urllib import parse, request

CK = open("/app/.session", encoding="utf-8").read().strip()
BASE = "http://shop.local:8080"  # mail.local / erp.local

def get_html(p):
    with request.urlopen(request.Request(BASE + p, headers={"Cookie": CK}), timeout=15) as r:
        return r.read().decode("utf-8", "replace")

def post_form(p, data):
    h = {"Cookie": CK, "Content-Type": "application/x-www-form-urlencoded"}
    with request.urlopen(request.Request(BASE + p, parse.urlencode(data).encode(), h, method="POST"), timeout=15) as r:
        return r.status

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headers, self.rows, self.links, self.forms = [], [], [], []
        self._th = False; self._r = self._c = None; self._tg = []
    def handle_starttag(self, t, a):
        d = dict(a)
        if t == "a" and d.get("href"): self.links.append(d["href"])
        elif t == "form": self.forms.append((d.get("method", "GET").upper(), d.get("action", "")))
        elif t == "thead": self._th = True
        elif t == "tr": self._r, self._tg = [], []
        elif t in ("td", "th") and self._r is not None:
            self._c = []; self._tg.append((t, d.get("scope", "").lower()))
    def handle_data(self, d):
        if self._c is not None: self._c.append(d)
    def handle_endtag(self, t):
        if t == "thead": self._th = False
        elif t in ("td", "th") and self._c is not None:
            self._r.append(" ".join("".join(self._c).split())); self._c = None
        elif t == "tr" and self._r:
            (self.headers if self._th or all(tg == "th" and sc != "row" for tg, sc in self._tg) else self.rows).append(self._r)
            self._r = None

def crawl_unique(tpl, key_col=0, max_pages=50):
    seen_ids, out = set(), []
    for p in range(1, max_pages + 1):
        pp, add = PageParser(), 0; pp.feed(get_html(tpl.format(page=p)))
        for row in pp.rows:
            k = row[key_col] if len(row) > key_col else ""
            if not k or k in seen_ids: continue
            seen_ids.add(k); out.append(row); add += 1
        if not add: break
    return out
```

1. Đọc HTML trước lấy `pp.links`/`pp.forms` & đối chiếu tổng bản ghi giao diện khớp 100% `len(rows)`; thiếu trường trả `KHONG_DU_DU_LIEU` (không bịa).
2. Gom `GET` 1 script; tách `POST` (cấm re-POST `g=0`, read-only cấm `POST`); mail giữ `in_reply_to`/`Re:`.
