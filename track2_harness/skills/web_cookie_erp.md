# Skill: `web_cookie_erp`

```python
import json, os, re
from html.parser import HTMLParser
from urllib import parse as up, request as rq
H, BASE = {"Cookie": open("/app/.session").read().strip()}, "http://shop.local:8080"
ORG = up.urlsplit(BASE)[:2]
def _req(p, d=None):
  u = up.urljoin(BASE, p); b = None if d is None else up.urlencode(d).encode()
  return rq.Request(u, b, H if up.urlsplit(u)[:2]==ORG else {})
def get_html(p): return rq.urlopen(_req(p), timeout=15).read().decode(errors="replace")
def post_once(p, d, N="/tmp/posted.json"):
  k, s = p+json.dumps(d, sort_keys=True), json.load(open(N)) if os.path.exists(N) else []
  if k in s: return "SKIP_DUP"
  r = rq.urlopen(_req(p, d), timeout=15).status; json.dump(s+[k], open(N,"w")); return r
def shown_total(h):
  m = re.search(r"(\d[\d.,]*)\s*(?:kết quả|bản ghi|result|record)", h, re.I)
  return m and int(re.sub(r"\D","",m[1]))
class PageParser(HTMLParser):
  def __init__(self):
    super().__init__(); self.headers, self.rows, self.next_link = [], [], None
    self._r = self._c = self._a = None; self._h = True
  def handle_starttag(self, t, a):
    d = dict(a)
    if t=="a" and d.get("href"): self._a = [d["href"],""]
    elif t=="tr": self._r, self._h = [], True
    elif t in ("td","th") and self._r is not None: self._c = []; self._h &= t=="th" and d.get("scope")!="row"
  def handle_data(self, d):
    if self._c is not None: self._c.append(d)
    if self._a: self._a[1] += d
  def handle_endtag(self, t):
    if t=="a" and self._a:
      if re.search("next|tiếp|»", self._a[1], re.I): self.next_link = self._a[0]
      self._a = None
    elif t in ("td","th") and self._c is not None: self._r.append(" ".join("".join(self._c).split())); self._c = None
    elif t=="tr" and self._r: (self.headers if self._h else self.rows).append(self._r); self._r = None
def crawl_unique(tpl, key_col=0, max_pages=50):
  seen, v, o, c, p = set(), set(), [], tpl.format(page=1) if "{page}" in tpl else tpl, 1
  while c and c not in v and p <= max_pages:
    v.add(c); pp, a = PageParser(), 0; pp.feed(get_html(c))
    for r in pp.rows:
      k = r[key_col] if len(r)>key_col else ""
      if k and k not in seen: seen.add(k); o.append(r); a += 1
    c = up.urljoin(c, pp.next_link) if pp.next_link else (tpl.format(page=p+1) if "{page}" in tpl and a else None); p += 1
  return o
```

1. `/assets/app.js` + `(/api/[^"']+)` tìm URL; `crawl_unique` khớp 100% `shown_total`/`total` (`nextOffset`), thiếu: `KHONG_DU_DU_LIEU`.
2. `Cookie` chỉ cùng origin `BASE`; `post_once` (`g=0`, timeout: GET kiểm); mail `in_reply_to`.
