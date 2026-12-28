# web_cookie_erp
```python
import html,json as J,os,re
from urllib import parse as up,request as rq
H,BASE={"Cookie":open("/app/.session").read().strip()},"http://shop.local:8080"
ORG,F=up.urlsplit(BASE)[:2],re.I|re.S
_ok=lambda u:up.urlsplit(u)[:2]==ORG
class _NoX(rq.HTTPRedirectHandler):
  def redirect_request(s,*a):
    if _ok(a[-1]): return super().redirect_request(*a)
    raise ValueError("x")
OP=rq.build_opener(_NoX)
def _op(p,d=None): u=up.urljoin(BASE,p); return OP.open(rq.Request(u,None if d is None else up.urlencode(d).encode(),H if _ok(u) else {}),timeout=15)
def get_html(p): return _op(p).read().decode("utf8","replace")
def post_once(p,d,N="/tmp/post.json"):
  k,s=p+J.dumps(d,sort_keys=True),J.load(open(N)) if os.path.exists(N) else {}
  if k in s: return "SKIP_DUP" if s[k]=="ok" else "CHECK_GET"
  def sv(v): s[k]=v; open(N+".t","w").write(J.dumps(s)); os.replace(N+".t",N)
  sv("pending")
  try: r=_op(p,d).status; sv("ok"); return r
  except Exception: sv("unknown"); raise
def crawl_json(p,lim=50,mx=50):
  o,off,v,u=[],0,set(),p
  for _ in range(mx):
    q=u if u!=p or "offset=" in u else f"{p}{'&?'['?' not in p]}offset={off}&limit={lim}"
    if q in v: break
    v.add(q); d=J.loads(get_html(q))
    if type(d)==list: return o+d
    it=next((x for x in d.values() if type(x)==list),[])
    if not it: break
    g=d.get; o+=it; nx=g("nextOffset"); mv=nx not in(None,off); off=nx if mv else off+len(it)
    u=g("next") or (p if mv or g("hasMore") or len(o)<(g("total") or 0) else "")
    if not u: break
  return o
_t=lambda x:" ".join(html.unescape(re.sub("<.*?>"," ",x)).split())
class PageParser:
  def feed(s,h):
    s.headers,s.rows,fa,rs=[],[],re.findall,re.search
    s.next_link=next((u for u,x in fa(r'<a[^>]+href=.([^"\'>]+).[^>]*>(.*?)</a>',h,F) if rs("next|tiếp|»",_t(x),2)),None)
    for tr in fa(r"<tr[^>]*>(.*?)</tr>",h,F):
      cs=fa(r"<(t[dh])([^>]*)>(.*?)</\1>",tr,F)
      if cs: (s.headers if all(g[1] in "hH" and not rs(r"scope=\W?row",a,2) for g,a,_ in cs) else s.rows).append([_t(x) for _,_,x in cs])
def crawl_unique(tpl,key_col=0,max_pages=50):
  seen,v,o,c=set(),set(),[],tpl.format(page=1)
  for p in range(1,max_pages+1):
    if not c or c in v: break
    v.add(c); pp,a=PageParser(),0; pp.feed(get_html(c))
    for r in pp.rows:
      k=r[key_col] if len(r)>key_col else ""
      if k and k not in seen: seen.add(k); o.append(r); a+=1
    c=up.urljoin(c,pp.next_link) if pp.next_link else tpl.format(page=p+1) if a and "{page}" in tpl else ""
  return o
```
`/assets/app.js` khớp 100% `nextOffset` `KHONG_DU_DU_LIEU` `g=0` `in_reply_to`.
