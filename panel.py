"""
پنل تحت وب مدیر (جدا از ربات، روی همان دیتابیس)

اجرا:  uvicorn panel:app --host 0.0.0.0 --port $PORT
الزامی: DATABASE_URL ، ADMIN_PASSWORD (حداقل ۸ کاراکتر)
اختیاری: TRIAL_DAYS ، TZ_NAME ، PANEL_SECRET

پنل مستقیم روی تنظیمات گروه‌ها نمی‌نویسد؛ دستورها (فعال‌سازی، قطع اشتراک، پیام همگانی)
در جدول modir_commands ثبت می‌شوند و ربات هر چند ثانیه آن‌ها را اجرا می‌کند.
"""
import hashlib
import hmac
import json
import os
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
TRIAL_DAYS = int(os.environ.get("TRIAL_DAYS", "3") or 3)
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Asia/Tehran"))
SECRET = (
    os.environ.get("PANEL_SECRET")
    or hashlib.sha256((PASSWORD + os.environ.get("DATABASE_URL", "")).encode()).hexdigest()
).encode()
SESSION_SECONDS = 7 * 24 * 3600

pool = None
fails: dict = {}  # ip -> (تعداد، زمان آخرین تلاش)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=4)
    await pool.execute(
        """
        CREATE TABLE IF NOT EXISTS modir_chats (
            chat_id BIGINT PRIMARY KEY,
            data JSONB NOT NULL DEFAULT '{}'::jsonb
        );
        CREATE TABLE IF NOT EXISTS modir_commands (
            id BIGSERIAL PRIMARY KEY,
            kind TEXT NOT NULL,
            chat_id BIGINT,
            days INT,
            text TEXT,
            created TIMESTAMPTZ NOT NULL DEFAULT now(),
            done BOOLEAN NOT NULL DEFAULT FALSE,
            result TEXT
        );
        """
    )
    yield
    await pool.close()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


# ───────────────────────── احراز هویت ─────────────────────────
def sign(exp: int) -> str:
    return f"{exp}.{hmac.new(SECRET, str(exp).encode(), hashlib.sha256).hexdigest()}"


def valid(token: str) -> bool:
    try:
        exp, sig = token.split(".", 1)
        good = hmac.new(SECRET, exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > time.time()
    except (ValueError, AttributeError):
        return False


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")


def require_auth(request: Request, write: bool = False):
    if not valid(request.cookies.get("mp", "")):
        raise HTTPException(401, "login required")
    if write and request.headers.get("x-requested-with") != "panel":
        raise HTTPException(403, "bad request")


@app.post("/api/login")
async def login(request: Request):
    if len(PASSWORD) < 8:
        raise HTTPException(503, "ADMIN_PASSWORD تنظیم نشده یا کوتاه است (حداقل ۸ کاراکتر)")
    ip = client_ip(request)
    count, last = fails.get(ip, (0, 0))
    if count >= 5 and time.time() - last < 300:
        raise HTTPException(429, "تلاش زیاد؛ ۵ دقیقه بعد دوباره امتحان کنید")
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not hmac.compare_digest(str(body.get("password", "")).encode(), PASSWORD.encode()):
        fails[ip] = (count + 1, time.time())
        raise HTTPException(401, "رمز اشتباه است")
    fails.pop(ip, None)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        "mp",
        sign(int(time.time()) + SESSION_SECONDS),
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https",
    )
    return resp


