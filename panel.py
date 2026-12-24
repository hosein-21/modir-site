import os
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
TZ_NAME = os.environ.get("TZ_NAME", "Asia/Tehran")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
SECRET = os.environ.get("PANEL_SECRET") or hashlib.sha256(
    (PASSWORD + DATABASE_URL).encode()
).hexdigest()
SESSION_SECONDS = 7 * 24 * 3600

app = FastAPI()
pool = None
sessions: dict = {}


@app.on_event("startup")
async def startup():
    global pool
    if len(PASSWORD) < 8:
        raise RuntimeError("ADMIN_PASSWORD باید حداقل ۸ کاراکتر باشد.")
    pool = await asyncpg.create_pool(DATABASE_URL)


@app.on_event("shutdown")
async def shutdown():
    if pool:
        await pool.close()


def is_logged_in(request: Request) -> bool:
    token = request.cookies.get("panel_session")
    exp = sessions.get(token)
    return bool(exp and exp > datetime.now(timezone.utc).timestamp())


LOGIN_HTML = """
<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<title>ورود به پنل مدیر</title></head>
<body style="font-family:sans-serif;padding:40px">
<h2>ورود به پنل مدیر</h2>
<form method="post" action="/login">
<input type="password" name="password" placeholder="رمز" required>
<button type="submit">ورود</button>
</form></body></html>
"""


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    if not is_logged_in(request):
        return HTMLResponse(LOGIN_HTML)
    rows = await pool.fetch("SELECT chat_id, data FROM modir_chats ORDER BY chat_id DESC")
    import json
    lines = []
    for r in rows:
        d = json.loads(r["data"]) if isinstance(r["data"], str) else r["data"]
        title = (d.get("title") or "بدون نام")
        paid = d.get("paid_until") or "-"
        lines.append(f"<tr><td>{r['chat_id']}</td><td>{title}</td><td>{paid}</td></tr>")
    body = "".join(lines) or "<tr><td colspan=3>گروهی ثبت نشده</td></tr>"
    return HTMLResponse(
        "<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'>"
        "<title>پنل مدیر</title></head><body style='font-family:sans-serif;padding:20px'>"
        "<h2>گروه‌ها و اشتراک‌ها</h2>"
        "<table border='1' cellpadding='6'><tr><th>شناسه</th><th>نام گروه</th><th>اشتراک تا</th></tr>"
        f"{body}</table></body></html>"
    )


@app.post("/login")
async def login(request: Request):
    form = await request.form()
    if not secrets.compare_digest(str(form.get("password", "")), PASSWORD):
        raise HTTPException(status_code=401, detail="رمز اشتباه است")
    token = secrets.token_urlsafe(32)
    sessions[token] = (datetime.now(timezone.utc) + timedelta(seconds=SESSION_SECONDS)).timestamp()
    resp = JSONResponse({"ok": True})
    resp.set_cookie("panel_session", token, httponly=True, secure=True, samesite="lax")
    return resp
