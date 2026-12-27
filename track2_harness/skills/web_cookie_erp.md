# Skill: `web_cookie_erp` — Cookie & Phân Trang

Offline (cấm `pip install`/`apt-get`): stdlib, gửi `Cookie` đúng origin nội bộ.

```python
from html.parser import HTMLParser
from urllib import parse as up, request as rq
H, BASE = {"Cookie": open("/app/.session").read().strip()}, "http://shop.local:8080"
def get_html(p):
  return rq.urlopen(rq.Request(p if p.startswith("http") else BASE+p, headers=H), timeout=15).read().decode("utf-8","replace")
def post_form(p, d):
  return rq.urlopen(rq.Request(BASE+p, up.urlencode(d).encode(), H, method="POST"), timeout=15).status
class PageParser(HTMLParser):
  def __init__(self):
    super().__init__()
    self.headers, self.rows, self.links, self.forms, self.next_link = [], [], [], [], None
    self._th = False; self._r = self._c = self._a = None; self._tg = []
  def handle_starttag(self, t, a):
    d = dict(a)
    if t=="a" and d.get("href"): self.links.append(d["href"]); self._a = [d["href"],""]
    elif t=="form": self.forms.append((d.get("method","GET").upper(), d.get("action","")))
    elif t=="thead": self._th = True
    elif t=="tr": self._r, self._tg = [], []
    elif t in ("td","th") and self._r is not None: self._c = []; self._tg.append((t, d.get("scope","").lower()))
  def handle_data(self, d):
    if self._c is not None: self._c.append(d)
    if self._a: self._a[1] += d
  def handle_endtag(self, t):
    if t=="a" and self._a:
      if any(k in self._a[1].lower() for k in ("next","tiếp","»")): self.next_link = self._a[0]
      self._a = None
    elif t=="thead": self._th = False
    elif t in ("td","th") and self._c is not None: self._r.append(" ".join("".join(self._c).split())); self._c = None
    elif t=="tr" and self._r:
      (self.headers if self._th or all(g=="th" and s!="row" for g,s in self._tg) else self.rows).append(self._r); self._r = None
def crawl_unique(tpl, key_col=0, max_pages=50):
  seen, vis, out, cur, p = set(), set(), [], tpl.format(page=1) if "{page}" in tpl else tpl, 1
  while cur and cur not in vis and p <= max_pages:
    vis.add(cur); pp, add = PageParser(), 0; pp.feed(get_html(cur))
    for r in pp.rows:
      if len(r)>key_col and r[key_col] and r[key_col] not in seen: seen.add(r[key_col]); out.append(r); add += 1
    cur = up.urljoin(cur, pp.next_link) if pp.next_link else (tpl.format(page=p+1) if "{page}" in tpl and add else None); p += 1
  return out
```

1. Tải `/assets/app.js` kèm `Cookie`, regex `(/api/[^"']+)` hỗ trợ tìm URL; cấm đoán.
2. Đọc response (`total`/`nextOffset`, HTML `Next`), khớp 100%; thiếu `KHONG_DU_DU_LIEU`; `/tmp/work_notes.json`; `in_reply_to`; `g=0`.
