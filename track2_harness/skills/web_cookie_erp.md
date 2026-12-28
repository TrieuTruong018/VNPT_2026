# Skill: `web_cookie_erp` — Cookie & Phân Trang

Stdlib; `Cookie` chỉ origin nội bộ.

```python
import json, os, re
from html.parser import HTMLParser
from urllib import parse as up, request as rq
H, BASE = {"Cookie": open("/app/.session").read().strip()}, "http://shop.local:8080"
def get_html(p):
  return rq.urlopen(rq.Request(up.urljoin(BASE, p), headers=H), timeout=15).read().decode(errors="replace")
def post_once(p, d, N="/tmp/posted.json"):
  k, s = p+json.dumps(d, sort_keys=True), json.load(open(N)) if os.path.exists(N) else []
  if k in s: return "SKIP_DUP"
  r = rq.urlopen(rq.Request(BASE+p, up.urlencode(d).encode(), H, method="POST"), timeout=15).status
  json.dump(s+[k], open(N,"w")); return r
def shown_total(h):
  m = re.search(r"(\d[\d.,]*)\s*(?:kết quả|bản ghi|result|record)", h, re.I)
  return m and int(re.sub(r"\D","",m[1]))
class PageParser(HTMLParser):
  def __init__(self):
    super().__init__()
    self.headers, self.rows, self.next_link = [], [], None
    self._r = self._c = self._a = None; self._hd = True
  def handle_starttag(self, t, a):
    d = dict(a)
    if t=="a" and d.get("href"): self._a = [d["href"],""]
    elif t=="tr": self._r, self._hd = [], True
    elif t in ("td","th") and self._r is not None:
      self._c = []; self._hd &= t=="th" and d.get("scope")!="row"
  def handle_data(self, d):
    if self._c is not None: self._c.append(d)
    if self._a: self._a[1] += d
  def handle_endtag(self, t):
    if t=="a" and self._a:
      if re.search("next|tiếp|»", self._a[1], re.I): self.next_link = self._a[0]
      self._a = None
    elif t in ("td","th") and self._c is not None: self._r.append(" ".join("".join(self._c).split())); self._c = None
    elif t=="tr" and self._r:
      (self.headers if self._hd else self.rows).append(self._r); self._r = None
def crawl_unique(tpl, key_col=0, max_pages=50):
  seen, vis, out, cur, p = set(), set(), [], tpl.format(page=1) if "{page}" in tpl else tpl, 1
  while cur and cur not in vis and p <= max_pages:
    vis.add(cur); pp, add = PageParser(), 0; pp.feed(get_html(cur))
    for r in pp.rows:
      k = (r+[""])[key_col]
      if k and k not in seen: seen.add(k); out.append(r); add += 1
    cur = up.urljoin(cur, pp.next_link) if pp.next_link else (tpl.format(page=p+1) if "{page}" in tpl and add else None); p += 1
  return out
```

1. `/assets/app.js` + regex `(/api/[^"']+)` tìm URL.
2. `len(crawl_unique(..))` khớp 100% `shown_total(html)`/`total` JSON (`nextOffset`); thiếu trường: `KHONG_DU_DU_LIEU`.
3. Ghi bằng `post_once` (`g=0`; timeout: GET kiểm trước); mail đúng `in_reply_to`.