@app.post("/api/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("mp")
    return resp


# ───────────────────────── داده‌ها ─────────────────────────
def parse(v):
    return datetime.fromisoformat(v) if v else None


@app.get("/api/overview")
async def overview(request: Request):
    require_auth(request)
    now = datetime.now(timezone.utc)
    rows = await pool.fetch("SELECT chat_id, data FROM modir_chats")
    groups, created, expiring = [], Counter(), Counter()
    counts = {"paid": 0, "trial": 0, "off": 0}
    for r in rows:
        s = json.loads(r["data"])
        paid, ts = parse(s.get("paid_until")), parse(s.get("trial_start"))
        ends = [d for d in (paid, ts + timedelta(days=TRIAL_DAYS) if ts else None) if d]
        until = max(ends) if ends else None
        if paid and paid > now:
            state = "paid"
        elif until and until > now:
            state = "trial"
        else:
            state = "off"
        counts[state] += 1
        if ts:
            created[ts.astimezone(TZ).date().isoformat()] += 1
        if state != "off" and until <= now + timedelta(days=7):
            expiring[max(0, (until - now).days)] += 1
        groups.append(
            {
                "id": str(r["chat_id"]),
                "title": s.get("title") or "",
                "state": state,
                "until": until.isoformat() if until else None,
                "paid_until": paid.isoformat() if paid else None,
                "lock": bool(s.get("lock_start")),
                "words": len(s.get("bad_words") or []),
            }
        )
    today = datetime.now(TZ).date()
    daily = []
    for i in range(13, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        daily.append({"d": d[5:], "n": created.get(d, 0)})
    cmds = await pool.fetch(
        "SELECT id, kind, chat_id, days, done, result, created FROM modir_commands "
        "ORDER BY id DESC LIMIT 8"
    )
    return {
        "counts": counts,
        "total": len(groups),
        "daily": daily,
        "expiring": [expiring.get(i, 0) for i in range(8)],
        "groups": groups,
        "commands": [
            {
                "id": c["id"],
                "kind": c["kind"],
                "chat_id": str(c["chat_id"]) if c["chat_id"] else "",
                "days": c["days"],
                "done": c["done"],
                "result": c["result"] or "",
                "created": c["created"].isoformat(),
            }
            for c in cmds
        ],
    }


async def queue(kind: str, chat_id=None, days=None, text=None):
    await pool.execute(
        "INSERT INTO modir_commands (kind, chat_id, days, text) VALUES ($1,$2,$3,$4)",
        kind, chat_id, days, text,
    )


async def known_chat(chat_id: int):
    if not await pool.fetchval("SELECT 1 FROM modir_chats WHERE chat_id=$1", chat_id):
        raise HTTPException(404, "گروه پیدا نشد")


@app.post("/api/activate")
async def api_activate(request: Request):
    require_auth(request, write=True)
    b = await request.json()
    try:
        cid, days = int(b["chat_id"]), int(b["days"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "داده‌ی نامعتبر")
    if not 1 <= days <= 3650:
        raise HTTPException(400, "تعداد روز نامعتبر")
    await known_chat(cid)
    await queue("activate", cid, days)
    return {"ok": True}


@app.post("/api/cut")
async def api_cut(request: Request):
    require_auth(request, write=True)
    b = await request.json()
    try:
        cid = int(b["chat_id"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "داده‌ی نامعتبر")
    await known_chat(cid)
    await queue("cut", cid)
    return {"ok": True}


@app.post("/api/broadcast")
async def api_broadcast(request: Request):
    require_auth(request, write=True)
    b = await request.json()
    text = str(b.get("text", "")).strip()
    if not text or len(text) > 3500:
        raise HTTPException(400, "متن خالی است یا بیش از حد طولانی است")
    await queue("broadcast", text=text)
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def index():
    return PAGE


@app.get("/healthz")
async def healthz():
    return {"ok": True}


PAGE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>پنل مدیر</title>
<style>
:root{--bg:#F6F7F4;--card:#fff;--ink:#10222B;--mute:#586A72;--line:#DDE3DF;--acc:#1F7A6D;--paid:#1F9D55;--trial:#D99A1E;--off:#D2493F;--soft:#F1F4F2}
@media (prefers-color-scheme:dark){:root{--bg:#0E1A20;--card:#15262F;--ink:#EAF1EE;--mute:#A9BAC1;--line:#294652;--soft:#1B303A}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:Tahoma,'Vazirmatn',sans-serif;line-height:1.8}
.wrap{max-width:1100px;margin:0 auto;padding:16px}
.top{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:16px}
h1{font-size:22px;margin:0}
h2{font-size:17px;margin:0 0 12px}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));margin-bottom:14px}
.grid2{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}
.num{font-size:30px;font-weight:700}
.mute{color:var(--mute);font-size:13px}
button{font-family:inherit;font-size:14px;min-height:40px;padding:6px 14px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
button.p{background:var(--acc);border-color:var(--acc);color:#fff}
button.d{color:var(--off);border-color:var(--off)}
button:disabled{opacity:.5}
input,textarea{width:100%;font-family:inherit;font-size:15px;padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
textarea{min-height:90px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.g{border-top:1px solid var(--line);padding:12px 0}
.g:first-child{border-top:0}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-left:6px}
.paid{background:var(--paid)}.trial{background:var(--trial)}.off{background:var(--off)}
.chips button.on{background:var(--acc);color:#fff;border-color:var(--acc)}
#login{max-width:360px;margin:15vh auto}
#msg{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:var(--ink);color:var(--bg);padding:10px 18px;border-radius:12px;display:none;z-index:9}
svg text{font-family:inherit;fill:var(--mute)}
</style>
</head>
<body>
<div class="wrap">
<div id="login" class="card" style="display:none">
<h1 style="margin-bottom:12px">ورود به پنل مدیر</h1>
<input id="pw" type="password" placeholder="رمز عبور" autocomplete="current-password">
<div style="height:10px"></div>
<button class="p" id="loginBtn" style="width:100%">ورود</button>
</div>

<div id="app" style="display:none">
<div class="top"><h1>پنل مدیر</h1><div class="row"><button id="refresh">به‌روزرسانی</button><button id="logout">خروج</button></div></div>
<div class="grid" id="stats"></div>
<div class="grid2">
<div class="card"><h2>وضعیت گروه‌ها</h2><div id="donut"></div></div>
<div class="card"><h2>گروه‌های جدید در ۱۴ روز اخیر</h2><div id="daily"></div></div>
<div class="card"><h2>پایان اشتراک در ۷ روز آینده</h2><div id="expiring"></div></div>
</div>
<div class="card" style="margin-bottom:14px">
<h2>گروه‌ها</h2>
<input id="q" placeholder="جستجوی نام یا شناسه">
<div class="row chips" style="margin:10px 0" id="chips"></div>
<div id="list"></div>
</div>
<div class="grid2">
<div class="card"><h2>پیام همگانی</h2>
<textarea id="bc" placeholder="متن پیام برای همه‌ی گروه‌ها"></textarea>
<div style="height:8px"></div><button class="p" id="bcBtn">ارسال به همه‌ی گروه‌ها</button></div>
<div class="card"><h2>آخرین دستورها</h2><div id="cmds" class="mute"></div></div>
</div>
</div>
</div>
<div id="msg"></div>
<script>
var D=null,filter='all',timer=null;
function $(i){return document.getElementById(i)}
function esc(s){return String(s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function toast(t){var m=$('msg');m.textContent=t;m.style.display='block';clearTimeout(m._t);m._t=setTimeout(function(){m.style.display='none'},3000)}
function fa(n){return String(n).replace(/[0-9]/g,function(d){return '۰۱۲۳۴۵۶۷۸۹'[d]})}
async function api(path,body){
  var o=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'panel'},body:JSON.stringify(body)};
  var r=await fetch(path,o);
  if(r.status===401&&path!=='/api/login'){show(false);throw new Error('login')}
  var j=await r.json().catch(function(){return {}});
  if(!r.ok)throw new Error(j.detail||'خطا');
  return j;
}
function show(on){$('login').style.display=on?'none':'block';$('app').style.display=on?'block':'none'}
function dateFa(iso){if(!iso)return '-';return fa(new Date(iso).toLocaleDateString('fa-IR'))}
function daysLeft(iso){return Math.ceil((new Date(iso)-new Date())/86400000)}

function renderStats(){
  var c=D.counts;
  var items=[['کل گروه‌ها',D.total],['اشتراک پولی',c.paid],['آزمایشی',c.trial],['منقضی',c.off]];
  $('stats').innerHTML=items.map(function(x){return '<div class="card"><div class="mute">'+x[0]+'</div><div class="num">'+fa(x[1])+'</div></div>'}).join('');
}
function renderDonut(){
  var c=D.counts,t=D.total||1,cols={paid:'#1F9D55',trial:'#D99A1E',off:'#D2493F'},names={paid:'پولی',trial:'آزمایشی',off:'منقضی'};
  var R=48,C=2*Math.PI*R,off=0,arcs='';
  ['paid','trial','off'].forEach(function(k){
    var len=C*c[k]/t;
    if(c[k])arcs+='<circle r="'+R+'" cx="70" cy="70" fill="none" stroke="'+cols[k]+'" stroke-width="22" stroke-dasharray="'+len+' '+(C-len)+'" stroke-dashoffset="'+(-off)+'" transform="rotate(-90 70 70)"/>';
    off+=len;
  });
  var leg=['paid','trial','off'].map(function(k){return '<div><span class="dot" style="background:'+cols[k]+'"></span>'+names[k]+': '+fa(c[k])+'</div>'}).join('');
  $('donut').innerHTML='<div class="row" style="justify-content:center;gap:24px"><svg width="140" height="140" viewBox="0 0 140 140">'+(D.total?arcs:'<circle r="48" cx="70" cy="70" fill="none" stroke="#999" stroke-width="22" opacity=".3"/>')+'<text x="70" y="76" text-anchor="middle" font-size="22" style="fill:var(--ink)">'+fa(D.total)+'</text></svg><div>'+leg+'</div></div>';
}
function bars(el,vals,labels,color){
  var W=320,H=140,m=Math.max.apply(null,vals.concat([1])),bw=W/vals.length,s='';
  vals.forEach(function(v,i){
    var h=Math.round((H-34)*v/m),x=i*bw+3;
    s+='<rect x="'+x+'" y="'+(H-22-h)+'" width="'+(bw-6)+'" height="'+h+'" rx="3" fill="'+color+'"/>';
    if(v)s+='<text x="'+(x+(bw-6)/2)+'" y="'+(H-26-h)+'" text-anchor="middle" font-size="10">'+fa(v)+'</text>';
    if(labels[i]!=='')s+='<text x="'+(x+(bw-6)/2)+'" y="'+(H-6)+'" text-anchor="middle" font-size="9">'+labels[i]+'</text>';
  });
  el.innerHTML='<svg viewBox="0 0 '+W+' '+H+'" style="width:100%;height:auto;direction:ltr">'+s+'</svg>';
}
function renderCharts(){
  bars($('daily'),D.daily.map(function(x){return x.n}),D.daily.map(function(x,i){return i%2?'':fa(x.d)}),'#1F7A6D');
  bars($('expiring'),D.expiring,D.expiring.map(function(_,i){return i===0?'امروز':fa(i)+' روز'}),'#D99A1E');
}
function renderChips(){
  var names=[['all','همه'],['paid','پولی'],['trial','آزمایشی'],['off','منقضی']];
  $('chips').innerHTML=names.map(function(n){return '<button data-f="'+n[0]+'" class="'+(filter===n[0]?'on':'')+'">'+n[1]+'</button>'}).join('');
}
function renderList(){
  var q=$('q').value.trim().toLowerCase();
  var order={off:0,trial:1,paid:2};
  var rows=D.groups.filter(function(g){return (filter==='all'||g.state===filter)&&(!q||(g.title+g.id).toLowerCase().indexOf(q)>=0)})
    .sort(function(a,b){return order[a.state]-order[b.state]||String(a.until).localeCompare(String(b.until))});
  if(!rows.length){$('list').innerHTML='<div class="mute">گروهی پیدا نشد.</div>';return}
  var lab={paid:'پولی',trial:'آزمایشی',off:'منقضی'};
  $('list').innerHTML=rows.slice(0,100).map(function(g){
    var end=g.until?(g.state==='off'?'تمام شده در ':'تا ')+dateFa(g.until)+(g.state!=='off'?' ('+fa(daysLeft(g.until))+' روز)':''):'';
    return '<div class="g"><div><span class="dot '+g.state+'"></span><b>'+esc(g.title||'بدون نام')+'</b> <span class="mute">'+lab[g.state]+' · '+end+'</span></div>'
      +'<div class="mute" style="direction:ltr;text-align:right">'+esc(g.id)+'</div>'
      +'<div class="row" style="margin-top:6px"><button data-a="30" data-id="'+esc(g.id)+'">+۳۰ روز</button><button data-a="90" data-id="'+esc(g.id)+'">+۹۰ روز</button><button data-a="365" data-id="'+esc(g.id)+'">+۳۶۵ روز</button>'
      +(g.paid_until&&g.state==='paid'?'<button class="d" data-cut="1" data-id="'+esc(g.id)+'">قطع پولی</button>':'')+'</div></div>';
  }).join('');
}
function renderCmds(){
  var kinds={activate:'فعال‌سازی',cut:'قطع اشتراک',broadcast:'پیام همگانی'};
  if(!D.commands.length){$('cmds').textContent='هنوز دستوری ثبت نشده.';return}
  $('cmds').innerHTML=D.commands.map(function(c){
    return '<div class="g">'+(kinds[c.kind]||esc(c.kind))+(c.days?' '+fa(c.days)+' روز':'')+(c.chat_id?' · <span style="direction:ltr;display:inline-block">'+esc(c.chat_id)+'</span>':'')
      +'<br>'+(c.done?'✅ '+esc(c.result||'انجام شد'):'⏳ در صف اجرا')+'</div>'}).join('');
}
function renderAll(){renderStats();renderDonut();renderCharts();renderChips();renderList();renderCmds()}
async function load(){
  D=await api('/api/overview');renderAll();
  clearTimeout(timer);
  if(D.commands.some(function(c){return !c.done}))timer=setTimeout(load,4000);
}
async function act(path,body,okMsg){
  try{await api(path,body);toast(okMsg);load()}catch(e){if(e.message!=='login')toast(e.message)}
}
document.addEventListener('click',function(e){
  var t=e.target;
  if(t.dataset.f){filter=t.dataset.f;renderChips();renderList()}
  else if(t.dataset.a){act('/api/activate',{chat_id:t.dataset.id,days:+t.dataset.a},'ثبت شد؛ ربات تا چند ثانیه‌ی دیگر اجرا می‌کند')}
  else if(t.dataset.cut){if(confirm('اشتراک پولی این گروه قطع شود؟'))act('/api/cut',{chat_id:t.dataset.id},'ثبت شد')}
});
$('q').addEventListener('input',function(){if(D)renderList()});
$('refresh').onclick=function(){load().catch(function(){})};
$('logout').onclick=async function(){await api('/api/logout',{});show(false)};
$('bcBtn').onclick=function(){
  var t=$('bc').value.trim();
  if(!t)return toast('متن را بنویسید');
  if(!confirm('این پیام برای همه‌ی گروه‌ها ارسال شود؟'))return;
  act('/api/broadcast',{text:t},'در صف ارسال قرار گرفت');$('bc').value='';
};
async function doLogin(){
  try{await api('/api/login',{password:$('pw').value});$('pw').value='';show(true);load()}catch(e){toast(e.message)}
}
$('loginBtn').onclick=doLogin;
$('pw').addEventListener('keydown',function(e){if(e.key==='Enter')doLogin()});
fetch('/api/overview').then(function(r){if(r.ok){show(true);return r.json().then(function(j){D=j;renderAll()})}else show(false)});
</script>
</body>
</html>
"""